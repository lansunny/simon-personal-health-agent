import unittest
from dataclasses import replace
from random import Random

from guard import guard
from portfolio import CORNER, dro, mean, window
from portfolio_replay import BUSY, case_at
from search import Config, Engine, replay, score
from search_oracle import exhaustive, hard_milp
from search_replay import generated


class SearchTests(unittest.TestCase):
    def test_score_matches_float_reference(self):
        rng = Random(11)
        for _ in range(100):
            losses = tuple(rng.randrange(301) for _ in range(6))
            self.assertEqual(score(5, losses, 7),
                             (5, 700+round(100*dro(losses)), 700+round(100*mean(losses))))

    def test_seed_and_monotone_replayed_upper(self):
        case = generated(4, 102)
        exact = exhaustive(case, 0)
        e = Engine(case, 0, Config(width=4, defer=True))
        prev = e.advance(0)
        self.assertEqual((prev.expanded, prev.completions), (0, 1))
        for b in (1, 7, 16, 64, 256, 500):
            r = e.advance(b)
            self.assertLessEqual(r.lower, exact)
            self.assertLessEqual(exact, r.upper)
            self.assertEqual(replay(case, 0, r.plan), r.upper)
            self.assertLessEqual(r.upper, prev.upper)
            if b == 256:
                self.assertEqual(r.upper[0], exact[0])
                self.assertGreater(r.upper, exact)
                self.assertFalse(r.proven)
            prev = r
        self.assertTrue(prev.proven)
        self.assertGreater(prev.repeated, 0)
        self.assertGreater(prev.dominated, 0)
        with self.assertRaises(ValueError):
            e.advance(5)

    def test_resume_equals_one_shot(self):
        case = generated(6, 102)
        for cfg in (Config(), Config(dive=True), Config(width=4), Config(width=4, defer=True)):
            resumed = Engine(case, 0, cfg)
            for b in (0, 1, 9, 21, 55, 128):
                self.assertEqual(resumed.advance(b), Engine(case, 0, cfg).advance(b))

    def test_exhaustion_and_external_reference(self):
        for case in (case_at(50), case_at(20, BUSY[2]), generated(4, 102)):
            target = exhaustive(case, 0)
            self.assertEqual(hard_milp(case, 0), target[0])
            for cfg in (Config(), Config(memo="exact"), Config(dive=True),
                        Config(width=4, defer=True)):
                r = Engine(case, 0, cfg).advance(5000)
                self.assertEqual(r.lower, target)
                self.assertEqual(r.upper, target)
                self.assertEqual(r.discarded, 0)

    def test_permanent_discard_not_proof(self):
        case = case_at(20, BUSY[2])
        r = Engine(case, 0, Config(width=1)).advance(5000)
        opt = exhaustive(case, 0)
        self.assertGreater(r.discarded, 0)
        self.assertLessEqual(r.lower, opt)
        self.assertGreater(r.upper, opt)
        self.assertFalse(r.proven)
        self.assertNotEqual(r.plan.approvals, r.plan.executions)

    def test_milp_domain(self):
        case = case_at(50)
        with self.assertRaises(ValueError):
            hard_milp(case, 1)
        self.assertEqual(hard_milp(case, 500), sum(g.miss for g in case.goals))
        with self.assertRaises(ValueError):
            exhaustive(generated(6, 100), 0)

    def test_assumptions(self):
        case = case_at(50)
        with self.assertRaises(ValueError):
            Engine(replace(case, goals=(replace(case.goals[0], quality=101),)), 0)
        for cfg in (Config(memo="bad"), Config(width=1, dive=True), Config(defer=True)):
            with self.assertRaises(ValueError):
                Engine(case, 0, cfg)


class GuardTests(unittest.TestCase):
    def test_unresolved_is_not_conflict(self):
        case = generated(3, 309)
        low = guard(case, 0, 16)
        self.assertEqual((low.status, low.alert_at), ("unresolved", 0))
        self.assertIsNone(low.conflict_by)
        self.assertFalse(low.exact)
        high = guard(case, 0, 64)
        self.assertEqual((high.status, high.alert_at), ("protected", 10))
        self.assertTrue(high.exact)
        self.assertEqual(high.alert_at, window(case, worlds=(CORNER,)).last_safe)

    def test_new_meeting_changes_limit(self):
        old = guard(case_at(50), 0, 64)
        changed = case_at(50, BUSY[1])
        low = guard(changed, 10, 0)
        high = guard(changed, 10, 16)
        self.assertEqual((old.alert_at, low.alert_at, high.alert_at), (40, 20, 25))
        self.assertFalse(low.exact)
        self.assertTrue(high.exact)
        self.assertEqual(high.conflict_by, 30)
        self.assertEqual(replay(changed, high.alert_at, high.witness)[0], 0)
        conflict = guard(changed, 36, 16)
        self.assertEqual((conflict.status, conflict.alert_at), ("conflict_proved", 36))
        self.assertIsNone(conflict.witness)

    def test_budget_is_shared_and_no_late_alert(self):
        for case in (case_at(50), case_at(80, BUSY[3]), generated(3, 309)):
            for now in (0, 7, 26, 500):
                target = window(case, now, (CORNER,)).alert_at
                for b in (0, 5, 16, 64):
                    a = guard(case, now, b)
                    self.assertLessEqual(a.expanded, b)
                    self.assertLessEqual(now, a.alert_at)
                    self.assertLessEqual(a.alert_at, target)
                    if a.exact:
                        self.assertEqual(a.alert_at, target)
                    if a.alert_at > now:
                        self.assertEqual(replay(case, a.alert_at, a.witness)[0], 0)

    def test_splitting_work_can_cost_a_good_witness(self):
        case = generated(8, 203)
        direct = guard(case, 0, 64)
        split = guard(case, 0, 64, reserve=True)
        self.assertEqual((direct.alert_at, split.alert_at), (75, 10))
        for a in (direct, split):
            self.assertLessEqual(a.expanded, 64)
            self.assertEqual(replay(case, a.alert_at, a.witness)[0], 0)
            self.assertFalse(a.exact)


if __name__ == "__main__":
    unittest.main()
