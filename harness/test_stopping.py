from dataclasses import replace
from itertools import product
from math import fsum
from unittest import TestCase

from stopping import (BASE, BOTH, H, ZERO, Path, alert_cost, km, learn, receipt, replay,
                      solve, transition)
from stopping_replay import changes, enumerate_paths, fixed_cost, gate_audit, simulate


class HandoffTests(TestCase):
    def test_receipt_conditions(self):
        self.assertTrue(receipt("isolated", 7).separated(1, 7))
        self.assertFalse(receipt("isolated", 7).separated(2, 7))
        for profile in ("shared", "unknown"):
            ticket = receipt(profile, 7)
            self.assertTrue(ticket.active(1, 7))
            self.assertFalse(ticket.separated(1, 7))
        for profile in ("refused", "stale", "short"):
            self.assertFalse(receipt(profile, 7).active(1, 7))

    def test_original_timeline_and_stress(self):
        source = list(changes())
        self.assertEqual(len(source), 15)
        misses = {ep.key for ep, _, due, sent in source if sent > due}
        self.assertEqual(misses, {"cancel_50_10_35", "cancel_50_25_35"})
        rows = [r for r in gate_audit() if r["gate"]=="separated"]
        for r in rows:
            self.assertEqual(r["missed"], int(r["fault"]=="hidden" and r["profile"]=="isolated"))
            self.assertEqual(r["armed"], int(r["profile"]=="isolated"))
        self.assertEqual({r["key"] for r in rows if r["backup"] and r["fault"]=="recorded"}, misses)

    def test_early_alarm_recovery_on_last_tick(self):
        rows = [r for r in gate_audit() if r["gate"]=="early10" and r["fault"]=="recorded"
                and r["missed"]]
        self.assertEqual(len(rows),12)
        for row in rows:
            self.assertEqual((row["target"],row["retry_at"], row["due"]), (45,55,55))
            self.assertEqual(row["missed_with_retry"], 0)


class StoppingTests(TestCase):
    def test_censoring(self):
        rows = km([(1,True),(1,False),(2,True),(H,False)])
        self.assertEqual((rows[0]["risk"],rows[1]["risk"]), (4,2))
        self.assertEqual(rows[-1]["survival"], .375)
        with self.assertRaises(ValueError):
            km([(1,False)])

    def test_joint_risk_and_marginals(self):
        for mask in range(4):
            joint = transition(mask, .2,.3,.1)
            naive = transition(mask, .2,.3,.1,True)
            self.assertAlmostEqual(sum(joint), 1)
            self.assertAlmostEqual(sum(naive), 1)
            for i in (1,2):
                self.assertAlmostEqual(joint[i]+joint[3], naive[i]+naive[3])
        self.assertAlmostEqual(joint[0], .1+.9*.2*.3)
        self.assertLess(naive[0],joint[0])

    def test_two_tick_all_deterministic_policies(self):
        # All 16 choices for the root and the 3 reachable live states at t=1.
        paths = list(enumerate_paths(BASE, 2))
        self.assertAlmostEqual(fsum(p for _,p in paths),1)
        costs = []
        for bits in product((False,True), repeat=4):
            tab = dict(zip(((0,3),(1,1),(1,2),(1,3)),bits))
            costs.append(fsum(w*replay(p,2,receipt("shared",2),"bellman",tab)["cost"]
                              for p,w in paths))
        self.assertAlmostEqual(solve(BASE,2)[1][0,3], min(costs))

    def test_fixed_and_adaptive_forward_cost(self):
        for due in (3,6,9):
            ticket = receipt("shared",due)
            paths = list(enumerate_paths(BASE,due))
            policy,values = solve(BASE,due)
            def evaluate(table):
                return fsum(w*replay(p,due,ticket,"bellman",table)["cost"] for p,w in paths)
            self.assertAlmostEqual(evaluate(policy),values[0,BOTH])
            for i in range(due+1):
                table = {s:s[0]>=i for s in policy}
                self.assertAlmostEqual(evaluate(table), fixed_cost(BASE,due,i))
                self.assertLessEqual(values[0,BOTH],fixed_cost(BASE,due,i)+1e-10)

    def test_absorbing_loss_and_independent_success(self):
        path = Path(3,1,1,10)
        self.assertEqual(replay(path,3,receipt("isolated",3),"deadline",{})["missed"],0)
        loss = replace(path,verified=4)
        self.assertEqual(replay(loss,3,receipt("isolated",3),"deadline",{})["missed"],1)
        self.assertEqual(replay(path,3,receipt("isolated",3),"now",{})["unnecessary"],1)

    def test_guarded_is_not_a_double_fault_guarantee(self):
        policy = solve(replace(BASE,common=ZERO),6)[0]
        single = Path(10,1,10,10)
        self.assertEqual(replay(single,6,receipt("isolated",6),"guarded",policy)["sent"],1)
        self.assertEqual(replay(single,6,receipt("unknown",6),"guarded",policy)["sent"],0)
        double = replace(single,spare=1)
        self.assertEqual(replay(double,6,receipt("isolated",6),"guarded",policy)["missed"],1)

    def test_no_future_access_in_decisions(self):
        table = {(t,m):t>=2 for t in range(6) for m in (1,2,3)}
        for future in (3,4,7):
            result = replay(Path(future,3,3,3),6,receipt("isolated",6),"bellman",table)
            self.assertEqual((result["sent"],result["cost"]),(2,alert_cost(4)))

    def test_paired_inputs_and_accounting(self):
        rows,paths,prices = simulate(learn()[0])
        self.assertEqual(len(paths),36000)
        for a,b in zip(paths[:9000],paths[-9000:],strict=True):
            self.assertEqual({**a,"regime":"hidden"},b)
        for r in rows:
            self.assertEqual(r["alerts"]-r["unnecessary"]+r["missed"],r["unresolved"])
            self.assertLessEqual(r["backup"],r["alerts"])
        self.assertTrue(all(p["option"]>=0 for p in prices))
