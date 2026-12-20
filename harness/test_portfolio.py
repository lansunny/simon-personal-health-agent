"""Experiment 02: independent grid scheduling and optional linear-program audits."""
import unittest
from itertools import permutations, product
from dataclasses import replace
from importlib.util import find_spec

from portfolio import (Case, WORLDS, PRIOR, OUTSIDE, VERIFY, RESERVE, STEP, plans, CORNER, advise,
                       bound, window, dro, cvar, evaluate, select, simulate, independent)
from portfolio_replay import case_at, BUSY


def all_fit(case, sent, worlds=WORLDS):
    """Separate feasibility checker using occupied slots, not the event simulator.

    A shared outage is in support. All three must therefore take local routes.
    Search both stage orders directly; any delay can be left-shifted to free slots.
    """
    n = len(case.goals)
    unavailable = {t for l, r in case.busy for t in range(l, r, STEP)}
    for u, v in product(permutations(range(n)), repeat=2):
        good = True
        for w in worlds:
            clock = sent + w.delivery
            approvals = {}
            for i in u:
                length = case.goals[i].review + w.extra_review
                while not unavailable.isdisjoint(range(clock, clock + length, STEP)):
                    clock += STEP
                clock += length
                approvals[i] = clock
            device = case.device_free
            for i in v:
                g = case.goals[i]
                device = max(device, approvals[i]) + g.local + w.local_lag + VERIFY
                if device > g.deadline - RESERVE:
                    good = False
                    break
            if not good:
                break
        if good:
            return True
    return False


class RiskTest(unittest.TestCase):
    def test_count(self):
        self.assertEqual(len(set(plans(3))), 342)

    def test_every_joint_window(self):
        for args in product((-25, 0, 20, 50, 80), BUSY, (0, 55), (0, 80)):
            s, b, d, gap = args
            case = case_at(s, b, d, spacing=gap)
            result = window(case)
            if result.last_safe is None:
                self.assertFalse(all_fit(case, 0), args)
                self.assertEqual(result.alert_at, 0)
            else:
                self.assertTrue(all_fit(case, result.last_safe), args)
                self.assertFalse(all_fit(case, result.last_safe + STEP), args)
                self.assertLessEqual(result.last_safe, independent(case))
            self.assertEqual(result.minimum_loss, min(max(r.hard) for r in evaluate(case, 0)))
            if result.last_best is not None:
                self.assertEqual(bound(case, result.last_best), result.minimum_loss)
                self.assertGreater(bound(case, result.last_best + STEP), result.minimum_loss)

    def test_busy_event(self):
        self.assertEqual(window(case_at(50)).last_safe, 50)
        case = case_at(50, BUSY[1])
        self.assertEqual(window(case, now=10).alert_at, 25)
        late = window(case, now=35)
        self.assertEqual((late.alert_at, late.last_safe, late.minimum_loss), (35, None, 65))
        self.assertEqual(window(case, now=26).alert_at, 26)

    def test_compound_failure_window(self):
        for s, b, d, gap in product((-25, 0, 20, 50, 80), BUSY, (0, 55), (0, 80)):
            case = case_at(s, b, d, spacing=gap)
            w, plan = advise(case)
            if w.last_safe is None:
                self.assertFalse(all_fit(case, 0, (CORNER,)))
                self.assertEqual(w.alert_at, 0)
            else:
                self.assertTrue(all_fit(case, w.last_safe, (CORNER,)))
                self.assertFalse(all_fit(case, w.last_safe+STEP, (CORNER,)))
            self.assertEqual(w.minimum_loss, bound(case, 0, WORLDS+(CORNER,)))
            if plan is not None:
                for world in WORLDS+(CORNER,):
                    self.assertLessEqual(simulate(case, plan, w.alert_at, world)[0], w.minimum_loss)

    def test_out_of_time_no_plan(self):
        timing, plan = advise(case_at(0), now=250)
        self.assertIsNone(plan)
        self.assertEqual(timing.alert_at, 250)

    def test_no_projection_past_deadline(self):
        w = window(case_at(0), now=400)
        self.assertEqual((w.alert_at, w.last_safe, w.last_best), (400, None, None))

    def test_different_priorities(self):
        case = case_at(50, BUSY[1])
        goals = tuple(replace(g, miss=500) if i == 1 else g for i, g in enumerate(case.goals))
        changed = Case(goals, case.busy)
        r = select(changed, evaluate(changed, 35))[0]["损失优先"]
        self.assertLess(max(r.hard), 500)
        self.assertNotEqual(max(r.hard), 65)

    def test_oracle_only_for_regret(self):
        case = case_at(0)
        rows = evaluate(case, 0)
        chosen, oracle = select(case, rows)
        self.assertEqual(oracle, tuple(min(row.loss[i] for row in rows) for i in range(6)))
        for r in chosen.values():
            for j, w in enumerate(WORLDS):
                self.assertEqual(simulate(case, r.plan, 0, w), (r.hard[j], r.loss[j]))
            self.assertEqual(simulate(case, r.plan, 0, OUTSIDE)[0], 205)

    def test_no_overlap_or_premature_start(self):
        c = case_at(20, BUSY[3], 55)
        for p in plans(3):
            for w in WORLDS:
                trace = []
                simulate(c, p, 0, w, trace)
                person, device = w.delivery, c.device_free
                ready = {}
                for i, label, start, end in trace:
                    if label == "确认":
                        self.assertGreaterEqual(start, person)
                        self.assertTrue(all(end <= a or start >= b for a, b in c.busy))
                        ready[i] = person = end
                    else:
                        self.assertGreaterEqual(start, max(ready[i], device))
                        device = end

    def test_tail(self):
        self.assertAlmostEqual(cvar((0, 50, 100), (.85, .13, .02)), 60)
        self.assertAlmostEqual(dro((10, 30), (.7, .3), .2), 20)
        self.assertAlmostEqual(dro((10, 30), (.7, .3), 1), 30)
        self.assertAlmostEqual(dro((10, 30), (.7, .3), 0), 16)

    @unittest.skipUnless(find_spec("scipy"), "Optional external LP cross-check")
    def test_against_linear_programs(self):
        import numpy as np
        from scipy.optimize import linprog

        p = np.array(PRIOR)
        eye = np.eye(len(p))
        for row in evaluate(case_at(0, BUSY[1]), 25)[::19]:
            # CVaR = maximum expectation with density at most 1/(1-alpha).
            losses = np.array(row.loss)
            result = linprog(-losses, A_eq=[np.ones(6)], b_eq=[1.0],
                             bounds=[(0, 10 * x) for x in p])
            self.assertTrue(result.success)
            self.assertAlmostEqual(-result.fun, cvar(row.loss))
            # Introduce z >= abs(q-p). Total variation is half the L1 distance.
            for radius in (0, .1, .5, 1):
                result = linprog(np.r_[-losses, np.zeros(6)],
                                 A_ub=np.vstack([np.c_[eye, -eye], np.c_[-eye, -eye],
                                                 np.r_[np.zeros(6), np.ones(6)]]),
                                 b_ub=np.r_[p, -p, 2*radius],
                                 A_eq=[np.r_[np.ones(6), np.zeros(6)]], b_eq=[1])
                self.assertTrue(result.success)
                self.assertAlmostEqual(-result.fun, dro(row.loss, radius=radius))


if __name__ == "__main__":
    unittest.main()
