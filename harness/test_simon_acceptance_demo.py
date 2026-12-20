from tempfile import TemporaryDirectory
import unittest

from simon_acceptance_demo import same_head, scenario


class AcceptanceDemoTests(unittest.TestCase):
    def run_case(self, mode):
        with TemporaryDirectory() as base:
            return scenario(base, mode)

    def test_timeline_and_rearm(self):
        r = self.run_case("normal")
        self.assertEqual([(e["tick"], e.get("result")) for e in r["events"] if e.get("result")],
                         [(0,"simulated_start_recorded"),(2,"STALE_PLAN"),(3,"FRESH_OBSERVATION_REQUIRED"),
                          (5,"not_scheduled_now"),(6,"simulated_start_recorded")])
        self.assertEqual((r["summary"]["local_intents"], r["summary"]["recorded_execution_starts"]), (1, 1))

    def test_missing_sample(self):
        s = self.run_case("missing-sample")["summary"]
        self.assertEqual((s["local_intents"], s["recorded_execution_starts"]), (0, 0))

    def test_local_intent_is_not_review(self):
        r = self.run_case("missing-review")
        self.assertEqual(r["events"][-1]["result"], "no_elapsed_simulated_review")
        self.assertEqual((r["summary"]["local_intents"],r["summary"]["recorded_execution_starts"]), (1, 0))

    def test_old_receipt_survives_without_current_permission(self):
        r = self.run_case("superseded-evidence")
        end = r["events"][-1]
        self.assertEqual((end["current"],end["historical_receipt"]), ("NO_ROBUST_SLOT","LOCAL_NOTE"))
        self.assertEqual((r["summary"]["local_intents"],r["summary"]["recorded_execution_starts"]), (1,0))

    def test_different_hash_fails_even_with_equal_revision_and_slots(self):
        base = dict(scope="demo", active_plan_rev=3, active_plan_hash="aa", active_starts={"A":[0,6]})
        with self.assertRaisesRegex(RuntimeError, "不一致"):
            same_head(base, dict(base, active_plan_hash="bb"))


if __name__ == "__main__":
    unittest.main()
