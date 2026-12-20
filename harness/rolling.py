"""Phase 0.4: first warning under changing facts. Only virtual clocks."""
from dataclasses import dataclass, field, replace
from itertools import permutations

from guard import Advice, guard
from model import STEP
from portfolio import CORNER, RESERVE, VERIFY, Case, simulate
from portfolio_replay import case_at

METHODS = ("poll30", "event", "keys", "witness", "margin10")
DEPENDENCIES = ("calendar", "review", "device", "copy")
HORIZON = 120


@dataclass(frozen=True)
class Fact:
    at: int
    arrival: int
    key: str
    version: int
    value: object

    def __post_init__(self):
        if self.arrival < self.at or self.version <= 0:
            raise ValueError("facts require causal arrival and a positive source version")


@dataclass
class Snapshot:
    slack: int
    versions: dict = field(default_factory=dict)
    values: dict = field(default_factory=dict)
    conflicts: set = field(default_factory=set)

    def disputed(self):
        """Only inputs used by this planner can invalidate a wait."""
        return tuple(key for key in DEPENDENCIES if key in self.conflicts)

    def accept(self, f):
        previous = self.versions.get(f.key, 0)
        if f.version < previous:
            return False
        if f.version == previous:
            if f.key in self.conflicts or self.values[f.key] == f.value:
                return False
            # A source version names one full value. Neither arrival order
            # nor repeated copies resolve a contradiction within that version.
            self.conflicts.add(f.key)
            del self.values[f.key]
            return True
        self.conflicts.discard(f.key)
        self.versions[f.key] = f.version
        self.values[f.key] = f.value
        return True

    def case(self) -> Case | None:
        # In CORNER the cloud fails. No offline copy for even one job rules out full coverage.
        if self.disputed() or not self.values.get("copy", True):
            return None
        case = case_at(self.slack, self.values.get("calendar", ()), self.values.get("device", 0))
        extra = self.values.get("review", 0)
        return replace(case, goals=tuple(replace(g, review=g.review+extra) for g in case.goals))

    def dependencies(self):
        return tuple(self.versions.get(key, 0) for key in DEPENDENCIES)


@dataclass(frozen=True)
class Episode:
    key: str
    slack: int
    facts: tuple[Fact, ...]
    outage: tuple[int, int] = (0, 0)

    def __post_init__(self):
        if any(f.at % STEP or f.arrival % STEP for f in self.facts):
            raise ValueError("experiment uses five-minute ticks")
        if self.outage[0] < 0 or self.outage[1] < self.outage[0] or any(t % STEP for t in self.outage):
            raise ValueError("invalid outage")


def can_cover(case, sent):
    """Separate exhaustive feasibility check. Exactly three jobs, all local in CORNER."""
    if case is None:
        return False
    if len(case.goals) != 3:
        raise ValueError("reference restricted to three goals")
    orders = list(permutations(range(3)))
    for users in orders:
        clock = sent + CORNER.delivery
        ready = {}
        for i in users:
            d = case.goals[i].review + CORNER.extra_review
            for a, b in sorted(case.busy):
                if clock < b and clock + d > a:
                    clock = b
            clock += d
            ready[i] = clock
        for jobs in orders:
            device = case.device_free
            for i in jobs:
                g = case.goals[i]
                device = max(device, ready[i]) + g.local + CORNER.local_lag + VERIFY
                if device + RESERVE > g.deadline:
                    break
            else:
                return True
    return False


def reference(ep, observed=False, downtime=False):
    """First tick at which one more tick would be unsafe in the then-known world."""
    state = Snapshot(ep.slack)
    for t in range(0, HORIZON+1, STEP):
        for f in ep.facts:
            if (f.arrival if observed else f.at) == t:
                state.accept(f)
        if downtime and ep.outage[0] <= t < ep.outage[1]:
            continue
        if state.disputed():
            return t, None  # cannot certify or disprove physical feasibility
        if not can_cover(state.case(), t+STEP):
            return t, can_cover(state.case(), t)
    raise ValueError("no reference alarm within horizon")


def restriction(old, new):
    """Sufficient conditions: no relaxation, including no removed busy intervals."""
    return (old is not None and new is not None and old.device_free <= new.device_free
            and set(old.busy) <= set(new.busy)
            and all(a.review <= b.review and replace(a, review=b.review) == b
                    for a, b in zip(old.goals, new.goals, strict=True)))


@dataclass(frozen=True)
class Recommendation:
    case: Case | None
    versions: tuple
    advice: Advice
    conflicts: tuple = ()


@dataclass
class Monitor:
    method: str
    current: Recommendation | None = None
    solves: int = 0
    expanded: int = 0
    checks: int = 0
    reused: int = 0

    def __post_init__(self):
        if self.method not in METHODS:
            raise ValueError(self.method)

    def tick(self, now, snapshot, changed):
        r = self.current
        versions = snapshot.dependencies()
        conflicts = snapshot.disputed()
        past_due = r is not None and now > r.advice.alert_at
        if (self.method == "poll30" and r and not conflicts and now % 30 and now < r.advice.alert_at):
            return None
        refresh = (not r or past_due or r.versions != versions or r.conflicts != conflicts
                   or (self.method == "event" and changed)
                   or (self.method == "poll30" and now % 30 == 0))
        if refresh:
            case = snapshot.case()
            # A still-feasible exact boundary stays exact after a restriction:
            # the next grid tick was already impossible before the change.
            keep = False
            if (self.method in ("witness", "margin10") and r and not past_due
                    and r.advice.exact and r.advice.witness and restriction(r.case, case)):
                self.checks += 1
                keep = not simulate(case, r.advice.witness, r.advice.alert_at, CORNER)[0]
            if keep:
                self.reused += 1
                a = r.advice
            elif conflicts:
                a = Advice(now, "source_conflict", None, None, 0, 0, 1)
            elif case is None:
                a = Advice(now, "conflict_proved", None, now, 0, 0, 0)
            else:
                self.solves += 1
                a = guard(case, now, 64)
                self.expanded += a.expanded
            self.current = Recommendation(case, versions, a, conflicts)
        target = self.current.advice.alert_at
        if self.method == "margin10":
            target -= 10
        return self.current if now >= target else None


def run(ep, method, trace=None, *, snapshot_age=None):
    """Optional one-shot secondary source. Age zero is an idealized upper benchmark."""
    if snapshot_age is not None and (snapshot_age < 0 or method not in ("margin10", "witness")):
        raise ValueError("unsupported snapshot")
    pulled = None
    seen = Snapshot(ep.slack)
    physical = Snapshot(ep.slack)
    monitor = Monitor(method)
    backlog = []
    for t in range(0, HORIZON+1, STEP):
        for f in ep.facts:
            if f.at == t:
                physical.accept(f)
            if f.arrival == t:
                backlog.append(f)
        if ep.outage[0] <= t < ep.outage[1]:
            if trace is not None:
                trace.append((t, "down", (), None, None))
            continue
        updates = [f.key for f in backlog if seen.accept(f)]
        backlog.clear()
        alarm = monitor.tick(t, seen, bool(updates))
        if alarm and pulled is None and snapshot_age is not None:
            pulled = t
            # The extra read can reveal older source changes ahead of a delayed push.
            # It may never reveal a future event or downgrade a newer version.
            for f in ep.facts:
                if f.key in DEPENDENCIES and f.at <= t-snapshot_age and seen.accept(f):
                    updates.append("read/" + f.key)
            alarm = monitor.tick(t, seen, bool(updates))
        if trace is not None:
            a = monitor.current.advice
            trace.append((t, "alert" if alarm else "wait", tuple(updates), a.alert_at, a.status))
        if alarm:
            actual = physical.case()
            return dict(sent=t, status=alarm.advice.status, boundary=alarm.advice.alert_at,
                        pulled=pulled,
                        versions=alarm.versions, solves=monitor.solves, expanded=monitor.expanded,
                        checks=monitor.checks, reused=monitor.reused, stale=int(alarm.versions != physical.dependencies()
                                                            or alarm.conflicts != physical.disputed()),
                        feasible=None if physical.disputed() else int(can_cover(actual, t)),
                        bad_witness=(None if physical.disputed() and alarm.advice.witness is not None
                                     else int(alarm.advice.witness is not None and
                                              (actual is None or simulate(actual, alarm.advice.witness,
                                                                         alarm.advice.alert_at, CORNER)[0] > 0))),
                        **({"source_conflicts": alarm.conflicts} if alarm.conflicts else {}))
    raise RuntimeError("missed alert within replay horizon")
