"""Failure contracts for a local two-store reminder provider, not live channels."""
from multiprocessing import get_context
import os
from tempfile import TemporaryDirectory
from unittest import TestCase
from handoff_remote import (DEADLINE, FAULTS, LAST_ORIGINAL, MODES, TTL,
    Intent, Lab, experiment, recover, summary)


def commit_then_die(root,a):
    """A real, targeted crash: after provider commit, before outbox acknowledgment."""
    lab=Lab(root)
    if lab.send(a,0,True)!="COMMITTED":
        raise RuntimeError("receiver did not commit")
    os._exit(76)


class RemoteHandoffTests(TestCase):
    def test_durable_gap_after_actual_process_exit(self):
        with TemporaryDirectory(prefix="simon_cut_") as root:
            a=Intent("crash-demo",1)
            lab=Lab(root)
            lab.arm(a)
            child=get_context("spawn").Process(target=commit_then_die,args=(root,a))
            child.start()
            try:
                child.join(10)
                self.assertEqual(child.exitcode,76)
            finally:
                if child.is_alive():
                    child.terminate(); child.join()
                child.close()
            reopened=Lab(root)
            self.assertEqual(reopened.status(a),"UNKNOWN")
            self.assertEqual(reopened.truth(a),[0])
            self.assertTrue(recover(reopened,a,2,"contract",False,True))
            self.assertEqual(reopened.status(a),"COMMITTED")
            self.assertEqual(reopened.truth(a),[0])

    def test_intents_immutable_and_expired_key_not_a_proof(self):
        with TemporaryDirectory(prefix="simon_cut_") as root:
            lab=Lab(root); a=Intent("stable-request",1); lab.arm(a)
            self.assertEqual(lab.send(a,0,True),"COMMITTED")
            self.assertEqual(lab.send(Intent(a.job,a.rev,"changed message"),1,True),"REFUSED")
            self.assertEqual(lab.send(Intent(a.job,2),1,True),"REFUSED")
            self.assertEqual(lab.probe(a,TTL,True),"COMMITTED")
            self.assertEqual(lab.probe(a,TTL+1,True),"HISTORY_UNKNOWN")
            self.assertFalse(recover(lab,a,TTL+1,"contract",True,True))
            self.assertEqual(lab.status(a),"UNKNOWN")
            self.assertEqual(lab.truth(a),[0])

    def test_a_negative_read_while_in_flight_is_not_settlement(self):
        with TemporaryDirectory(prefix="simon_cut_") as root:
            lab=Lab(root)
            for mode,expected in (("lookup_retry",2),("settled_lookup",1),("contract",1)):
                a=Intent(mode,1); lab.arm(a)
                self.assertEqual(lab.probe(a,2,True),"NOT_SEEN")
                recover(lab,a,2,mode,True,True)
                lab.send(a,LAST_ORIGINAL,mode=="contract")
                self.assertEqual(len(lab.truth(a)),expected)
            self.assertEqual(lab.status(Intent("settled_lookup",1)),"UNKNOWN")

    def test_same_observation_can_have_opposite_ground_truth(self):
        with TemporaryDirectory(prefix="simon_cut_") as root:
            lab=Lab(root)
            for handed in (True,False):
                a=Intent(str(handed),1); lab.arm(a)
                if handed:
                    lab.send(a,0,True)
                self.assertFalse(recover(lab,a,DEADLINE+1,"contract",True,True))
                self.assertEqual(lab.status(a),"UNKNOWN")
                self.assertEqual(lab.truth(a),[0] if handed else [])

    def test_paired_ablation_and_score_denominators(self):
        rows=experiment()
        self.assertEqual(len(rows),len(FAULTS)*4*2*2*len(MODES))
        totals={row["mode"]:row for row in summary(rows)}
        keys=("scenarios","active","missed_active","duplicate","unknown","retry")
        expected={"stop":(64,32,8,0,64,0),"blind":(64,32,2,18,40,24),
                  "key_only":(64,32,2,4,40,24),"bounded_key":(64,32,4,0,48,16),
                  "contract":(64,32,4,0,38,11)}
        for mode,values in expected.items():
            self.assertEqual(tuple(totals[mode][k] for k in keys),values)
        for row in rows:
            self.assertEqual(row["wrong_status"],0)
            self.assertEqual(row["after_revoke"],0)
        self.assertEqual(totals["lookup_retry"]["duplicate"],1)
        self.assertEqual(totals["settled_lookup"]["duplicate"],0)