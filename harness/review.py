"""Offline acceptance run. No model client, application configuration or user DB."""
import argparse
import json
from pathlib import Path
from shutil import copyfile
import subprocess
import sys
from tempfile import TemporaryDirectory

ROOT = Path(__file__).resolve().parent


def run(cwd, *args, quiet=False):
    print(">", " ".join(args), flush=True)
    return subprocess.run(
        [sys.executable, "-B", "-X", "utf8", *args], cwd=cwd, check=True,
        stdout=subprocess.PIPE if quiet else None, encoding="utf-8", timeout=180,
    ).stdout


def same_file(temp, name):
    expected = (ROOT / "results" / name).read_text(encoding="utf-8-sig")
    actual = (temp / "results" / name).read_text(encoding="utf-8-sig")
    if expected != actual:
        raise RuntimeError(f"reproduction differs from results/{name}")
    print("OK", name, flush=True)


def reproduce(temp):
    # Start with inputs only. Neither previous predictions nor reports are copied.
    for name in ("benchmark", "results"):
        (temp / name).mkdir()
    for path in ROOT.glob("*.py"):
        if not path.name.startswith("test_"):
            copyfile(path, temp / path.name)
    for name in ("benchmark/__init__.py", "benchmark/evaluate_calendar_scheduling.py",
                 "benchmark/questions.jsonl", "results/calendar_deepseek.jsonl",
                 "results/calendar_generic.jsonl", "results/calendar_conflict.jsonl"):
        copyfile(ROOT / name, temp / name)

    # No reference file is available to either the flow replay or the probe task.
    run(temp, "agent_bench.py")
    same_file(temp, "agent_flow.csv")
    run(temp, "probe_bench.py", "--out", "results/probe_bench_summary.json",
        "--rows", "results/probe_bench_rows.jsonl", quiet=True)
    for name in ("probe_bench_summary.json", "probe_bench_rows.jsonl"):
        same_file(temp, name)
    summary = json.loads((temp / "results/probe_bench_summary.json").read_text(encoding="utf-8"))
    earliest = summary["groups"]["earliest"]
    methods = earliest["by_method"]
    print(f"最早时段子集 {earliest['n']} 题，三问内覆盖策略找到任意空档 "
          f"{methods['raw_cover']['legal_hits3']}，能证明最早 "
          f"{methods['raw_cover']['verified_hits']['3']}，按序询问能证明最早 "
          f"{methods['first']['verified_hits']['3']}。", flush=True)

    copyfile(ROOT / "benchmark/answers.jsonl", temp / "benchmark/answers.jsonl")
    run(temp, "calendar_bench.py")
    for name in ("calendar_scores.csv", "calendar_report.md"):
        same_file(temp, name)


def main():
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("--bench", action="store_true", help="also reproduce five offline result files")
    args = parser.parse_args()
    run(ROOT, "demo.py")
    run(ROOT, "demo.py", "--budget", "0")
    run(ROOT, "-m", "unittest", "-q", "test_review", "test_phase1_kernel",
        "test_handoff_staged", "test_simon_acceptance_demo",
        "test_handoff.TimerTests.test_postponement_crash_gaps_and_cross_revision_duplicate")
    if args.bench:
        with TemporaryDirectory(prefix="simon_review_") as folder:
            reproduce(Path(folder))
    print("离线核验通过。未调用模型或真实日历。")


if __name__ == "__main__":
    main()
