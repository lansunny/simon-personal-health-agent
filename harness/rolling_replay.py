"""Deterministic dynamic monitoring benchmark. No runtime has access to the reference."""
import csv
from itertools import product
from pathlib import Path

from rolling import Episode, Fact, METHODS, reference, run

OUT = Path(__file__).resolve().parent / "results"
PATTERNS = {
    "stable": (),
    "meeting": ((10, "calendar", ((55, 115),)),),
    "cancel": ((5, "calendar", ((55, 115),)), (20, "calendar", ())),
    "far": ((5, "calendar", ((200, 260),)), (15, "device", 15)),
    "slow": ((10, "review", 20),),
    "lost": ((20, "copy", False),),
    "device": ((15, "device", 75),),
    "sudden": ((35, "calendar", ((55, 115),)),),
    "compound": ((5, "calendar", ((55, 115),)), (10, "review", 5), (15, "copy", False)),
}
OUTAGES = ((0, 0), (15, 30), (35, 55))


def episode(pattern, slack, delay, outage):
    facts, rev = [], {}
    for at, key, value in PATTERNS[pattern]:
        rev[key] = rev.get(key, 0) + 1
        facts.append(Fact(at, at+delay, key, rev[key], value))
    # A feed unrelated to any of the three requirements.
    facts.extend(Fact(t, t, "news", t//5, t) for t in range(5, 81, 5))
    return Episode(f"{pattern}_{slack}_{delay}_{outage[0]}", slack, tuple(facts), outage)


def benchmark(extra=False):
    rows = []
    for pattern, slack, delay, outage in product(PATTERNS, (50, 65, 80), (0, 10, 25), OUTAGES):
        ep = episode(pattern, slack, delay, outage)
        due, possible = reference(ep)
        arrived, _ = reference(ep, observed=True)
        available, _ = reference(ep, observed=True, downtime=True)
        variants = (product(("witness", "margin10"), (0, 5, 10, 25)) if extra
                    else ((m, None) for m in METHODS))
        for method, age in variants:
            row = run(ep, method, snapshot_age=age)
            sent = row["sent"]
            rows.append(dict(key=ep.key, pattern=pattern, slack=slack, delay=delay, down=outage[0],
                             method=method, age=age, due=due, possible=int(possible), arrived=arrived, available=available,
                             late=max(0, sent-due), early=max(0, due-sent), policy_late=max(0, sent-available),
                             lost_window=int(possible and sent > due and not row["feasible"]), **row))
    return rows


def save(name, rows):
    OUT.mkdir(exist_ok=True)
    with (OUT / name).open('w', encoding='utf-8-sig', newline='') as f:
        w = csv.DictWriter(f, fieldnames=list(rows[0]))
        w.writeheader()
        w.writerows(rows)


def report(rows):
    text = ["# 实验 04 · 动态提醒回放", "",
            "每行比较同一批轨迹。晚、早均按首次提醒与真实变化下的参考线比较。失窗仅计参考时仍可全保、晚报且发送时已不能全保的情况。"
            "错证指发出时附带的排程在真实状态下已无法支撑其宣称的等待上限。", ""]
    for name, predicate in (("全部", lambda r: True),
                            ("无消息延迟、无停机", lambda r: not r["delay"] and not r["down"]),
                            ("仅消息延迟", lambda r: r["delay"] and not r["down"]),
                            ("仅停机", lambda r: r["down"] and not r["delay"]),
                            ("延迟叠加停机", lambda r: r["down"] and r["delay"])):
        group = [r for r in rows if predicate(r)]
        text.extend([f"## {name} · 每种策略 {len(group)//len(METHODS)} 条", "",
                     "| 策略 | 晚 | 最晚分钟 | 早 | 提前总分钟 | 失窗 | 错证 | 晚于可观测参考线 | 重算 | 扩展 | 复验 | 复用 |",
                     "|---|---:|---:|---:|---:|---:|---:|---:|---:|---:|---:|---:|"])
        for m in METHODS:
            rs = [r for r in group if r['method']==m]
            def total(key):
                return sum(r[key] for r in rs)
            def count(key):
                return sum(r[key] > 0 for r in rs)
            nums = (count("late"), max(r["late"] for r in rs), count("early"), total("early"),
                    total("lost_window"), total("bad_witness"), count("policy_late"),
                    total("solves"), total("expanded"), total("checks"), total("reused"))
            text.append("| "+m+" | "+" | ".join(map(str, nums))+" |")
        text.append("")
    text.append("可观测参考线使用已到达消息和同一停机区间。晚于该线表示相同信息和在线约束下仍有可避免的等待。"
                "全部数字均为合成场景计数，不能解释为真实概率。")
    return "\n".join(text)+"\n"


def read_report(rows, extra):
    text = ["", "## 探索性对照 · 首次准备发出时增加一次读取", "",
            "每组 243 条。假设独立快照立即返回，内容截至当前时间减去数据年龄。0 分钟是理想端点。"
            "若读取改变了提醒时间，下一次不再读取。该组增加了信息来源，单独比较。", "",
            "| 策略 | 快照年龄（分钟） | 晚 | 早 | 失窗 | 错证 | 读取后改期 |",
            "|---|---:|---:|---:|---:|---:|---:|"]
    for m, age in product(("witness", "margin10"), (None, 0, 5, 10, 25)):
        rs = [r for r in (rows if age is None else extra) if r["method"]==m and r["age"]==age]
        counts = [sum(r[key]>0 for r in rs) for key in ("late","early","lost_window","bad_witness")]
        moved = sum(r["pulled"] is not None and r["sent"]!=r["pulled"] for r in rs)
        text.append(f"| {m} | {age if age is not None else '不读取'} | " +
                    " | ".join(map(str, counts)) + f" | {moved} |")
    return "\n".join(text)+"\n"


if __name__ == "__main__":
    rows = benchmark()
    save("rolling_runs.csv", rows)
    extra = benchmark(extra=True)
    save("rolling_reads.csv", extra)
    md = report(rows) + read_report(rows, extra)
    (OUT / "rolling_report.md").write_text(md, encoding="utf-8")
    print(md)
