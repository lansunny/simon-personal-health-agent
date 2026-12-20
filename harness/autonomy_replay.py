"""Deterministic policy comparison under partial observation."""
from dataclasses import asdict
from itertools import product

from autonomy import (Case, Rule, RULES, STATES, CLOSED, PROFILES, LAST_PREP,
                      LAST_SEND, GENERIC, run, feasible)
from rolling_replay import OUT, save


def cases():
    for values in product(STATES,(0,25,40,50,55,65),(0,50,65),(5,10,20,None),PROFILES):
        yield Case(*values)


def simulate():
    rows = []
    for i,case in enumerate(cases()):
        upper = feasible(case)
        for name,rule in RULES.items():
            r = run(case,rule)
            assert not r["completed"] or upper
            assert r["message"] in ("",GENERIC) and r["blocked_attempts"]==0
            assert not r["completed"] or (case.truth=="approved" or r["signed"] is not None)
            assert r["prepared"] is None or r["purged"]<=60
            rows.append(dict(key=i, **asdict(case), method=name, possible=int(upper),
                             avoidable=int(upper and not r["completed"]), **r))
    return rows


def sweep():
    # Both independent grants, notification route available. Exclude nonresponders
    # for bound comparison. All 108 threshold pairs see the same grid.
    sample = [c for c in cases() if c.profile=="both" and c.reaction is not None]
    results = []
    for p,n in product(range(0,LAST_PREP+1,5),range(0,LAST_SEND+1,5)):
        policy = Rule(p,n)
        rows = [(c,run(c,policy)) for c in sample]
        for bound in (10,20):
            sub = [(c,r) for c,r in rows if c.reaction<=bound]
            results.append(dict(bound=bound, prepare=p, notify=n, cases=len(sub),
                feasible=sum(feasible(c) for c,r in sub),
                completed=sum(r["completed"] for c,r in sub),
                stale=sum(r["stale_notice"] for c,r in sub),
                prompts=sum(r["delivered"] is not None for c,r in sub),
                unused=sum(r["prepared_unused"] for c,r in sub),
                held=sum(r["held_minutes"] for c,r in sub)))
    for row in results:
        keys = ("stale","prompts","unused","held")
        def better(other):
            return (other["bound"]==row["bound"] and other["completed"]==row["completed"]
                    and all(other[k]<=row[k] for k in keys) and any(other[k]<row[k] for k in keys))
        row["efficient_full"] = int(row["completed"]==row["feasible"] and not any(map(better,results)))
    return results


def report(rows, curve):
    lines = ["# 实验 07 · 授权失联、可逆准备与最后提醒","",
             "每组使用相同合成轨迹。可达指即使预知响应时间也必须满足权限、时间与资源约束。"
             "漏提醒只统计需要用户明确确认却未收到提示的轨迹。失效提醒包括事项已完成、取消和被替换。"]
    for label, select in (("全部", lambda r:True),
                          ("已分别允许准备和提醒，通道可用",lambda r:r["profile"]=="both"),
                          ("仅允许独立提醒",lambda r:r["profile"]=="notice"),
                          ("提醒通路断开",lambda r:r["profile"]=="offline")):
        part=[r for r in rows if select(r)]
        ref=[r for r in part if r["method"]=="freeze"]
        lines.extend(["",f"## {label} · 每种策略 {len(ref)} 条，仍需处理 {sum(r['truth'] not in CLOSED for r in ref)} 条，可达 {sum(r['possible'] for r in ref)} 条","",
            "| 策略 | 完成 | 可达却错过 | 提示送达 | 失效提醒 | 漏提醒 | 无效准备 | 提交被拒 |",
            "|---|---:|---:|---:|---:|---:|---:|---:|"])
        for name in RULES:
            rs=[r for r in part if r["method"]==name]
            def total(k):
                return sum(r[k] for r in rs)
            stats = [total("completed"),total("avoidable"),sum(r["delivered"] is not None for r in rs),
                     total("stale_notice"),total("no_notice"),total("prepared_unused"),total("blocked_attempts")]
            lines.append("| "+name+" | "+" | ".join(map(str,stats))+" |")
    lines.extend(["","## 108 组时刻方案 · 完成全部可达事项后的非支配结果", "",
                  "仅分析两项独立许可齐全且用户会在设定上界内确认的场景。多个时刻可能在当前离散样本上等价。", "",
                  "| 响应上界 | 准备 | 提醒 | 完成 | 失效提醒 | 送达 | 无效准备 | 合计保留分钟 |",
                  "|---|---:|---:|---:|---:|---:|---:|"])
    for row in curve:
        if row["efficient_full"]:
            lines.append("| "+" | ".join(str(row[k]) for k in
                ("bound","prepare","notify","completed","stale","prompts","unused","held"))+" |")
    return "\n".join(lines)+"\n"


if __name__=="__main__":
    rows = simulate()
    curve = sweep()
    save("autonomy_runs.csv",rows)
    save("autonomy_sweep.csv",curve)
    text = report(rows,curve)
    (OUT/"autonomy_report.md").write_text(text,encoding="utf-8")
    print(text)
