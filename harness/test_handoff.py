from tempfile import TemporaryDirectory
from unittest import TestCase

from handoff import Alarm, Pair, arm, effects, publish
from handoff_replay import live, races, scenario
from handoff_scope import uncovered
from handoff_switch import switch_cases


class TimerTests(TestCase):
    def test_postponement_crash_gaps_and_cross_revision_duplicate(self):
        data = switch_cases()
        for row in data:
            if row["order"]=="stage_first":
                self.assertEqual(row["accepted"],"2" if row["steps"]==3 else "1")
        self.assertEqual(sum(r["missed"] for r in data if r["order"]=="activate_first"),3)
        self.assertEqual([r["accepted"] for r in data[-2:]],["1 2","1"])

    def test_receipts_only_cover_declared_failures(self):
        a = Alarm("scope",1,50,60)
        ack = {"A":("A",a,11),"B":("B",a,12)}
        scope = "one_worker_or_timer"
        self.assertFalse(uncovered("split",a,ack,scope))
        self.assertEqual(uncovered("shared",a,ack,scope),{"A_file","B_file"})
        self.assertEqual(uncovered("split",a,ack,"include_receiver"),{"receiver"})
        for b in (("B",Alarm("scope",2,50,60),12), ("B",a,11), ("A",a,12)):
            self.assertTrue(uncovered("split",a,{**ack,"B":b},scope))

    def test_commit_receipt_and_recovery_without_rearming(self):
        with TemporaryDirectory() as root, Pair(root) as p:
            a = Alarm("example",1,10,20)
            publish(p.sink,a)
            receipts = p.arm(a)
            self.assertNotEqual(receipts["A"][2],receipts["B"][2])
            self.assertEqual(p.arm(a), receipts)
            p.stop(p.roles)
            p.start(p.roles)
            p.call("tick",9)
            self.assertEqual(effects(p.sink,a.job),[])
            p.call("tick",20)
            p.call("tick",21)
            log = effects(p.sink,a.job)
            self.assertEqual(len(log),1)
            self.assertEqual(log[0][2:],(20,0))

    def test_version_and_alarm_invariants(self):
        with TemporaryDirectory() as root, Pair(root,"solo") as p:
            a = Alarm("x",1,10,15)
            self.assertTrue(publish(p.sink,a))
            self.assertFalse(publish(p.sink,a))
            p.arm(a)
            with self.assertRaises(ValueError):
                arm(p.files["A"], "A", Alarm("x",1,9,10))
            with self.assertRaises(ValueError):
                publish(p.sink,a,active=False)
            publish(p.sink,Alarm("x",2,10,20),active=False)
            self.assertFalse(publish(p.sink,a))
            p.call("tick",10)
            self.assertEqual(effects(p.sink,"x"),[])
            with self.assertRaises(ValueError):
                Alarm("invalid",1,11,10)

    def test_active_standby_without_primary(self):
        with TemporaryDirectory() as root, Pair(root) as p:
            a = Alarm("x",1,10,20)
            publish(p.sink,a)
            p.arm(a)
            p.stop(["A"])
            p.call("tick",10)
            p.start(["A"])
            p.call("tick",15)
            self.assertEqual(effects(p.sink,"x"), [(1,"B",10,0)])

    def test_shared_timer_storage_failure(self):
        for layout in ("shared","split"):
            with TemporaryDirectory() as root, Pair(root,layout) as pair:
                locked = list(scenario(pair,layout,"A_file",65,0))
                self.assertEqual([r["missed"] for r in locked],[int(layout=="shared")]*2)
                before = list(scenario(pair,layout,"receiver",65,100))
                after = list(scenario(pair,layout,"receiver",65,200,55))
                self.assertEqual([r["missed"] for r in before],[1,1])
                self.assertEqual([r["missed"] for r in after],[0,1])

    def test_race_matrix(self):
        rows = races()
        for mode,dups,stale in [("plain",7,6),("dedup",0,3),("guarded",0,0)]:
            part = [r for r in rows if r["mode"]==mode]
            self.assertEqual(sum(r["duplicates"] for r in part),dups)
            self.assertEqual(sum(r["stale"] for r in part),stale)
            self.assertEqual(sum(r["missing"] for r in part),0)

    def test_wall_wakeup(self):
        rows = live(1)
        self.assertEqual(len(rows),4)
        for r in rows:
            self.assertFalse(r["missed"])
            self.assertNotEqual(r["primary_pid"],r["standby_pid"])
            if r["fault"]=="standby":
                self.assertEqual(r["owner"],"B")
            if r["fault"]=="restart_late":
                self.assertGreaterEqual(r["offset_ms"],95)
