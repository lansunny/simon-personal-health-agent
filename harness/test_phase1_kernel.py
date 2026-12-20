"""End-to-end local Phase 1 tests. Run: python -B -X utf8 -m unittest -v test_phase1_kernel"""
import json
from pathlib import Path
import subprocess
import sys
from tempfile import TemporaryDirectory
import unittest

from phase1_kernel import DEMO, Kernel

CLI = Path(__file__).with_name("phase1_kernel.py")


def cli(folder, verb, *opts, expected=0):
    ret = subprocess.run([sys.executable, "-B", "-X", "utf8", str(CLI), verb,
                          "--state", str(folder), *opts], capture_output=True, timeout=30)
    if ret.returncode != expected:
        raise AssertionError(f"return code {ret.returncode}, stderr: {ret.stderr!r}")
    return json.loads(ret.stdout.decode("utf-8")) if expected == 0 else None


class KernelTests(unittest.TestCase):
    def test_cli_pause_and_resume_matches_uninterrupted(self):
        with TemporaryDirectory() as f, TemporaryDirectory() as ref:
            cli(f, "seed")
            partial = cli(f, "resume", "--stop-after", "2")
            self.assertEqual(partial["pending"], ["early", "old"])
            self.assertEqual(partial["local_receipts"], [])
            self.assertEqual([r["target"] for r in partial["applied"]], [40,25])
            expected = cli(ref, "demo")
            done = cli(f, "resume")
            self.assertEqual(done, expected)
            self.assertEqual(done["local_receipts"], [{"rev":2,"at":25,"stale":False}])
            self.assertEqual(cli(f, "demo"), expected)

    def test_actual_controller_crash_after_each_event(self):
        with TemporaryDirectory() as ref:
            expected = cli(ref, "demo")
        for i, e in enumerate(DEMO):
            with self.subTest(event=e[0]), TemporaryDirectory() as f:
                cli(f, "seed")
                cli(f, "resume", "--fail-after-effect", e[0], expected=73)
                cut = cli(f, "status")
                self.assertEqual(cut["pending"][0], e[0])
                self.assertEqual(len(cut["applied"]), i)
                self.assertEqual(len(cut["local_receipts"]), int(i >= 2))
                self.assertEqual(cli(f, "resume"), expected)
                self.assertEqual(cli(f, "resume"), expected)

    def test_scopes_and_invalid_replays(self):
        with TemporaryDirectory() as f:
            k = Kernel(f)  # no grant by default
            with self.assertRaises(PermissionError):
                k.post("bad", "send.email", 0, {})
            with self.assertRaises(ValueError):
                k.post("bad", "observe", 0, {"busy":[[40,5]], "budget":64})
            self.assertFalse(k.report()["pending"])
            for e in DEMO:
                k.post(*e)
            self.assertEqual(k.post(*DEMO[1]), 2)
            with self.assertRaises(ValueError):
                k.post("meeting", "observe", 10, {"busy":[], "budget":64})
            with self.assertRaises(ValueError):
                k.post("backdated", "tick", 4, {})
            with self.assertRaises(ValueError):
                Kernel(f, allow_notice=True)  # cannot broaden existing scope
            k.drain()
            self.assertEqual(k.report()["local_receipts"], [])
            self.assertEqual(k.report()["applied"][0]["status"], "notice_not_permitted")

    def test_cancel_fences_future_and_does_not_regrant(self):
        with TemporaryDirectory() as f:
            k = Kernel(f, allow_notice=True)
            k.post(*DEMO[0])
            k.post("no", "cancel", 1, {})
            for e in DEMO[1:]:
                k.post(*e)
            k.drain()
            r = k.report()
            self.assertEqual(r["local_receipts"], [])
            self.assertEqual([v["status"] for v in r["applied"]][1:3],
                             ["cancelled", "cancelled_scope"])

    def test_late_tick_never_claims_timely_delivery(self):
        with TemporaryDirectory() as f:
            k = Kernel(f, allow_notice=True)
            k.post(*DEMO[0])
            k.post("late","tick",41,{})
            k.drain()
            self.assertEqual(k.report()["local_receipts"], [])
            self.assertEqual(k.report()["applied"][-1]["status"],"no_local_receipt")

    def test_two_concurrent_controllers_share_one_cursor(self):
        with TemporaryDirectory() as f:
            cli(f, "seed")
            args = [sys.executable, "-B", "-X", "utf8", str(CLI), "resume", "--state",f]
            processes = [subprocess.Popen(args,stdout=subprocess.PIPE,stderr=subprocess.PIPE) for _ in range(2)]
            for p in processes:
                stdout, stderr = p.communicate(timeout=30)
                self.assertEqual(p.returncode,0, (stdout,stderr))
            self.assertEqual(cli(f, "status")["local_receipts"], [{"rev":2,"at":25,"stale":False}])


if __name__ == "__main__":
    unittest.main()
