"""Offline tests for the due-before-publish race. No real reminders or network."""
from tempfile import TemporaryDirectory
from unittest import TestCase

from handoff import Alarm, Pair, db, effects, publish
from harness import schedule, trace
from portfolio_replay import case_at


class InterleaveArm(Pair):
    """A legitimate ordering: a worker tick between registration and publication."""
    def arm(self, alarm, roles=None):
        result = super().arm(alarm, roles)
        self.call("tick", alarm.target)
        return result


class StagedWakeTests(TestCase):
    def test_due_before_first_publish_in_schedule_entry(self):
        with TemporaryDirectory(prefix="simon_stage_") as root, InterleaveArm(root) as p:
            result = schedule(p, "schedule-entry", 1, case_at(50), 0)
            note = result.alarm
            self.assertEqual(trace(p, note.job), [])
            p.call("tick", note.target)
            log = trace(p, note.job)
            self.assertEqual([(v,t,s) for v,_,t,s in log], [(1,note.target,0)])

    def test_postponed_alarm_survives_prepublication_scans_and_primary_restart(self):
        with TemporaryDirectory(prefix="simon_stage_") as root, Pair(root) as p:
            old, new = Alarm("postpone",1,10,11), Alarm("postpone",2,20,30)
            publish(p.sink, old)
            p.arm(old)
            p.arm(new)
            p.call("tick",20)  # old is expired; both notice new before commit
            self.assertEqual(effects(p.sink,new.job), [])
            p.stop(("A",))
            self.assertTrue(publish(p.sink,new,postpone_from=old.rev))
            p.call("tick",21)
            p.start(("A",))
            p.call("tick",22)
            self.assertEqual(effects(p.sink,new.job), [(2,"B",21,0)])

    def test_unpublished_timer_expires_and_superseded_timers_do_not_fire(self):
        with TemporaryDirectory(prefix="simon_stage_") as root, Pair(root) as p:
            for j in ("never","cancelled","superseded","inconsistent"):
                p.arm(Alarm(j,1,10,20))
            p.call("tick",10)
            publish(p.sink,Alarm("cancelled",1,10,20),active=False)
            publish(p.sink,Alarm("superseded",2,10,20))
            publish(p.sink,Alarm("inconsistent",1,11,20))
            p.call("tick",20)
            self.assertTrue(all(not effects(p.sink,j) for j in ("never","cancelled","superseded","inconsistent")))
            expired=p.call("tick",21)
            self.assertEqual(expired, {r:[("never",1,"expired")] for r in ("A","B")})
            publish(p.sink,Alarm("never",1,10,20))
            self.assertEqual(p.call("tick",22),{"A":[],"B":[]})
            self.assertEqual(effects(p.sink,"never"),[])

    def test_staged_postponement_loses_to_already_delivered_old_alarm(self):
        with TemporaryDirectory(prefix="simon_stage_") as root, Pair(root) as p:
            old,new = Alarm("same-reminder",1,10,25),Alarm("same-reminder",2,20,30)
            publish(p.sink,old)
            p.arm(old)
            p.arm(new)
            p.call("tick",20)
            seen=effects(p.sink,old.job)
            self.assertEqual([(v,t,s) for v,_,t,s in seen],[(1,20,0)])
            self.assertFalse(publish(p.sink,new,postpone_from=1))
            p.stop(("A",))
            p.call("tick",21)
            p.start(("A",))
            self.assertEqual(p.call("tick",31), {r:[("same-reminder",2,"expired")] for r in p.roles})
            self.assertEqual(effects(p.sink,new.job),seen)

    def test_repeated_pending_polls_do_not_write_timer_store(self):
        with TemporaryDirectory(prefix="simon_stage_") as root, Pair(root) as p:
            note=Alarm("await-activate",1,10,30)
            p.arm(note)
            for path in p.files.values():
                with db(path) as c:
                    c.executescript("CREATE TABLE writes(attempt INTEGER);"
                                    "CREATE TRIGGER log_updates AFTER UPDATE ON timers BEGIN "
                                    "INSERT INTO writes VALUES (1); END;")
            for t in (10,11,12,13,14):
                p.call("tick",t)
            for path in p.files.values():
                with db(path) as c:
                    self.assertEqual(c.execute("SELECT COUNT(*) FROM writes").fetchone()[0],0)
            publish(p.sink,note)
            p.call("tick",15)
            for path in p.files.values():
                with db(path) as c:
                    self.assertEqual(c.execute("SELECT COUNT(*) FROM writes").fetchone()[0],1)
            self.assertEqual(len(effects(p.sink,note.job)),1)
