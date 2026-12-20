"""Phase 0: pure decisions. All times are virtual minutes, no I/O or live tools."""
from dataclasses import dataclass
from functools import lru_cache

STEP = 5
NEVER = 10**6
SCENARIOS = ("nominal", "slow", "shared_outage")
PRIOR = (0.80, 0.17, 0.03)
# A primary process is already running. Reserving one alternative costs one slot.
PAYOFF = {"main": (100, 0, 0), "fast": (0, 96, 0), "local": (0, 78, 78)}


def select_backup(method, payoff=PAYOFF, prior=PRIOR):
    """K=2 with main fixed. Scores represent offline design assumptions only."""
    names = [k for k in payoff if k != "main"]

    def score(name):
        if method == "topk":
            return sum(p * u for p, u in zip(prior, payoff[name], strict=True))
        if method == "robust":
            covered = [max(x, y) for x, y in zip(payoff["main"], payoff[name], strict=True)]
            # Design-screen only: post-observation switching may still be too late.
            return min(covered), sum(p * u for p, u in zip(prior, covered, strict=True))
        raise ValueError(method)

    return max(names, key=score)


@dataclass(frozen=True)
class Delays:
    delivery: float  # includes scheduler jitter and channel delay
    response: float  # uninterrupted slot for review, consent and handoff
    run: float
    verify: float

    def typical(self):
        return Delays(5, 10, self.run * 2 // 3, 5)

    def midpoint(self):
        other = self.typical()
        return Delays(*[(getattr(self, field) + getattr(other, field)) / 2
                        for field in ("delivery", "response", "run", "verify")])


@dataclass(frozen=True)
class Case:
    title: str = "面试作品集导出"
    deadline: int = 240  # 14:00 -> 18:00
    busy: tuple = ()
    backup_minutes: int = 90
    reserve: int = 10

    def bound(self, backup):
        runtime = self.backup_minutes if backup == "local" else 35
        return Delays(10, 20, runtime, 10)


def finish(sent, delays, case):
    """Earliest verified finish given actual delays. Only handoff needs a person."""
    start = sent + delays.delivery
    for left, right in sorted(case.busy):
        if start < right and start + delays.response > left:
            start = right
    return start + delays.response + delays.run + delays.verify


def latest(case, bound):
    # Monotone finish time because earlier arrivals can wait for a free slot.
    for t in range(case.deadline // STEP * STEP, -1, -STEP):
        if finish(t, bound, case) + case.reserve <= case.deadline:
            return t
    return None


def cutoff(case, backup, method):
    bound = case.bound(backup)
    if method == "robust":
        return latest(case, bound)
    if method == "average":
        return latest(case, bound.midpoint())
    if method == "fixed30":
        return max(0, case.deadline - 30)
    raise ValueError(method)


@dataclass(frozen=True)
class Signal:
    ready: int
    success: bool
    weight: int = 1


# Development prior. A query at t reads a snapshot at t, with a reply one tick later.
DEV = (Signal(15, False, 2), Signal(50, False, 2), Signal(80, False, 1),
       Signal(25, True, 5), Signal(65, True, 4), Signal(95, True, 4),
       Signal(130, True, 1), Signal(NEVER, True, 1))
QUERY = 5
POLL_COST = 1.0
FALSE_ALARM_COST = 8.0
DELAY_COST = 0.08


@lru_cache(None)
def optimize(limit, budget=3, training=DEV, poll_cost=POLL_COST,
             alarm_cost=FALSE_ALARM_COST, delay_cost=DELAY_COST):
    """Finite horizon DP. Only 'unknown' continues. No test episode is passed in."""
    total = sum(s.weight for s in training)

    @lru_cache(None)
    def solve(last, left):
        # Costs weighted by original mass; no renormalization across branches.
        pending = [s for s in training if s.ready > last]
        stop = sum(s.weight * (alarm_cost if s.success else
                               delay_cost * max(0, limit - s.ready)) for s in pending)
        best = (stop, ())
        if not left or not pending:
            return best
        first = 0 if last < 0 else last + QUERY
        for t in range(first, limit - QUERY + 1, STEP):
            cost = poll_cost * sum(s.weight for s in pending)
            cost += sum(s.weight * delay_cost * (t + QUERY - s.ready)
                        for s in pending if not s.success and s.ready <= t)
            future, tail = solve(t, left - 1)
            candidate = (cost + future, (t,) + tail)
            if (candidate[0], len(candidate[1])) < (best[0], len(best[1])):
                best = candidate
        return best

    cost, schedule = solve(-1, budget)
    return cost / total, schedule


def checks(policy, limit, budget=3):
    if policy == "dp":
        return optimize(limit, budget)[1]
    if budget <= 0 or limit < QUERY:
        return ()
    if policy == "last":
        return (limit - QUERY,)
    if policy == "periodic":
        slots = (limit - QUERY) // STEP
        return tuple(sorted({i * slots // budget * STEP for i in range(1, budget + 1)}))
    if policy == "none":
        return ()
    raise ValueError(policy)


@dataclass
class Guard:
    """One incident and one deadline revision. Delivery != acknowledgment != success."""
    sent: int | None = None
    verified: bool = False
    reason: str = ""
    acknowledged: bool = False
    final_sent: int | None = None

    def tick(self, now, safe_until, evidence="unknown", acknowledged=False):
        self.acknowledged |= acknowledged
        if evidence == "verified":
            self.verified = True
        if self.verified or self.acknowledged or self.final_sent is not None:
            return
        if self.sent is not None:
            # Early warning received no acknowledgment. Only one final escalation.
            if safe_until is None or now >= safe_until:
                self.final_sent = now
            return
        if safe_until is None or now > safe_until:
            reason = "bounded_recovery_already_lost"
        elif evidence == "failed":
            reason = "confirmed_failure"
        elif now >= safe_until:
            reason = "unresolved_at_cutoff"
        else:
            return
        self.sent, self.reason = now, reason
        if safe_until is None or now >= safe_until:
            self.final_sent = now
