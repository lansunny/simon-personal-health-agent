"""Independent regression cases for the isolated Phase 1 offline experiment."""
from dataclasses import replace
import unittest

import phase1_dynamic_admission as m


def example():
    # A originally uses shared executor 3..5, C must use 2..4 or 3..5.
    return m.Case((m.job("A",8,"A","shared",1,2),
                   m.job("B",9,"B","B",1,1),
                   m.job("C",5,"C","shared",1,2)), (0,0,1), ((0,3),(0,2)), 1, 0)


class CapacityTests(unittest.TestCase):
    def test_one_reservation_change_rescues_the_arrival(self):
        c=example()
        self.assertIsNone(m.search(c,m.book(c)))
        status,s=m.decide(c,confirmed_lane_map=True)
        self.assertEqual(status,"admitted")
        self.assertTrue(m.validate(c,s))
        self.assertEqual(m.edits(c,s),1)
        self.assertEqual(m.oracle(c),1)
        self.assertEqual(s[1],c.old[1])
        self.assertEqual(s[0][0],0)

    def test_at_commitment_deadline_cannot_move(self):
        c=replace(example(),lead=2)
        self.assertEqual(m.decide(c,confirmed_lane_map=True),("refused_under_contract",None))
        self.assertIsNone(m.oracle(c))
        self.assertFalse(m.validate(c,((0,4),(0,2),(1,2))))

    def test_unconfirmed_or_malformed_is_not_conflict(self):
        c=example()
        for case in (c,replace(c,lead=2)):
            self.assertEqual(m.decide(case),("unverified",None))
        for broken in (replace(c,old=None),replace(c,releases=None),replace(c,jobs=None),
                       replace(c,old=((0,0),(0,2))),replace(c,old=((0,3.5),(0,2))),
                       replace(c,releases=(0,0,None)),replace(c,jobs=c.jobs[:2]+c.jobs[:1]),
                       replace(c,jobs=(replace(c.jobs[0],delay=5),)+c.jobs[1:])):
            self.assertEqual(m.decide(broken,confirmed_lane_map=True),("unverified",None))

    def test_validator_rejects_collisions_and_partial_witnesses(self):
        c=example()
        self.assertFalse(m.validate(c,((0,3),(0,2),(1,2))))
        self.assertTrue(m.validate(c,((0,4),(0,2),(1,2))))
        self.assertFalse(m.validate(c,((0,4),(0,2),(1,4))))
        self.assertFalse(m.validate(c,((0,4),(0,2),None)))
        self.assertFalse(m.validate(c,((0,4),(0,2))))
        self.assertFalse(m.validate(c,((0,4),(0,2),(0,2))))

    def test_running_stage_cannot_be_preempted(self):
        c=m.Case((m.job("A",10,"q","a",3,1), m.job("B",9,"b","b",1,1),
                  m.job("C",5,"q","c",2,1)),(0,0,1),((0,4),(0,2)),1,0)
        self.assertEqual(m.decide(c,confirmed_lane_map=True),("refused_under_contract",None))
        independent=replace(c,jobs=c.jobs[:2]+(m.job("C",5,"other","c",2,1),))
        _,s=m.decide(independent,confirmed_lane_map=True)
        self.assertTrue(m.validate(independent,s))
        self.assertEqual(s[:2],c.old)
        self.assertEqual(m.oracle(independent),0)

    def test_seeded_holdout_against_bitmap_oracle(self):
        result=m.audit(m.HOLDOUT)
        self.assertEqual(result["summary"]["cases"],240)
        groups={}
        for row in result["rows"]:
            self.assertLessEqual(row["static"],row["joint"])
            groups.setdefault((row["n"],row["mode"],row["seed"]),{})[row["lead"]]=row
            if row["mode"]=="separate":
                self.assertEqual((row["static"],row["joint"],row["min_edits"]),(1,1,0))
            if row["joint"]:
                self.assertLessEqual(row["min_edits"],row["greedy_edits"])
                self.assertLessEqual(row["min_edits"],row["any_edits"])
        self.assertEqual(len(groups),120)
        for pair in groups.values():
            self.assertLessEqual(pair[1]["joint"],pair[0]["joint"])
            if pair[1]["joint"]:
                self.assertGreaterEqual(pair[1]["min_edits"],pair[0]["min_edits"])


if __name__=="__main__":
    unittest.main()
