from dataclasses import replace
from tempfile import TemporaryDirectory
import unittest
from unittest.mock import patch

from handoff import Pair, db, effects
from phase1_composition_replay import CONTROL_RELEASES, reference
from phase1_duo_admission import (FIXTURES, Issue, PREFIX, audit, choose, fixture,
                                  local_admit, prove, validate)


class Phase1DuoTests(unittest.TestCase):
    def test_prior_counterexample_across_topologies_and_releases(self):
        names = {"separate":"independent", "review":"approval_shared",
                 "executor":"executor_shared", "both":"both_shared"}
        for top, label in names.items():
            duo = fixture(((105,10,10), (110,10,10)), top)
            self.assertEqual(choose(duo).releases[0], {
                "separate":40, "review":25, "executor":15, "both":15}[top])
            for release in CONTROL_RELEASES.values():
                self.assertEqual(prove(duo, release, 0) is not None,
                                 reference(release, label).lost == 0)

    def test_audit_frozen_fixtures(self):
        r = audit()
        self.assertEqual(r["fixtures"], 28)
        self.assertGreater(r["separate_false_protection"], 0)
        self.assertGreater(r["stagger_delayed_issues_cases"], 0)
        for row in r["rows"]:
            b, s = row["bundled"], row["staggered"]
            if not b:
                self.assertIsNone(s)
                continue
            self.assertGreaterEqual(min(s), min(b))
            self.assertGreaterEqual(sum(s), sum(b))
            self.assertTrue(all(x <= y for x, y in zip(s, row["solo_latest"], strict=True)))

    def test_equal_deadline_has_no_reason_to_add_a_reminder(self):
        issues = fixture(((105,10,10),(105,10,10)), "separate")
        self.assertEqual(choose(issues).releases, (40,40))
        self.assertEqual(choose(issues, mode="staggered").releases, (40,40))

    def test_witness_validation_checks_full_admission_contract(self):
        issues = fixture(FIXTURES[1][2], "both")
        p = choose(issues, mode="staggered")
        self.assertTrue(validate(issues, p.releases, p.stages, p.now))
        stage = p.stages[0]
        for fake in (p.stages[:-1], (stage,) + p.stages[:-1],
                     (replace(stage, resource="review/other"),) + p.stages[1:],
                     (replace(stage, start=stage.start + 1),) + p.stages[1:]):
            self.assertFalse(validate(issues, p.releases, fake, p.now))
        self.assertFalse(validate(issues, p.releases, p.stages, min(p.releases)+5))
        self.assertIsNone(choose(fixture(FIXTURES[2][2], "both"), now=10))
        with self.assertRaises(ValueError):
            Issue("A", 90, "executor/incompatible", "executor/B", 20, 30)

    def test_blocks_proofless_and_denied_without_timer_rows(self):
        issues = fixture(FIXTURES[1][2], "both")
        p = choose(issues)
        with TemporaryDirectory() as f, Pair(f) as pair:
            with self.assertRaises(PermissionError):
                local_admit(pair, issues, p)
            with self.assertRaises(ValueError):
                local_admit(pair, issues, None, permit_local=True)
            with self.assertRaises(ValueError):
                local_admit(pair, issues, replace(p,stages=p.stages[:-1]), permit_local=True)
            with db(pair.sink) as c:
                self.assertEqual(c.execute("SELECT * FROM current").fetchall(), [])
            for file in pair.files.values():
                with db(file) as c:
                    self.assertEqual(c.execute("SELECT * FROM timers").fetchall(), [])

    def test_staged_group_failure_is_not_partial_publication(self):
        issues = fixture(FIXTURES[1][2], "both")
        p = choose(issues, mode="staggered")
        self.assertEqual(len(set(p.releases)), 2)
        with TemporaryDirectory() as f, Pair(f) as pair:
            arm = pair.arm
            def fail_second(a):
                if a.target == max(p.releases):
                    raise RuntimeError("synthetic second registration fails")
                return arm(a)
            with patch.object(pair, "arm", side_effect=fail_second):
                with self.assertRaisesRegex(RuntimeError, "second registration"):
                    local_admit(pair, issues, p, permit_local=True)
            with db(pair.sink) as c:
                self.assertEqual(c.execute("SELECT * FROM current").fetchall(), [])
            pair.call("tick", min(p.releases))
            self.assertEqual(effects(pair.sink, PREFIX + str(min(p.releases))), [])
            groups = local_admit(pair, issues, p, permit_local=True)
            for t in groups:
                pair.call("tick", t)
                pair.call("tick", t)
            self.assertEqual(local_admit(pair, issues, p, permit_local=True), groups)
            for t in groups:
                rows = effects(pair.sink, PREFIX + str(t))
                self.assertEqual([(r, at, stale) for r, _, at, stale in rows], [(1,t,0)])
            with self.assertRaisesRegex(RuntimeError, "rebind"):
                local_admit(pair, issues, choose(issues), permit_local=True)


if __name__ == "__main__":
    unittest.main()
