"""Offline matched replays. No events, model calls, or notifications leave this process."""
import csv
from dataclasses import dataclass, replace
from itertools import product
from pathlib import Path
from statistics import mean

from model import (Case, Guard, SCENARIOS, NEVER, QUERY, POLL_COST,
                   DELAY_COST, FALSE_ALARM_COST, STEP, checks, cutoff, latest,
                   select_backup, finish)

CASES = (
    Case(),
    Case("论文实验汇报", 240, ((100, 150),), 90),
    Case("出行材料准备", 240, ((70, 100), (170, 190)), 105),
)


@dataclass(frozen=True)
class World:
    kind: str
    ready: int     # first time a conclusive receipt can be read
    slow: bool     # delays at upper bounds
    reachable: bool = True
    extra_delay: int = 0
    reply_delay: int = QUERY
    ack: bool = True


def evaluate(case, world, backup="local", guard_policy="robust", query_policy="dp",
             budget=3, trace=None):
    # The policy sees only observations. The scorer sees world truth after the episode.
    bound = case.bound(backup)
    limit = cutoff(case, backup, guard_policy)
    safe = latest(case, bound)
    if query_policy == "matched":
        # Frozen queries isolate the guard independently of the scheduling method.
        polls = (10, 30, 35)
    else:
        polls = checks(query_policy, limit or 0, budget)
    guard = Guard()
    calls, inbox = 0, {}
    success = world.kind == "nominal"
    for t in range(0, case.deadline + 1, STEP):
        evidence = inbox.get(t, "unknown")
        if trace is not None and t in inbox:
            trace.append((t, "receipt: " + evidence))
        # A late read must never block the independent final timer.
        guard.tick(t, limit, evidence)
        if guard.sent is not None or guard.verified:
            if trace is not None:
                trace.append((t, guard.reason or "verified; stop"))
            break
        if t in polls:
            calls += 1
            answer = "unknown" if t < world.ready else "verified" if success else "failed"
            inbox[t + world.reply_delay] = answer
            if trace is not None:
                trace.append((t, "read snapshot"))
    alert = guard.sent is not None
    actual = bound if world.slow else bound.typical()
    actual = replace(actual, delivery=actual.delivery + world.extra_delay)
    delivered = alert and world.reachable
    approved = delivered and world.ack
    if alert and not approved and limit is not None:
        guard.tick(limit, limit)
    end = finish(guard.sent, actual, case) if approved else None
    usable = not ((backup == "fast" and world.kind == "shared_outage")
                  or (backup == "local" and world.kind == "local_corrupt"))
    recovered = not success and usable and end is not None and end <= case.deadline
    late = not success and (safe is None or not alert or guard.sent > safe)
    false_alarm = alert and success  # hindsight only: unknown was not a failure observation
    wait = (max(0, guard.sent - world.ready) if alert and not success else 0)
    cost = calls * POLL_COST + FALSE_ALARM_COST * false_alarm + DELAY_COST * wait
    if trace is not None:
        if delivered:
            trace.append((guard.sent + actual.delivery, "delivered (simulated)"))
        if approved:
            trace.append((end, "backup verified" if usable else "backup failed"))
    return dict(case=case.title, fault=world.kind, receipt=world.ready,
                upper=int(world.slow), backup=backup, limit=limit, safe=safe,
                sent=guard.sent, final=guard.final_sent, reason=guard.reason, delivered=int(delivered),
                approved=int(approved), backup_end=end, calls=calls,
                unnecessary=int(false_alarm), reaction=wait, cost=round(cost, 5),
                after_safe=int(late), failed=int(not (success or recovered)))


def grid():
    # Stress grid, not sampled from the design prior. Never = no observable receipt.
    return product(CASES, [World(kind, ready, upper)
                           for kind, ready, upper in product(
                               SCENARIOS, (10, 35, 60, 75, 100, 135, NEVER), (False, True))])


VARIANTS = {
    "H1 Top-K": ("fast", "robust", "dp"),
    "H2 等间隔": ("local", "robust", "periodic"),
    "H2 只查一次": ("local", "robust", "last"),
    "H2 不查": ("local", "robust", "none"),
    "H3 截止前30分": ("local", "fixed30", "dp"),
    "H3 均值时延": ("local", "average", "dp"),
    "联合策略": ("local", "robust", "dp"),
    "对照 · 同查询 Top-K": ("fast", "robust", "matched"),
    "对照 · 同查询 固定30分": ("local", "fixed30", "matched"),
    "对照 · 同查询 均值时延": ("local", "average", "matched"),
    "对照 · 同查询 最坏时延": ("local", "robust", "matched"),
}


def clock(t):
    return "—" if t is None else f"{14 + t // 60:02}:{t % 60:02}"


def summary(name, rows):
    failed_main = [r for r in rows if r["fault"] != "nominal"]
    total = lambda key: sum(r[key] for r in rows)
    return (f"| {name} | {total('failed')}/{len(failed_main)} | "
            f"{total('after_safe')} | {total('unnecessary')} | "
            f"{total('calls')} | {mean(r['reaction'] for r in failed_main):.1f} | "
            f"{mean(r['cost'] for r in rows):.2f} |")


def main():
    assert select_backup("topk") == "fast" and select_backup("robust") == "local"
    report = ["# Phase 0 离线回放", "",
              "每组 126 条合成轨迹，含 84 条主任务失败和 42 条主任务成功。"
              "时间从 14:00 开始，截止 18:00。各组使用相同场景，不代表现实发生概率。", "",
              "| 变化项 | 未救回 / 主任务失败 | 错过稳健提醒点 | 事后多余提醒 | 查询总数 | 失败凭据可读后等待均值（分钟） | 平均查询、打扰与延迟代价 |",
              "|---|---:|---:|---:|---:|---:|---:|"]
    all_rows = []
    for name, (backup, policy, query) in VARIANTS.items():
        if name == "H1 Top-K":
            backup = select_backup("topk")
        if name == "联合策略":
            backup = select_backup("robust")
        rows = [evaluate(c, w, backup, policy, query) for c, w in grid()]
        report.append(summary(name, rows))
        all_rows.extend(dict(variant=name, **r) for r in rows)
    report.extend(["", "前七行允许查询时刻随提醒点调整。最后四行固定在 14:10、14:30、14:35 发起查询，取得确证即停。"
                   "后三行仅改变提醒边界。错过稳健提醒点只统计主任务失败时的晚提醒，时间晚于稳健线仍可能碰巧完成。"
                   "等待从可读失败凭据出现起算，提前提醒或无凭据记 0。代价不含任务损失，不能单独用它评判安全性。",
                   "", "## 各场景时刻", "",
                   "| 模拟案例 | 忙碌时段 | 最迟提醒 | 最迟发起查询 | DP 预排查询（已解决即停） |",
                   "|---|---|---|---|---|"])
    for case in CASES:
        t = latest(case, case.bound("local"))
        busy = "、".join(clock(a) + "–" + clock(b) for a, b in case.busy) or "无"
        slots = "、".join(map(clock, checks("dp", t)))
        report.append(f"| {case.title} | {busy} | {clock(t)} | {clock(t-QUERY)} | {slots} |")
    report.extend(["", "## 代价敏感性", "",
                   "固定已生成的查询策略和轨迹，仅改变对失败等待一分钟的估值。没有重新调整策略。",
                   "", "| 每分钟代价 | 不查 | 只查一次 | 等间隔 | 动态规划 |", "|---|---:|---:|---:|---:|"])
    for weight in (0, 0.04, 0.08, 0.15, 0.30):
        values = []
        for key in ("H2 不查", "H2 只查一次", "H2 等间隔", "联合策略"):
            v = mean(r["calls"] * POLL_COST + r["unnecessary"] * FALSE_ALARM_COST
                     + weight * r["reaction"] for r in all_rows if r["variant"] == key)
            values.append(f"{v:.2f}")
        report.append("| " + " | ".join([str(weight), *values]) + " |")
    report.extend(["", "## 超出设计边界时会怎样", "",
                   "固定主任务失败且无回执，使用第一个案例和最坏时延。以下逐条破坏一个前提，不能并入上面的有界结果。", "",
                   "| 情况 | 发出 | 送达 | 同意 | 备用流程结束 | 是否按时救回 |",
                   "|---|---|---|---|---|---|"])
    failure = World("slow", NEVER, True)
    for title, changes in [
        ("边界内", {}), ("送达多耗 15 分钟", dict(extra_delay=15)),
        ("渠道断开", dict(reachable=False)), ("用户未确认", dict(ack=False)),
        ("离线材料损坏", dict(kind="local_corrupt")),
        ("查询延迟到 180 分钟", dict(reply_delay=180))]:
        r = evaluate(CASES[0], replace(failure, **changes))
        yes = lambda v: "是" if v else "否"
        report.append(f"| {title} | {clock(r['sent'])} | {yes(r['delivered'])} | "
                      f"{yes(r['approved'])} | {clock(r['backup_end'])} | {yes(not r['failed'])} |")
    report.extend(["", "## 事件改变时的提醒", "",
                   "独立边界检查，非主表统计。原本 15:40 最后提醒，加入 15:40–16:30 的会议后提前到 15:10。"
                   "这里只模拟提醒决定，不模拟第二次投递成功。", "",
                   "| 事件 | 首次发出 | 最后提醒 | 状态 |", "|---|---|---|---|"])
    for title, meeting, fail_at, ack_at, done_at in (
        ("15:00 收到会议", 60, NEVER, NEVER, NEVER),
        ("15:25 才收到会议", 85, NEVER, NEVER, NEVER),
        ("14:30 已知失败，未应答", 60, 30, NEVER, NEVER),
        ("14:30 已知失败，14:55 已接手", 60, 30, 55, NEVER),
        ("15:10 同刻成功确证", 60, NEVER, NEVER, 70),
    ):
        g = Guard()
        for now in range(0, 241, STEP):
            c = CASES[0] if now < meeting else replace(CASES[0], busy=CASES[1].busy)
            evidence = "verified" if now == done_at else "failed" if now == fail_at else "unknown"
            g.tick(now, latest(c, c.bound("local")), evidence, now == ack_at)
        state = ("已验证" if g.verified else "已接手，待验证" if g.acknowledged else
                 "已错过稳健窗口，立即告知" if g.reason == "bounded_recovery_already_lost"
                 else "等待接手")
        report.append(f"| {title} | {clock(g.sent)} | {clock(g.final_sent)} | {state} |")
    report.extend(["", "## 样例回放", ""])
    for title, world in [("未取得回执", failure), ("提前取得成功证据", World("nominal", 10, True)),
                         ("提前发现失败", World("slow", 10, True))]:
        trace = []
        case = CASES[1] if world.ready == NEVER else CASES[0]
        evaluate(case, world, trace=trace)
        labels = {"read snapshot": "发起只读查询", "receipt: unknown": "仍没有确证",
                  "receipt: verified": "取得成功凭据", "receipt: failed": "取得失败凭据",
                  "unresolved_at_cutoff": "到最后提醒点仍未确认，发出模拟提醒",
                  "confirmed_failure": "已知失败，立即发出模拟提醒", "verified; stop": "已验证，取消提醒",
                  "delivered (simulated)": "模拟送达", "backup verified": "备用流程通过验证"}
        report.extend([f"### {case.title} · {title}", "", *[f"- {clock(t)} {labels.get(msg,msg)}" for t, msg in trace], ""])
    out = Path(__file__).resolve().parent / "results"
    out.mkdir(exist_ok=True)
    with (out / "episodes.csv").open("w", newline="", encoding="utf-8-sig") as f:
        writer = csv.DictWriter(f, fieldnames=list(all_rows[0]))
        writer.writeheader()
        writer.writerows(all_rows)
    (out / "report.md").write_text("\n".join(report), encoding="utf-8")
    print("\n".join(report))


if __name__ == "__main__":
    main()
