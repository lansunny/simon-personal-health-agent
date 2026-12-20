"""Retrospective guard audit on the original schedules and four selected stress cases."""
import csv
from collections import Counter
from itertools import product

from guard import guard
from model import STEP
from portfolio import CORNER, window
from portfolio_replay import BUSY, case_at
from search import replay
from search_oracle import hard_milp
from search_replay import BUDGETS, OUT, generated


def schedules():
    for slack, busy, device, gap in product((-25, 0, 20, 50, 80), range(4), (0, 55), (0, 80)):
        yield f"S{slack}_B{busy}_D{device}_G{gap}", case_at(slack, BUSY[busy], device, 1, gap)
    for n in (4, 6, 8):
        seeds = list(range(100, 112))
        if n > 4:
            seeds.extend(range(200, 212))
        for seed in seeds:
            yield f"{'N' if seed < 200 else 'H'}{n}_{seed}", generated(n, seed)
    # Selected after screening for an unresolved seed and a feasible alternative.
    for n, i in [(3, 309), (4, 261), (6, 255), (8, 288)]:
        yield f"stress{n}_{i}", generated(n, i)


def reference(case):
    if len(case.goals) <= 4:
        return window(case, worlds=(CORNER,)).last_safe
    if hard_milp(case, 0):
        return None
    lo, hi = 0, max(g.deadline for g in case.goals) // STEP + 1
    while hi - lo > 1:
        mid = (lo+hi)//2
        if hard_milp(case, mid*STEP) == 0:
            lo = mid
        else:
            hi = mid
    return lo*STEP


def run():
    rows = []
    for key, case in schedules():
        safe = reference(case)
        for reserve, budget in product((False, True), BUDGETS):
            a = guard(case, 0, budget, reserve=reserve)
            early = (safe or 0) - a.alert_at
            assert a.expanded <= budget and early >= 0
            assert not a.exact or early == 0
            assert a.status != "conflict_proved" or safe is None
            assert a.conflict_by is None or safe is None or a.conflict_by > safe
            if a.witness is not None:
                assert safe is not None and replay(case, a.alert_at, a.witness)[0] == 0
            else:
                assert a.alert_at == 0
            rows.append(dict(key=key, reserve=int(reserve), budget=budget, status=a.status, last_safe=safe,
                             alert_at=a.alert_at, early=early, exact=int(a.exact),
                             conflict_by=a.conflict_by, expanded=a.expanded,
                             probes=a.probes, unknown=a.unknown))
    OUT.mkdir(exist_ok=True)
    with (OUT / "guard_runs.csv").open("w", newline="", encoding="utf-8-sig") as f:
        writer = csv.DictWriter(f, fieldnames=list(rows[0]))
        writer.writeheader()
        writer.writerows(rows)
    for stress, reserve, budget in product((False, True), (False, True), BUDGETS):
        rs = [r for r in rows if r['key'].startswith('stress') == stress and
              r['budget'] == budget and r['reserve'] == reserve]
        print('stress' if stress else 'base', 'reserve', reserve, budget, Counter(r['status'] for r in rs),
              'proved', sum(r['exact'] for r in rs), 'early_minutes', Counter(r['early'] for r in rs),
              'any_unknown', sum(bool(r['unknown']) for r in rs))


if __name__ == "__main__":
    run()
