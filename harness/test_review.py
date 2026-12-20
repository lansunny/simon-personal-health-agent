"""Regression tests for the public scheduling and model handoff boundaries."""
from pathlib import Path
from tempfile import TemporaryDirectory
import unittest

from deepseek_calendar import read, responses
from calendar_tool import Calendar
from handoff import Alarm, Pair, publish
from harness import schedule, trace, verify
from portfolio_replay import BUSY, case_at


class ProposalBoundary(unittest.TestCase):
    def test_reject_malformed_or_ambiguous_slots(self):
        tool = Calendar(("Monday",), 60, (), (), False)
        slot = "Monday, 14:30 - 15:30"
        for bad in (None, 17, [slot], "Do NOT use " + slot, slot + " or " + slot,
                    slot + "\nCancelled", "Monday, 14:10 - 15:10"):
            with self.subTest(answer=bad):
                self.assertTrue(tool.issue(bad))
                self.assertEqual(verify(tool, bad, fallback=False).source, "abstain")
                self.assertEqual(verify(tool, "invalid", lambda *_: bad, False).source, "abstain")
                repaired = verify(tool, bad)
                self.assertEqual((repaired.source, repaired.value), ("solver", "Monday, 09:00 - 10:00"))
        self.assertEqual(verify(tool, "  " + slot + "\n").source, "initial")

    def test_duplicate_cache_ids_rejected(self):
        with TemporaryDirectory() as root:
            path = Path(root) / "bad.jsonl"
            path.write_text('{"key":"x"}\n' * 2, encoding="utf-8")
            with self.assertRaises(ValueError):
                read(path)

    def test_incomplete_or_cross_model_results_rejected(self):
        with TemporaryDirectory() as root:
            path = Path(root) / "reply.jsonl"
            row = '{"key":"k","requested":"m","model":"m","answer":"a","finish":"stop"}'
            path.write_text(row, encoding="utf-8")
            self.assertEqual(list(responses(path, {"k"})), ["k"])
            with self.assertRaises(ValueError):
                responses(path, {"wrong"})
            with self.assertRaises(ValueError):
                responses(path, {"k"}, ("m", "other"))
            path.write_text(row.replace("stop", "length"), encoding="utf-8")
            with self.assertRaises(ValueError):
                responses(path, {"k"})


class ScheduleBoundary(unittest.TestCase):
    def test_competing_staged_binding_leaves_old_timer_live(self):
        with TemporaryDirectory() as root, Pair(root) as p:
            old = schedule(p, "reserved", 1, case_at(50), 0).alarm
            p.arm(Alarm(old.job, 2, 30, 30))
            with self.assertRaises(RuntimeError):
                schedule(p, old.job, 2, case_at(50, BUSY[1]), 10, previous=old)
            p.call("tick", 30)
            p.call("tick", 40)
            self.assertEqual([r[0] for r in trace(p, old.job)], [1])

    def test_no_reactivation_after_cancellation(self):
        with TemporaryDirectory() as root, Pair(root) as p:
            old = schedule(p, "cancelled", 1, case_at(50), 0).alarm
            publish(p.sink, Alarm(old.job, 2, 1, 1), active=False)
            with self.assertRaises(RuntimeError):
                schedule(p, old.job, 3, case_at(50), 2, previous=old)
            p.call("tick", 40)
            self.assertEqual(trace(p, old.job), [])

    def test_previous_must_match_even_when_moving_earlier(self):
        with TemporaryDirectory() as root, Pair(root) as p:
            old = schedule(p, "changed", 1, case_at(50), 0).alarm
            live = schedule(p, old.job, 2, case_at(50), 1, previous=old).alarm
            for wrong in (None, old, Alarm(old.job, 2, 41, 41)):
                with self.subTest(wrong=wrong), self.assertRaises(RuntimeError):
                    schedule(p, old.job, 3, case_at(50, BUSY[1]), 10, previous=wrong)
            # Reject bad predecessors before they occupy a future timer revision.
            schedule(p, old.job, 3, case_at(50), 10, previous=live)
            p.call("tick", 25)
            p.call("tick", 40)
            self.assertEqual([r[0] for r in trace(p, old.job)], [3])

    def test_receipt_between_registration_and_publication(self):
        with TemporaryDirectory() as root, Pair(root) as p:
            old = schedule(p, "race", 1, case_at(50), 0).alarm
            arm = p.arm

            def interleaved(alarm):
                acks = arm(alarm)
                p.call("tick", 40)
                return acks

            p.arm = interleaved
            with self.assertRaises(RuntimeError):
                schedule(p, old.job, 2, case_at(50), 1, previous=old)
            p.call("tick", 40)
            self.assertEqual([r[0] for r in trace(p, old.job)], [1])

    def test_unsafe_experiment_modes_rejected(self):
        with TemporaryDirectory() as root, Pair(root, mode="dedup") as p:
            with self.assertRaises(ValueError):
                schedule(p, "unsafe", 1, case_at(50), 0)
