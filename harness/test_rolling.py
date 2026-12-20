import unittest
from itertools import product
from tempfile import TemporaryDirectory

from delivery import Lab
from delivery_replay import challenge, combined
from portfolio import CORNER, bound
from portfolio_replay import BUSY, case_at
from rolling import Episode, Fact, Snapshot, can_cover, reference, run
from rolling_replay import episode, PATTERNS, OUTAGES


class RollingTests(unittest.TestCase):
    def test_independent_enumerator(self):
        for slack, busy, t in product((50, 65, 80), BUSY, range(0, 85, 5)):
            c = case_at(slack, busy)
            self.assertEqual(can_cover(c, t), bound(c, t, (CORNER,)) == 0)
        self.assertFalse(can_cover(None, 0))

    def test_version_order_and_time(self):
        s = Snapshot(50)
        self.assertTrue(s.accept(Fact(10, 10, "calendar", 2, ())))
        self.assertFalse(s.accept(Fact(5, 15, "calendar", 1, BUSY[1])))
        self.assertFalse(s.accept(Fact(10, 20, "calendar", 2, ())))
        self.assertEqual(s.case().busy, ())
        with self.assertRaises(ValueError):
            Fact(15, 10, "calendar", 2, ())
        with self.assertRaises(ValueError):
            Episode("offgrid", 50, (Fact(3, 5, "device", 1, 30),))

    def test_cancellation_restores_time(self):
        case = episode("cancel", 50, 0, (0, 0))
        trace = []
        self.assertEqual(run(case, "witness", trace)["sent"], 40)
        self.assertEqual([r[3] for r in trace if r[0] in (0, 5, 20)], [40, 25, 40])
        self.assertGreater(run(episode("far", 50, 0, (0, 0)), "witness")["reused"], 0)

    def test_reference_under_latency_and_outage(self):
        ep = episode("lost", 50, 25, (35, 55))
        self.assertEqual(reference(ep), (20, False))
        self.assertEqual(reference(ep, True), (40, True))
        self.assertEqual(reference(ep, True, True), (55, False))
        self.assertEqual(run(ep, "witness")["sent"], 55)

    def test_no_lookahead_and_stale_witness(self):
        loss = episode("lost", 50, 25, (0, 0))
        normal = episode("stable", 50, 25, (0, 0))
        a, b = [], []
        self.assertEqual(run(loss, "witness", a)["bad_witness"], 1)
        self.assertEqual(run(normal, "witness", b)["bad_witness"], 0)
        self.assertEqual(a, b)
        fresh = run(loss, "witness", snapshot_age=0)
        self.assertEqual((fresh["sent"], fresh["status"]), (40, "conflict_proved"))
        self.assertEqual(run(loss, "witness", snapshot_age=25)["bad_witness"], 1)

    def test_fresher_can_delay_past_outage(self):
        ep = episode("cancel", 50, 10, (35, 55))
        self.assertEqual(reference(ep), (40, True))
        self.assertEqual(run(ep, "witness")["sent"], 25)
        fresh = run(ep, "witness", snapshot_age=0)
        self.assertEqual((fresh["pulled"], fresh["sent"], fresh["feasible"]), (25, 55, 0))

    def test_full_grid_policy_agreement(self):
        for pattern, slack, delay, outage in product(PATTERNS, (50, 65, 80), (0, 10, 25), OUTAGES):
            ep = episode(pattern, slack, delay, outage)
            ref = reference(ep, True, True)[0]
            full = run(ep, "event")
            self.assertEqual(full["sent"], ref, ep.key)
            for method in ("keys", "witness"):
                policy = run(ep, method)
                for k in ("sent", "boundary", "status", "bad_witness"):
                    self.assertEqual(full[k], policy[k], (ep.key, k))


class DeliveryTests(unittest.TestCase):
    def setUp(self):
        folder = TemporaryDirectory(prefix="simon04_test_")
        self.addCleanup(folder.cleanup)
        self.lab = Lab(folder.name)
        self.lab.apply("plan", 0, "plan", 1, 20, 40)

    def ask(self):
        self.lab.apply("due", 20, "tick", 1)
        self.lab.flush(20)

    def test_approval_and_verification_separate(self):
        lab = self.lab
        lab.apply("early", 10, "approve", 1)
        self.assertFalse(lab.state()["approved"])
        self.ask()
        lab.apply("yes", 25, "approve", 1)
        lab.apply("yes", 25, "approve", 1)
        lab.apply("yes-again", 25, "approve", 1)
        lab.apply("premature", 25, "verify", 1)
        lab.flush(25)
        self.assertFalse(lab.state()["verified"])
        self.assertEqual(lab.effects(), [("1/ask", 20), ("1/draft", 25)])
        lab.apply("proof", 30, "verify", 1)
        self.assertTrue(lab.state()["verified"])
        with self.assertRaises(ValueError):
            lab.apply("yes", 25, "approve", 2)

    def test_revoked_pending_and_stale_input(self):
        lab = self.lab
        self.ask()
        lab.apply("yes", 25, "approve", 1)
        lab.apply("lost", 30, "risk", 2)
        lab.apply("stale", 30, "plan", 1, 30, 50)
        lab.flush(30)
        lab.apply("invalid", 35, "approve", 2)
        lab.flush(35)
        self.assertFalse(lab.state()["approved"])
        self.assertEqual(lab.effects(), [("1/ask", 20), ("2/ask", 30)])
        self.assertIn(("1/draft", "obsolete"), lab.queue())

    def test_expiry_before_dispatch(self):
        self.ask()
        self.lab.apply("yes", 30, "approve", 1)
        self.lab.flush(40)
        self.assertIn(("1/draft", "expired"), self.lab.queue())
        self.assertEqual(self.lab.effects(), [("1/ask", 20)])
        self.assertFalse(self.lab.state()["verified"])

    def test_no_silent_consent(self):
        self.ask()
        for t in (25, 30, 35, 40, 50):
            self.lab.apply(str(t), t, "tick", 1)
            self.lab.flush(t)
        self.lab.apply("late", 50, "approve", 1)
        self.lab.flush(50)
        self.assertEqual(self.lab.effects(), [("1/ask", 20), ("1/final", 30)])
        self.assertFalse(self.lab.state()["approved"])

    def test_actual_crash_boundaries(self):
        for point in ("uncommitted", "queued", "accepted", "recorded"):
            self.assertEqual(challenge("draft", point, True)["accepted"], 1)
        self.assertEqual(challenge("draft", "accepted", False)["duplicates"], 1)

    def test_combined_timeline(self):
        self.assertEqual([row["boundary"] for row in combined(50)][:4], [40, 25, 10, 15])
        self.assertEqual([row["boundary"] for row in combined(65)][:4], [55, 25, 20, 15])


if __name__ == "__main__":
    unittest.main()
