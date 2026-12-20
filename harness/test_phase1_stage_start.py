"""Independent, temporary-DB characterization of virtual start records (not worker starts)."""
from dataclasses import asdict
from pathlib import Path
import sqlite3
import subprocess
import sys
from tempfile import TemporaryDirectory
import unittest

from handoff import db
from phase1_resource_revision import CRASH, OBS, SCOPE, declared_jobs
from phase1_stage_start import StageLedger

HERE = Path(__file__).resolve().parent


def admit(q, at=1):
    return q.post("propose-C", "resource_admit", at,
                  dict(job=asdict(declared_jobs()[2]), base_rev=0, observation_id=OBS))


def activate(q, r, at=2):
    q.post("activate-C", "resource_activate", at, dict(candidate_rev=r, observation_id=OBS))


def drain(q):
    while q.drain():
        pass


def statuses(q):
    return {r["eid"]: r["status"] for r in q.evidence()[1]}


def worker(base, eid="-", fault="-"):
    code = ("from phase1_stage_start import StageLedger;import sys;"
            "q=StageLedger(sys.argv[1]);q.drain(fail=(sys.argv[2],sys.argv[3]))")
    return subprocess.Popen([sys.executable,"-B","-X","utf8","-c",code,str(base),eid,fault],
                            cwd=HERE,stdout=subprocess.PIPE,stderr=subprocess.PIPE)


def finish(proc, n):
    _, err = proc.communicate(timeout=15)
    if proc.returncode != n:
        raise AssertionError((proc.returncode,n,err))


class StageStart(unittest.TestCase):
    def setUp(self):
        self.tmp = TemporaryDirectory()
        self.addCleanup(self.tmp.cleanup)
        self.q = StageLedger(self.tmp.name, seed=True)

    def test_before_and_after_commit_are_different_recovery_cases(self):
        q = self.q
        q.request("first",0,"A","review")
        finish(worker(self.tmp.name, "first", "before_commit"),CRASH)
        self.assertEqual(q.evidence(),([],[]))
        self.assertEqual(q.inspect()["pending_projection"],["first"])
        finish(worker(self.tmp.name, "first", "after_commit"),CRASH)
        new = StageLedger(self.tmp.name)
        snapshot = new.evidence()
        self.assertEqual((len(snapshot[0]),len(snapshot[1])),(1,1))
        self.assertEqual(new.inspect()["pending_projection"],["first"])
        drain(new)
        self.assertEqual(new.evidence(),snapshot)
        self.assertEqual(new.inspect()["pending_projection"],[])

    def test_valid_replan_new_event_stale_old_event_and_projection_replay(self):
        q = self.q
        old = (0,q.inspect()["active_plan_hash"])
        q.request("rB",0,"B","review")
        rev=admit(q)
        q.request("xB",2,"B","execute",head=old)
        activate(q,rev)
        drain(q)
        state=q.inspect()
        self.assertEqual((state["active_plan_rev"],state["active_starts"]["B"]),(rev,[0,2]))
        q.request("new-event",2,"B","execute")
        q.request("stale",2,"B","execute",head=old)
        drain(q)
        self.assertEqual(statuses(q),{"rB":"simulated_start_recorded","xB":"simulated_start_recorded",
                                     "new-event":"already_simulated","stale":"stale_head"})
        first=q.evidence()
        self.assertEqual(first[1][2]["first_start_eid"],"xB")
        self.assertEqual(len(first[0]),2)
        # Remove all projected outcomes; historical receipts survive head changes.
        with db(q.controller) as c:
            c.execute("UPDATE inbox SET outcome=NULL")
        drain(q)
        self.assertEqual(first,q.evidence())
        self.assertEqual(q.inspect()["active_plan_rev"],rev)
        self.assertEqual(q.inspect()["pending_projection"],[])
        with self.assertRaises(ValueError):
            q.request("xB",2,"A","execute",head=old)

    def test_candidate_is_not_a_head_and_missing_predecessor_not_success(self):
        q=self.q
        r=admit(q); drain(q)
        cand=q.inspect()["durable_resource_receipts"][0]
        q.request("pC",1,"C","review",head=(r,cand["plan_hash"]))
        q.request("orphan",2,"B","execute"); drain(q)
        self.assertEqual(statuses(q),{"pC":"stale_head","orphan":"no_elapsed_simulated_review"})
        self.assertEqual(q.evidence()[0],[])

    def test_parallel_independent_lanes_touching_shared_intervals_and_clock(self):
        q=self.q
        for task in ("A","B"):
            q.request("r"+task,0,task,"review")
        r=admit(q); activate(q,r); drain(q)
        q.request("early-C",2,"C","review"); drain(q)
        q.request("rC",3,"C","review"); drain(q)
        q.request("xC",4,"C","execute"); drain(q)
        q.request("xA",6,"A","execute"); drain(q)
        self.assertEqual([(a,b,lane,start,end) for a,b,e,r,lane,start,end in q.evidence()[0]],
                         [("A","review","review/q",0,3),("B","review","review/b",0,1),
                          ("C","review","review/q",3,4),("C","execute","executor/shared",4,6),
                          ("A","execute","executor/shared",6,8)])
        self.assertEqual(statuses(q)["early-C"],"not_scheduled_now")
        with self.assertRaisesRegex(ValueError,"clock"):
            q.request("rewind",5,"A","execute")
        with self.assertRaisesRegex(ValueError,"clock"):
            q.post("back","resource_activate",5,
                                                 dict(candidate_rev=r,observation_id=OBS))

    def test_missing_observation_and_wrong_active_hash(self):
        q=self.q
        q.request("bad-resource",0,"A","review",observation="not-declared")
        q.request("wrong-hash",0,"A","review",head=(0,"0"*64))
        q.request("who",0,"E","review")
        drain(q)
        self.assertEqual(statuses(q),{"bad-resource":"unverified_lane","wrong-hash":"stale_head",
                                     "who":"unknown_task"})
        self.assertEqual(q.evidence()[0],[])

    def test_receiver_clock_survives_total_inbox_loss(self):
        q=self.q
        q.request("known",0,"A","review"); drain(q)
        q.request("miss",4,"B","execute"); drain(q)
        with db(q.controller) as c:
            c.execute("DELETE FROM inbox")
        q.request("known",0,"A","review"); drain(q)  # Historical replay is still legal.
        q.request("late-old",0,"B","review")
        with self.assertRaisesRegex(ValueError,"receiver.*clock"):
            q.drain()
        with db(q.controller) as c:
            c.execute("DELETE FROM inbox")
        admit(q,at=1)
        with self.assertRaisesRegex(sqlite3.IntegrityError,"receiver clock"):
            q.drain()
        self.assertEqual(len(q.evidence()[0]),1)
        self.assertEqual(q.inspect()["active_plan_rev"],0)

    def test_concurrent_process_distinct_event_ids_one_logical_start(self):
        q=self.q
        for eid in ("r1","r2"):
            q.request(eid,0,"A","review")
        processes = [worker(self.tmp.name) for _ in range(2)]
        for p in processes:
            finish(p,0)
        self.assertEqual(statuses(q),{"r1":"simulated_start_recorded","r2":"already_simulated"})
        self.assertEqual(len(q.evidence()[0]),1)
        self.assertEqual(q.inspect()["pending_projection"],[])

    def test_occupied_lane_denies_even_if_active_plan_seems_valid(self):
        q=self.q
        # Fault fixture only: durable historical interval overlaps a now-reserved slot.
        with db(q.sink) as c:
            c.execute("INSERT INTO sim_started VALUES(?,?,?,?,?,?,?,?,?)",
                      (SCOPE,"historical","review","fixture",0,"0"*64,"review/q",0,2))
        q.request("rA",0,"A","review"); drain(q)
        self.assertEqual(statuses(q),{"rA":"occupied_simulated_lane"})
        self.assertEqual(len(q.evidence()[0]),1)


if __name__ == "__main__":
    unittest.main()
