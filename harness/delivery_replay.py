"""Repeat crash boundaries using real subprocesses and an entirely local receiver."""
from itertools import product
from pathlib import Path
import subprocess
import sys
from tempfile import TemporaryDirectory

from delivery import EXIT, Lab
from rolling import Monitor, Snapshot
from rolling_replay import OUT, episode, save

STAGES = ("uncommitted", "queued", "accepted", "recorded")


def operation(kind):
    return {"ask": ("timer", 20, "tick", 1),
            "draft": ("approval", 25, "approve", 1),
            "final": ("check", 30, "tick", 1)}[kind]


def child(root, dedup, args, stage):
    # Run the same worker in a new process with a hard stop, no commit in finally.
    import json
    result = subprocess.run([sys.executable, "-B", "-X", "utf8", str(Path(__file__).resolve()),
                             "child", str(root), str(int(dedup)), json.dumps(args), stage],
                            capture_output=True, timeout=15)
    if result.returncode != EXIT:
        raise RuntimeError((result.returncode, result.stderr.decode(errors="replace")))


def recover(root, dedup, args, stage):
    child(root, dedup, args, stage)
    lab = Lab(root, dedup)
    lab.apply(*args)  # at-least-once replay of the original input
    lab.flush(args[1]+5)
    return lab


def challenge(kind, stage, dedup):
    with TemporaryDirectory(prefix="simon04_") as root:
        lab = Lab(root, dedup)
        lab.apply("initial", 0, "plan", 1, 20, 45)
        if kind != "ask":
            lab.apply(*operation("ask"))
            lab.flush(20)
        args = operation(kind)
        lab = recover(root, dedup, args, stage)
        lab.apply(*args)
        lab.flush(args[1]+5)
        effects = lab.effects()
        count = sum(k == "1/"+kind for k, _ in effects)
        assert count == 1 + int(not dedup and stage == "accepted")
        assert not lab.state()["verified"]
        if kind == "draft":
            lab.apply("validated", 35, "verify", 1)
            assert lab.state()["verified"]
        else:
            assert not any(k.endswith("/draft") for k, _ in effects)
        return dict(kind=kind, crash=stage, idempotent=int(dedup), accepted=count,
                    duplicates=max(0, count-1), missing=int(count == 0), effects=str(effects))


def combined(slack):
    """Calendar -> slower confirmations -> damaged copy -> crash -> stale approval."""
    ep = episode("compound", slack, 0, (0, 0))
    state, monitor = Snapshot(ep.slack), Monitor("witness")
    trace = []
    with TemporaryDirectory(prefix="simon04_flow_") as root:
        lab = Lab(root)
        for t, change in [(0, "初始排程"), (5, "新增会议"), (10, "确认耗时上调"), (15, "离线副本失效")]:
            for fact in ep.facts:
                if fact.arrival == t:
                    state.accept(fact)
            monitor.tick(t, state, True)
            a = monitor.current.advice
            rev = t//5+1
            if a.status == "protected":
                lab.apply("plan"+str(rev), t, "plan", rev, a.alert_at, a.alert_at+20)
                lab.flush(t)
            elif t < 15:
                lab.apply("risk"+str(rev), t, "risk", rev)
                lab.flush(t)
            else:
                assert a.status == "conflict_proved"
                args = ("copy", 15, "risk", 4)
                child(root, True, args, "accepted")
            trace.append((t, change, rev, a.alert_at, str(lab.effects())))
        lab = Lab(root)
        lab.apply("copy", 15, "risk", 4)
        lab.flush(20)
        trace.append((20, "恢复后重放未确认的提醒", 4, 15, str(lab.effects())))
        for t, op, rev, label in [(25, "approve", 3, "过期版本确认到达，保持风险升级"),
                                   (30, "approve", 4, "风险告知不授予执行权"),
                                   (35, "tick", 4, "仍无可验证结果")]:
            lab.apply(str(t), t, op, rev)
            lab.flush(t)
            trace.append((t, label, 4, 15, str(lab.effects())))
        prior = [("3/ask", 10)] if slack == 50 else []
        assert lab.effects() == prior + [("4/ask", 15), ("4/final", 25)]
        assert not lab.state()["approved"] and not lab.state()["verified"]
    return [dict(slack=slack, minute=t, event=e, version=v, boundary=b, effects=s) for t,e,v,b,s in trace]


if __name__ == "__main__":
    if len(sys.argv) > 1:
        import json
        _, mode, path, d, payload, stage = sys.argv
        if mode != "child" or stage not in STAGES:
            raise ValueError("invalid worker mode")
        args = json.loads(payload)
        lab = Lab(path, bool(int(d)))
        lab.apply(*args, fail=stage)
        lab.flush(args[1], fail=stage)
        raise RuntimeError("fault not reached")
    rows = [challenge(k, s, d) for k, s, d in product(("ask", "final", "draft"), STAGES, (False, True))]
    save("delivery_runs.csv", rows)
    for d in (0, 1):
        part = [r for r in rows if r["idempotent"] == d]
        print("receiver idempotent", d, "cases", len(part), "duplicates",
              sum(r["duplicates"] for r in part), "missing", sum(r["missing"] for r in part))
    trace = combined(50) + combined(65)
    save("delivery_trace.csv", trace)
    for row in trace:
        print(row)
