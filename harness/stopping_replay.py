"""Phase 0.5. Paired synthetic experiments, no clock or live notifications."""
from dataclasses import replace, asdict
from itertools import product
from math import prod, fsum
from random import Random

from rolling import Monitor, Snapshot, run, reference
from rolling_replay import episode, OUT, save, OUTAGES
from stopping import (BASE, ZERO, BOTH, Path, METHODS, MISS, learn, solve, replay,
                      receipt, draw, alert_cost)

PROFILES = ("isolated", "shared", "unknown", "short", "refused", "stale")
GATES = ("content", "primary", "early10", "early10_armed", "receipt", "separated")
REGIMES = ("shared", "isolated", "drift", "hidden")
DUE = (3, 6, 9)
N = 3000


def changes():
    # Reconstruct the live decision at the moment of the first alert from exp. 04.
    # Only the cancellation templates have favorable updates. No changes follow
    # cancellation, so the refreshed boundary stays valid in the original replay.
    for slack, delay, outage in product((50,65,80), (0,10,25), OUTAGES):
        ep = episode("cancel", slack, delay, outage)
        original = run(ep, "witness", snapshot_age=0)
        now = original["pulled"]
        state = Snapshot(slack)
        for f in ep.facts:
            if f.at <= now:
                state.accept(f)
        monitor = Monitor("witness")
        monitor.tick(now, state, True)
        advice = monitor.current.advice
        if advice.alert_at <= now:
            continue
        assert advice.exact and advice.alert_at == reference(ep)[0]
        yield ep, now, advice.alert_at, original["sent"]


def wake(gate, ticket, now, due, profile, outage, fault):
    # Actions see only the receipt and refreshed boundary. No future outage input.
    active, separate = ticket.active(1, due), ticket.separated(1, due)
    target = {"content":now, "primary":due, "early10":max(now,due-10),
              "early10_armed":max(now,due-10),
              "receipt":due if active else now, "separated":due if separate else now}[gate]
    armed = gate in ("early10_armed", "receipt", "separated") and active and target > now
    # Ground truth for unknown is shared. A non-recorded fault replaces the outage.
    common = profile in ("shared", "unknown")
    main, spare = True, True
    if target > now:
        if fault == "recorded":
            main = not outage[0] <= target < outage[1]
            spare = main or not common
        elif fault == "main":
            main = False
        elif fault == "spare":
            spare = False
        elif fault == "powerA":
            main, spare = False, not common
        elif fault == "hidden":
            main = spare = False
        else:
            raise ValueError(fault)
    backup = armed and not main and spare
    missed = not (main or backup)
    # Independent sensitivity: a persistent timer is retried every tick until due.
    # Only the recorded outage can end before due. Injected failures last through due.
    retry_at = target
    if missed:
        retry_at = outage[1] if fault=="recorded" and outage[1] <= due else None
    return dict(target=target, armed=int(armed), backup=int(backup), missed=int(missed),
                early=0 if missed else due-target, retry_at=retry_at,
                missed_with_retry=int(retry_at is None))


def gate_audit():
    rows = []
    for ep, now, due, original in changes():
        for profile, fault, gate in product(PROFILES, ("recorded","main","spare","powerA","hidden"), GATES):
            data = wake(gate, receipt(profile,due), now, due, profile, ep.outage, fault)
            if gate=="primary" and fault=="recorded":
                assert data["missed"] == int(original>due)
            rows.append(dict(key=ep.key, now=now, due=due, old_sent=original,
                             profile=profile, fault=fault, gate=gate, **data))
    return rows


def scale(seq, factor):
    return tuple(min(1., x*factor) for x in seq)


def setup(regime, fit):
    if regime=="shared":
        return "shared", fit, BASE
    if regime=="drift":
        return "shared", fit, replace(BASE, verified=scale(BASE.verified,.5),
                                      common=scale(BASE.common,3))
    if regime=="isolated":
        return "isolated", replace(fit, common=ZERO), replace(BASE, common=ZERO)
    if regime=="hidden":
        return "isolated", replace(fit, common=ZERO), BASE
    raise ValueError(regime)


def fixed_cost(rates, due, tick, miss=MISS):
    # A fixed stopping time regardless of how many routes remain; at least one
    # channel must survive until that tick. Unresolved work at due incurs loss.
    def survival(seq, t):
        return prod(1-p for p in seq[:t])
    reachable = survival(rates.common,tick) * (1-(1-survival(rates.main,tick)) *
                                              (1-survival(rates.spare,tick)))
    return (survival(rates.verified,tick)*reachable*alert_cost(due-tick) +
            miss*survival(rates.verified,due)*(1-reachable))


def mass(seq, due):
    survival = 1.
    for i, p in enumerate(seq[:due],1):
        if survival*p:
            yield i, survival*p
        survival *= 1-p
    if survival:
        yield due+1, survival


def enumerate_paths(rates, due):
    # Audit only. This independent forward calculation never selects a policy.
    components = (rates.verified, rates.main, rates.spare, rates.common)
    for record in product(*(mass(seq,due) for seq in components)):
        times, weights = zip(*record)
        yield Path(*times), prod(weights)


def simulate(fit):
    rows, paths, prices = [], [], []
    for regime, due in product(REGIMES, DUE):
        profile, model, truth = setup(regime, fit)
        ticket = receipt(profile,due)
        # Shared and hidden use exactly the same paths but different knowledge.
        seed = 5700 + 100*REGIMES.index("shared" if regime=="hidden" else regime) + due
        rng = Random(seed)
        cases = [draw(truth, rng) for _ in range(N)]
        weighted = list(enumerate_paths(truth, due))
        assert abs(fsum(w for _,w in weighted)-1) < 1e-10
        paths.extend(dict(regime=regime, due=due, sample=i, **asdict(p)) for i,p in enumerate(cases))
        for miss in (10., MISS, 200.):
            table, v = solve(model, due, miss=miss)
            fixed, t = min((fixed_cost(model,due,i,miss),i) for i in range(due+1))
            assert v[0,BOTH] <= fixed+1e-10
            prices.append(dict(regime=regime, due=due, miss=miss, fixed_tick=t,
                               fixed=fixed, adaptive=v[0,BOTH], option=round(fixed-v[0,BOTH],12),
                               stop_if_both=next(i for i in range(due+1) if table[i,BOTH])))
            for method in (METHODS if miss == MISS else ("bellman","guarded")):
                policy = solve(model,due,True,miss)[0] if method=="independent" else table
                if method == "fixed_fit":
                    policy = {state: state[0] >= t for state in table}
                results = [replay(p,due,ticket,method,policy,miss=miss) for p in cases]
                exact = fsum(w * replay(p,due,ticket,method,policy,miss=miss)["cost"]
                             for p,w in weighted)
                def total(k):
                    return sum(r[k] for r in results)
                rows.append(dict(regime=regime, due=due, miss=miss, method=method, n=N,
                                 unresolved=sum(p.verified>due for p in cases),
                                 alerts=total("alerts"), unnecessary=total("unnecessary"),
                                 missed=total("missed"), backup=total("backup"),
                                 mean_cost=round(total("cost")/N, 8), exact_cost=round(exact,10)))
    return rows, paths, prices


def report(gates, rows, prices):
    out = ["# 实验 05 · 等待与接管", "",
           "## 延期前检查 · 上轮 15 次延期，每种凭据各重放一次", "",
           "每行含 15 条时间线 × 6 种凭据。提前量只统计成功发出的提醒。故障注入替换上轮的停机区间。", "",
           "| 策略 | 原停机下错过目标 /90 | 允许重试后仍错过新边界 /90 | 首次成功提醒提前总分钟 | 备用实际接管 | 单一已知故障下未发出 /270 | 隐藏共同故障下未发出 /90 |",
           "|---|---:|---:|---:|---:|---:|---:|"]
    for gate in GATES:
        part = [r for r in gates if r["gate"]==gate]
        old = [r for r in part if r["fault"]=="recorded"]
        known = [r for r in part if r["fault"] in ("main","spare","powerA")]
        vals = [sum(r[k] for r in old) for k in ("missed","missed_with_retry","early","backup")]
        vals += [sum(r["missed"] for r in known),
                 sum(r["missed"] for r in part if r["fault"]=="hidden")]
        out.append(f"| {gate} | "+" | ".join(map(str,vals))+" |")
    for regime in REGIMES:
        sub = [r for r in rows if r["regime"]==regime and r["miss"]==MISS]
        unresolved = sum(r["unresolved"] for r in sub if r["method"]=="now")
        out.extend(["",f"## {regime} · {3*N} 条，其中 {unresolved} 条需提醒", "",
                    "| 策略 | 提醒 | 事后多余 | 未提醒且未自动完成 | 备用接管 | 样本平均代价 | 生成分布精确期望 |",
                    "|---|---:|---:|---:|---:|---:|---:|"])
        for m in METHODS:
            part = [r for r in sub if r["method"]==m]
            vals = [sum(r[k] for r in part) for k in ("alerts","unnecessary","missed","backup")]
            avg = sum(r["mean_cost"] for r in part)/len(part)
            exact = sum(r["exact_cost"] for r in part)/len(part)
            out.append(f"| {m} | "+" | ".join(map(str,vals))+f" | {avg:.4f} | {exact:.6f} |")
    out.extend(["","## 代价敏感性 · 已知共用故障源，剩余 30 分钟", "",
                "固定时刻和自适应代价均为拟合模型的预测。实际漏报与提醒来自相同的 3,000 个留出样本。","",
                "| 漏报代价 | 双通道存活时停止等待（分钟） | 最佳固定代价 | 自适应代价 | 选择权价值 | 留出漏报 | 留出提醒 |",
                "|---:|---:|---:|---:|---:|---:|---:|"])
    for p in prices:
        if p["regime"]=="shared" and p["due"]==6:
            r = next(r for r in rows if r["regime"]=="shared" and r["due"]==6
                     and r["method"]=="bellman" and r["miss"]==p["miss"])
            out.append(f"| {p['miss']:.0f} | {5*p['stop_if_both']} | {p['fixed']:.6f} | "
                       f"{p['adaptive']:.6f} | {p['option']:.6f} | {r['missed']} | {r['alerts']} |")
    out.extend(["", "成本分值和失效率均为合成设定。shared 与 hidden 复用相同真实轨迹，不能相加为独立样本。"])
    return "\n".join(out)+"\n"


if __name__ == "__main__":
    fit, samples = learn()
    gates = gate_audit()
    rows, paths, prices = simulate(fit)
    for name, data in (("gates",gates),("km",samples),("runs",rows),("paths",paths),("option",prices)):
        save("stop_"+name+".csv",data)
    text = report(gates,rows,prices)
    (OUT/"stop_report.md").write_text(text,encoding="utf-8")
    print(text)
