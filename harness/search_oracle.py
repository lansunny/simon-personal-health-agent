"""Independent references for the two levels of the Phase 0.3 objective."""
from portfolio import CORNER, WORLDS, VERIFY, RESERVE, simulate, plans, dro, mean
from model import STEP


def exhaustive(case, sent):
    """Use the original simulator and risk functions, including every nonempty subset."""
    if len(case.goals) > 4:
        raise ValueError("Exhaustive audit capped at four goals")
    best = None
    for plan in plans(len(case.goals)):
        hard = simulate(case, plan, sent, CORNER)[0]
        if best is None or hard <= best[0]:
            loss = tuple(simulate(case, plan, sent, w)[1] for w in WORLDS)
            score = hard, round(100*dro(loss)), round(100*mean(loss))
            best = score if best is None else min(best, score)
    return best


def hard_milp(case, sent):
    """Time-indexed two-resource MILP on the exact 5-minute data lattice.

    Remote always fails in CORNER. Removing an unsuccessful job never hurts
    another one. Optimize the saved weight of the remaining local jobs.
    """
    import numpy as np
    from scipy.optimize import milp, Bounds, LinearConstraint
    from scipy.sparse import coo_matrix

    n = len(case.goals)
    total = sum(g.miss for g in case.goals)
    horizon = max(g.deadline for g in case.goals)
    durations = [(g.review + CORNER.extra_review, g.local + CORNER.local_lag + VERIFY)
                 for g in case.goals]
    grid = [sent, case.device_free, CORNER.delivery, RESERVE, horizon]
    grid.extend(v for pair in (*case.busy, *durations) for v in pair)
    grid.extend(g.deadline for g in case.goals)
    if any(v % STEP for v in grid):
        raise ValueError("This MILP audit is exact only for on-grid inputs")
    # Rows for each job: one admission at most, chosen on both resources or neither.
    upper = [1]*n + [0]*n
    lower = [-np.inf]*n + [0]*n
    constraints = {}
    obj, ri, ci, values = [], [], [], []

    def add(row, value):
        ri.append(row)
        ci.append(len(obj))
        values.append(value)

    def key(k, rhs):
        if k not in constraints:
            constraints[k] = len(upper)
            lower.append(-np.inf)
            upper.append(rhs)
        return constraints[k]

    for i, g in enumerate(case.goals):
        review, run = durations[i]
        latest = g.deadline - RESERVE - run
        first = sent + CORNER.delivery
        # At every t, starts on the device cannot exceed approvals finished by t.
        for t in range(first, latest - review + 1, STEP):
            if any(t < b and t+review > a for a, b in case.busy):
                continue
            add(i, 1)
            add(n+i, 1)
            for k in range(t, t+review, STEP):
                add(key(("user", k), 1), 1)
            for k in range(t+review, latest+1, STEP):
                add(key((i, k), 0), -1)
            obj.append(-g.miss)
        for t in range(max(first+review, case.device_free), latest+1, STEP):
            add(n+i, -1)
            for k in range(t, t+run, STEP):
                add(key(("device", k), 1), 1)
            for k in range(t, latest+1, STEP):
                add(key((i, k), 0), 1)
            obj.append(0)

    if not obj:
        return total
    matrix = coo_matrix((values, (ri, ci)), shape=(len(upper), len(obj))).tocsc()
    result = milp(obj, integrality=1, bounds=Bounds(0, 1),
                  constraints=LinearConstraint(matrix, lower, upper),
                  options={"mip_rel_gap": 0.0, "time_limit": 30.0})
    if not result.success or abs(result.fun - round(result.fun)) > 1e-5:
        raise RuntimeError(f"Uncertified reference: {result.message}")
    return total + round(result.fun)
