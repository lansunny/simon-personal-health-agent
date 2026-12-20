"""Real process exit/reopen and authority checks for the isolated resource ledger."""
from dataclasses import asdict
import json
from pathlib import Path
import subprocess
import sys
from tempfile import TemporaryDirectory
import unittest

from handoff import db
from phase1_resource_revision import CRASH, Ledger, OBS, binding, declared_jobs

CLI=Path(__file__).with_name("phase1_resource_revision.py")


def cli(f,op="drain",eid=None,point=None):
    args=[sys.executable,"-B","-X","utf8",str(CLI),op,"--state",f]
    if eid:
        args.extend(("--fail-eid",eid,"--fail-point",point))
    out=subprocess.run(args,capture_output=True,timeout=20)
    want=CRASH if eid else 0
    if out.returncode!=want:
        raise AssertionError((out.returncode,want,out.stderr.decode("utf-8","replace")))
    return None if eid else json.loads(out.stdout)


def admit(q,eid,at=1,key="C",base=0,obs=OBS):
    j=next(j for j in declared_jobs() if j.key==key)
    return q.post(eid,"resource_admit",at,{"job":asdict(j),"base_rev":base,"observation_id":obs})


def activate(q,eid,rev,at=2,obs=OBS):
    return q.post(eid,"resource_activate",at,{"candidate_rev":rev,"observation_id":obs})


def receipts(q):
    return {r["eid"]:r for r in q.inspect()["durable_resource_receipts"]}


def until_empty(q):
    while q.drain(): pass


class ResourceRevisionTests(unittest.TestCase):
    def test_admission_not_reached_then_durable_without_activation(self):
        with TemporaryDirectory() as f:
            q=Ledger(f,seed=True)
            rev=admit(q,"proposal")
            cli(f,eid="proposal",point="before_receipt")
            before=cli(f,"status")
            self.assertEqual(before["active_plan_rev"],0)
            self.assertEqual(before["pending_projection"],["proposal"])
            self.assertEqual(before["durable_resource_receipts"],[])
            cli(f,eid="proposal",point="after_commit")
            cut=cli(f,"status")
            self.assertEqual(cut["pending_projection"],["proposal"])
            self.assertEqual(cut["active_plan_rev"],0)
            self.assertEqual(cut["active_starts"]["A"],[0,5])
            self.assertEqual(cut["durable_resource_receipts"][0]["status"],"candidate_accepted")
            self.assertEqual(cut["durable_resource_receipts"][0]["candidate_rev"],rev)
            resume=cli(f)
            self.assertEqual(resume,{**cut,"pending_projection":[]})
            self.assertEqual(cli(f),resume)

    def test_pointer_and_activation_receipt_commit_together_and_resume(self):
        with TemporaryDirectory() as f:
            q=Ledger(f,seed=True); r=admit(q,"p"); q.drain()
            activate(q,"a",r)
            cli(f,eid="a",point="before_commit")
            cut=cli(f,"status")
            self.assertEqual(cut["active_plan_rev"],0)
            self.assertEqual([r["eid"] for r in cut["durable_resource_receipts"]],["p"])
            self.assertEqual(cut["pending_projection"],["a"])
            cli(f,eid="a",point="after_commit")
            cut=cli(f,"status")
            self.assertEqual(cut["active_plan_rev"],r)
            self.assertEqual(cut["active_starts"],{"A":[0,6],"B":[0,2],"C":[3,4]})
            self.assertEqual([r["status"] for r in cut["durable_resource_receipts"]],
                             ["candidate_accepted","activated"])
            self.assertEqual(cut["pending_projection"],["a"])
            self.assertEqual(cut["physical_actions"],0)
            self.assertEqual(cli(f),{**cut,"pending_projection":[]})

    def test_two_accepted_against_same_head_one_cas(self):
        with TemporaryDirectory() as f:
            q=Ledger(f,seed=True)
            first=admit(q,"p1"); second=admit(q,"p2",key="D")
            activate(q,"a1",first); activate(q,"a2",second)
            until_empty(q)
            self.assertEqual(q.inspect()["active_plan_rev"],first)
            self.assertEqual([receipts(q)[x]["status"] for x in ("p1","p2","a1","a2")],
                             ["candidate_accepted","candidate_accepted","activated","stale_base"])
            self.assertNotIn("D",q.inspect()["active_starts"])

    def test_canonical_replay_after_new_head_and_conflicting_payload(self):
        with TemporaryDirectory() as f:
            q=Ledger(f,seed=True)
            c=admit(q,"c"); a=activate(q,"first_switch",c)
            until_empty(q)
            d=admit(q,"d",at=2,key="D",base=c); activate(q,"second_switch",d,at=2)
            until_empty(q)
            ref=q.inspect()
            self.assertEqual(ref["active_plan_rev"],d)
            self.assertEqual(activate(q,"first_switch",c),a)
            with db(q.controller) as conn:
                event=conn.execute("SELECT seq,eid,kind,at,payload,request_hash FROM inbox WHERE eid='first_switch'").fetchone()
            again=json.loads(q._receive(event))
            self.assertEqual(again,receipts(q)["first_switch"])
            self.assertEqual(again["active_rev_at_receipt"],c)
            with self.assertRaisesRegex(ValueError,"different canonical payload"):
                activate(q,"first_switch",d)
            changed=binding("resource_activate",2,{"candidate_rev":d,"observation_id":OBS})
            with self.assertRaisesRegex(ValueError,"different canonical payload"):
                q._receive((*event[:4],*changed))
            self.assertEqual(q.inspect(),ref)

    def test_clock_crosses_closed_commitment_boundary_without_expiring_c(self):
        with TemporaryDirectory() as f:
            q=Ledger(f,seed=True); c=admit(q,"proposal")
            activate(q,"too_late_to_move_a",c,at=3)
            until_empty(q)
            self.assertEqual(receipts(q)["too_late_to_move_a"]["status"],"activation_lock_conflict")
            self.assertEqual(q.inspect()["active_starts"]["A"],[0,5])
            self.assertEqual(q.inspect()["active_plan_rev"],0)

    def test_missing_evidence_no_legal_witness_claim_and_expired_seat(self):
        with TemporaryDirectory() as f:
            q=Ledger(f,seed=True)
            admit(q,"unconfirmed",obs="missing-fixture")
            d=admit(q,"d",key="D")
            activate(q,"missing_observation",d,at=1,obs="missing-fixture")
            activate(q,"missing_candidate",99,at=1)
            activate(q,"slot_already_passed",d,at=2)
            until_empty(q)
            r=receipts(q)
            self.assertEqual([r[k]["status"] for k in ("unconfirmed","missing_observation","missing_candidate","slot_already_passed")],
                             ["unverified","unverified","unknown_candidate","activation_window_passed"])
            self.assertEqual(q.inspect()["active_plan_rev"],0)


if __name__=="__main__":
    unittest.main()
