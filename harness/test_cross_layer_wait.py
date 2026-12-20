import unittest
from dataclasses import replace
from itertools import combinations
from cross_layer_wait import (Case,Contract,chronological,grid,joined,layer_sets,
                              loss_witness,sample)


class CrossLayerWaitTest(unittest.TestCase):
    def test_pairwise_not_joint(self):
        c=sample()
        self.assertEqual(layer_sets(c),{"plan":{1,2},"revision_sender":{1,3},"receiver":{2,3}})
        self.assertTrue(all(a&b for a,b in combinations(layer_sets(c).values(),2)))
        self.assertEqual(joined(c),chronological(c))
        self.assertFalse(joined(c))

    def test_each_failure_has_real_world(self):
        c=sample()
        self.assertEqual(loss_witness(c,1),("wrong_effect_count",3,0,(1,3)))
        self.assertEqual(loss_witness(c,2),("no_sender_slot",))
        self.assertEqual(loss_witness(c,3),("stage_miss",None,0,(3,)))

    def test_adding_missing_dispatch_changes_answer(self):
        c=replace(sample(),slots=frozenset({1,2,3}))
        self.assertEqual(joined(c),{2})
        self.assertEqual(chronological(c),{2})

    def test_wait_by_one_tick_loses_feasibility_without_new_observation(self):
        c=Case(Contract(1,2,1,0,0,2,5),2,frozenset({1,3}))
        later=replace(c,contract=replace(c.contract,now=2))
        self.assertEqual(chronological(c),{1})
        self.assertTrue(all(layer_sets(later).values()))
        self.assertEqual(chronological(later),set())

    def test_identity_consistent_nonzero_transport_delay(self):
        c=Case(Contract(0,4,1,1,2,3,5),4,frozenset({1,2,3}))
        self.assertEqual(chronological(c),{1})
        self.assertEqual(joined(c),{1})

    def test_complete_empty_cannot_eliminate_same_tick_after_read(self):
        c=Case(Contract(1,2,2,1,1,0,5),3,frozenset({2}),"complete_empty")
        self.assertEqual(loss_witness(c,2),("wrong_effect_count",2,1,(2,3)))
        self.assertFalse(joined(c))

    def test_inclusive_and_exclusive_ttl_are_different(self):
        c=replace(sample(),slots=frozenset({2}))
        strict=replace(c,contract=replace(c.contract,inclusive=False))
        self.assertEqual(chronological(c),{2})
        self.assertFalse(chronological(strict))

    def test_declared_grid(self):
        counts=grid()
        self.assertEqual(counts["join_vs_oracle_set_mismatches"],0)
        self.assertGreater(counts["pairwise_false_accept"],0)
        self.assertGreater(counts["sender_hull_false_accept"],0)

if __name__=="__main__":
    unittest.main()