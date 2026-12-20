"""Offline checks. Exhaustive checks are confined to the finite model below."""
import unittest
from dataclasses import replace
from itertools import combinations, product

from model import (Case, DEV, Delays, Guard, NEVER, QUERY, STEP, finish, latest,
                   optimize, select_backup)
from replay import CASES, World, evaluate, grid


class PhaseZero(unittest.TestCase):
    def test_complement(self):
        self.assertEqual(select_backup("topk"), "fast")
        self.assertEqual(select_backup("robust"), "local")
        # Swapping failure modes must change the choice.
        matrix = dict(main=(100, 0, 0), fast=(0, 80, 80), local=(0, 90, 0))
        self.assertEqual(select_backup("robust", matrix), "fast")

    def test_latest_really_is_last(self):
        for case, t in zip(CASES, (100, 70, 40), strict=True):
            bound = case.bound("local")
            self.assertEqual(latest(case, bound), t)
            self.assertGreater(finish(t + STEP, bound, case) + case.reserve, case.deadline)
            for delays in product((0, 5, 10), (5, 10, 15, 20),
                                  range(5, bound.run + 1, 5), (5, 10)):
                self.assertLessEqual(finish(t, Delays(*delays), case) + case.reserve,
                                     case.deadline)

    def test_no_window(self):
        case = Case(deadline=40)
        self.assertIsNone(latest(case, case.bound("local")))
        r = evaluate(case, World("slow", NEVER, True))
        self.assertEqual((r["sent"], r["reason"], r["failed"]),
                         (0, "bounded_recovery_already_lost", 1))

    def test_calendar_change(self):
        g = Guard()
        g.tick(60, 100)
        g.tick(85, 70)
        self.assertEqual(g.final_sent, 85)
        self.assertEqual(g.reason, "bounded_recovery_already_lost")

    def test_late_query(self):
        r = evaluate(CASES[0], World("nominal", 0, True, reply_delay=180))
        self.assertEqual((r["sent"], r["unnecessary"]), (100, 1))

    def test_same_tick_success_wins(self):
        r = evaluate(CASES[0], World("nominal", 95, True), query_policy="last")
        self.assertIsNone(r["sent"])

    def test_idempotent_escalation(self):
        g = Guard()
        for t in (10, 10, 20, 70, 70, 80):
            g.tick(t, 70, "failed")
        self.assertEqual((g.sent, g.final_sent), (10, 70))

    def test_ack_is_not_success(self):
        g = Guard()
        g.tick(10, 70, "failed")
        g.tick(25, 70, acknowledged=True)
        g.tick(70, 70)
        self.assertFalse(g.verified)
        self.assertIsNone(g.final_sent)

    def test_broken_assumptions(self):
        w = World("slow", NEVER, True)
        for key in (dict(ack=False), dict(extra_delay=15), dict(reachable=False),
                    dict(kind="local_corrupt")):
            self.assertEqual(evaluate(CASES[0], replace(w, **key))["failed"], 1)

    def test_no_future_access(self):
        for kind in ("nominal", "slow", "shared_outage"):
            r = evaluate(CASES[0], World(kind, NEVER, True))
            self.assertEqual((r["sent"], r["reason"]), (100, "unresolved_at_cutoff"))

    def test_dp_against_exhaustive(self):
        def cost(times, limit):
            value = 0
            for s in DEV:
                hits = [i for i, t in enumerate(times) if t >= s.ready]
                calls = hits[0] + 1 if hits else len(times)
                stop = times[hits[0]] + QUERY if hits else limit
                loss = 8 * int(s.success and not hits) + (
                    0 if s.success else 0.08 * max(0, stop - s.ready))
                value += s.weight * (calls + loss)
            return value / sum(s.weight for s in DEV)
        for limit in (0, 40, 70, 100):
            best, chosen = optimize(limit)
            exact = min(cost(ts, limit) for n in range(4)
                        for ts in combinations(range(0, limit - QUERY + 1, STEP), n))
            self.assertAlmostEqual(exact, best)
            self.assertAlmostEqual(exact, cost(chosen, limit))

    def test_bounded_grid(self):
        rows = [evaluate(c, w) for c, w in grid()]
        self.assertEqual(len(rows), 126)
        self.assertTrue(all(r["calls"] <= 3 for r in rows))
        self.assertFalse(any(r["failed"] or r["after_safe"] for r in rows))


if __name__ == "__main__":
    unittest.main()
