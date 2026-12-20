"""Order-independent handling of contradictory revisioned inputs, no I/O."""
import unittest
from rolling import Episode, Fact, METHODS, Monitor, Snapshot, reference, run


def fact(t, key, version, value):
    return Fact(t, t, key, version, value)


class RollingConflictTests(unittest.TestCase):
    def test_both_permutations_every_monitor(self):
        yes, no = (fact(10, "copy", 1, v) for v in (True, False))
        for facts in ((yes, no), (no, yes)):
            ep = Episode("conflict", 50, facts)
            self.assertEqual(reference(ep), (10, None))
            for method in METHODS:
                with self.subTest(facts=facts, method=method):
                    r = run(ep, method)
                    self.assertEqual((r["sent"], r["status"], r["feasible"], r["source_conflicts"]),
                                     (10, "source_conflict", None, ("copy",)))

    def test_late_conflict_invalidates_unchanged_version_and_newer_can_recover(self):
        s, monitor = Snapshot(50), Monitor("witness")
        self.assertTrue(s.accept(fact(0, "copy", 1, True)))
        self.assertIsNone(monitor.tick(0, s, True))
        self.assertTrue(s.accept(fact(10, "copy", 1, False)))
        alarm = monitor.tick(10, s, True)
        self.assertEqual(alarm.advice.status, "source_conflict")
        self.assertFalse(alarm.advice.exact)
        self.assertIsNone(alarm.advice.witness)
        self.assertFalse(s.accept(fact(15, "copy", 1, True)))
        self.assertTrue(s.accept(fact(20, "copy", 2, True)))
        self.assertFalse(s.accept(fact(25, "copy", 1, False)))
        self.assertIsNone(monitor.tick(25, s, True))
        self.assertEqual(monitor.current.advice.status, "protected")

    def test_identical_replay_and_non_dependency_do_not_alert(self):
        first = fact(5, "calendar", 1, ())
        ep = Episode("unrelated", 50, (first, first, fact(10, "news", 1, 2), fact(10, "news", 1, 3)))
        self.assertEqual(run(ep, "witness")["sent"], 40)

    def test_delayed_conflict_is_not_visible_early(self):
        ep = Episode("late", 50, (fact(5, "copy", 1, True), Fact(5, 50, "copy", 1, False)))
        r = run(ep, "witness")
        self.assertEqual((r["sent"], r["status"], r["stale"], r["feasible"], r["bad_witness"]),
                         (40, "protected", 1, None, None))
        pulled = run(ep, "witness", snapshot_age=0)
        self.assertEqual((pulled["sent"], pulled["status"]), (40, "source_conflict"))
