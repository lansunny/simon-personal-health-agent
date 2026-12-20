"""Run experiment 03. Only the independent MILP reference requires SciPy."""
import csv
import json
from collections import Counter
from dataclasses import asdict
from itertools import product
from math import comb, factorial
from pathlib import Path
from random import Random
from statistics import mean

from portfolio import Case, Goal, CORNER, describe, window
from portfolio_replay import BUSY, case_at
from search import Config, Engine, replay
from search_oracle import exhaustive, hard_milp

OUT = Path(__file__).resolve().parent / "results"
METHODS = {
    "截止优先": None,
    "Beam-1": Config(width=1),
    "Beam-4": Config(width=4),
    "Beam-12": Config(width=12),
    "分支定界": Config(dp=False, memo="none"),
    "+容量DP": Config(memo="none"),
    "+状态合并": Config(memo="exact"),
    "+支配剪枝": Config(),
    "先深入再定界": Config(dive=True),
    "束宽4保留分支": Config(width=4, defer=True),
}
BUDGETS = (0, 16, 64, 256)


def generated(n, seed):
    rng = Random(n*1000 + seed)
    goals = tuple(Goal(f"T{i+1}", rng.randrange(20, 20+13*n)*5,
                       rng.randrange(1, 6)*5, rng.randrange(2, 6)*5,
                       rng.randrange(3, 11)*5, rng.randrange(2, 11)*10,
                       rng.randrange(1, 16)) for i in range(n))
    return Case(goals, BUSY[seed % 4], (0, 20, 40)[seed % 3])


def instances():
    # Fixed alert instant inherited from experiment 02. No target plan passed to search.
    for slack, busy, device, gap, discount in product(
            (-25, 0, 20, 50, 80), range(4), (0, 55), (0, 80), (1, 2)):
        case = case_at(slack, BUSY[busy], device, discount, gap)
        sent = window(case, worlds=(CORNER,)).alert_at
        yield f"S{slack}_B{busy}_D{device}_G{gap}_Q{discount}", case, sent
    for n in (4, 6, 8):
        for seed in range(100, 112):
            yield f"N{n}_{seed}", generated(n, seed), 0
    # Frozen follow-up on new seeds after seeing 100..111. Same generator.
    for n in (6, 8):
        for seed in range(200, 212):
            yield f"H{n}_{seed}", generated(n, seed), 0


def space(n):
    return sum(comb(n, k) * factorial(k)**2 * 2**k for k in range(1, n+1))


def run():
    records, manifest = [], []
    for key, case, sent in instances():
        n = len(case.goals)
        exact = exhaustive(case, sent) if n <= 4 else None
        optimum = hard_milp(case, sent)
        assert exact is None or optimum == exact[0], key
        manifest.append(dict(key=key, case=asdict(case), sent=sent, exact=exact,
                             optimal_hard=optimum, plan_count=space(n)))
        for method, cfg in METHODS.items():
            engine = Engine(case, sent, cfg or Config())
            previous = None
            for b in BUDGETS:
                r = engine.advance(b if cfg else 0)
                assert replay(case, sent, r.plan) == r.upper
                assert r.lower[0] <= optimum <= r.upper[0], (key, method, r, optimum)
                assert exact is None or r.lower <= exact <= r.upper, (key, method, r, exact)
                assert previous is None or r.upper <= previous
                previous = r.upper
                records.append(dict(
                    key=key, split="holdout" if key.startswith("H") else "dev",
                    n=n, method=method, budget=b, sent=sent,
                    expanded=r.expanded, generated=r.generated, cut=r.cut, merged=r.repeated,
                    dominated=r.dominated, discarded=r.discarded, replays=r.completions,
                    optimal_hard=optimum, lower_hard=r.lower[0], hard=r.upper[0],
                    extra=r.upper[0]-optimum, dro=r.upper[1]/100, expected=r.upper[2]/100,
                    hard_proved=int(r.lower[0] == r.upper[0]), status=r.status,
                    full_proved=int(r.proven), full_hit=int(r.upper == exact) if exact else "",
                    optimal_dro=exact[1]/100 if exact else "", optimal_expected=exact[2]/100 if exact else "",
                    approvals=" ".join(map(str, r.plan.approvals)),
                    executions=" ".join(map(str, r.plan.executions)),
                    local=" ".join(map(str, sorted(r.plan.local))),
                    plan=describe(case, r.plan)))
    OUT.mkdir(exist_ok=True)
    with (OUT / "search_runs.csv").open("w", newline="", encoding="utf-8-sig") as f:
        writer = csv.DictWriter(f, fieldnames=list(records[0]))
        writer.writeheader()
        writer.writerows(records)
    (OUT / "search_instances.json").write_text(
        json.dumps(manifest, ensure_ascii=False, indent=2) + "\n", encoding="utf-8")
    return records


def report(records):
    holdout = [r for r in records if r["split"] == "holdout"]
    records = [r for r in records if r["split"] == "dev"]
    def subset(method, budget, sizes):
        return [r for r in records if r["method"] == method and
                r["budget"] == budget and r["n"] in sizes]

    def count(rs, field, val=1):
        return sum(r[field] == val for r in rs)

    def avg(rs, field):
        return mean(r[field] for r in rs)

    sizes = Counter(x["n"] for x in subset("截止优先", 0, (3, 4, 6, 8)))
    out = ["# Phase 0 实验 03 · 有限预算内的排程搜索", "",
           "每个实例先固定提醒时刻，再比较十种策略。每个预算档记录同一轮搜索的累计进度。下表是开发集，另有 24 个留出实例。",
           "", "| 同时在办的目标 | 决策实例 | 原方案空间 | 参照解 |",
           "|---:|---:|---:|---|"]
    for n, k in sorted(sizes.items()):
        ref = "全枚举 + 独立 MILP" if n <= 4 else "独立 MILP，仅硬损失"
        out.append(f"| {n} | {k} | {space(n):,} | {ref} |")

    for ns in ((3,), (4,), (6, 8)):
        title = "、".join(map(str, ns))
        total = sum(sizes[n] for n in ns)
        out.extend(["", f"## {title} 个目标 · 最多扩展 256 个节点，分母 {total}", "",
                    "| 策略 | 硬损失最优 | 自证硬损失最优 | 完整目标最优 | 自证完整最优 | 平均额外硬损失 | 平均扩展 | 平均生成 |",
                    "|---|---:|---:|---:|---:|---:|---:|---:|"])
        for method in METHODS:
            rs = subset(method, 256, ns)
            full = count(rs, "full_hit") if ns[0] <= 4 else "未核对"
            out.append(f"| {method} | {count(rs,'extra',0)} | {count(rs,'hard_proved')} | {full} | "
                       f"{count(rs,'full_proved')} | {avg(rs,'extra'):.2f} | {avg(rs,'expanded'):.1f} | "
                       f"{avg(rs,'generated'):.1f} |")
    large = (6, 8)
    out.extend(["", "## 可中断搜索 · 6 与 8 个目标合计 24 例", "",
                "最优命中由独立求解器核对。自证只能用当前搜索上下界。未决表示还无法判明是否能全部保住。",
                "", "| 策略 | 扩展上限 | 硬损失最优 | 平均额外硬损失 | 最大额外硬损失 | 保住全部 | 确有冲突 | 未决 |",
                "|---|---:|---:|---:|---:|---:|---:|---:|"])
    for m in ("Beam-4", "+支配剪枝", "先深入再定界", "束宽4保留分支"):
        for b in BUDGETS:
            rs = subset(m, b, large)
            out.append(f"| {m} | {b} | {count(rs,'extra',0)} | {avg(rs,'extra'):.2f} | "
                       f"{max(r['extra'] for r in rs)} | {count(rs,'status','protected')} | "
                       f"{count(rs,'status','conflict_proved')} | {count(rs,'status','unresolved')} |")

    out.extend(["", "## 留出集 · 24 个新实例", "",
                "先观察开发集，再加入保留分支的策略。留出集更换随机种子，使用同一生成器，只核对硬损失最优值。"
                "列中的最优命中包括找到了最优值但没有证明的情形。",
                "", "| 策略 | 16 步命中 | 64 步命中 | 256 步命中 | 256 步自证硬损失最优 | 256 步平均额外硬损失 | 256 步平均扩展 |",
                "|---|---:|---:|---:|---:|---:|---:|"])
    for m in METHODS:
        by_cap = [[r for r in holdout if r["method"] == m and r["budget"] == cap]
                  for cap in BUDGETS[1:]]
        rs = by_cap[-1]
        hits = ' | '.join(str(count(part, 'extra', 0)) for part in by_cap)
        out.append(f"| {m} | {hits} | {count(rs,'hard_proved')} | {avg(rs,'extra'):.2f} | {avg(rs,'expanded'):.1f} |")
    out.extend(["", "## 反例与未解实例", "",
                "以下列出先深入再定界（开发集）与束宽 4 保留分支（留出集）在 256 个节点后仍有额外硬损失的实例。N 开头为开发集，H 开头为留出集。",
                "", "| 实例 | 搜索下界 | MILP 最优 | 当前可行上界 | 保留方案 |", "|---|---:|---:|---:|---|"])
    misses = [r for r in subset("先深入再定界", 256, large) if r["extra"]]
    misses += [r for r in holdout if r["budget"] == 256 and r["method"] == "束宽4保留分支" and r["extra"]]
    for r in misses:
        out.append(f"| {r['key']} | {r['lower_hard']} | {r['optimal_hard']} | {r['hard']} | {r['plan']} |")
    if not misses:
        out.append("| 本批无额外硬损失 | — | — | — | — |")
    out.extend(["", "## 剪枝核账 · 6 与 8 个目标，256 节点档合计", "",
                "| 策略 | 扩展 | 生成 | 定界剪枝 | 等价合并 | 支配剪枝 | 束宽舍弃 | 完整方案回放 |",
                "|---|---:|---:|---:|---:|---:|---:|---:|"])
    for m in METHODS:
        rs = subset(m, 256, large)
        vals = [sum(r[k] for r in rs) for k in
                ("expanded", "generated", "cut", "merged", "dominated", "discarded", "replays")]
        out.append(f"| {m} | " + " | ".join(map(str, vals)) + " |")
    out.extend(["", "扩展数不等于模型调用数或实际耗时。生成数包含根节点，完整回放数只含初始方案与确实改善上界的排程。"
                "截止优先仅用种子，不继续搜索。即使没有扩展节点，根节点的下界也可能已经提供证明。"
                "完成核对不意味着缓冲之外的风险、授权问题或真实用户效果已经解决。"])
    return "\n".join(out) + "\n"


if __name__ == "__main__":
    text = report(run())
    (OUT / "search_report.md").write_text(text, encoding="utf-8")
    print(text)
