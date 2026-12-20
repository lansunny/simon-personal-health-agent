"""Offline Phase 1 two-issue admission experiment. Never uses real notifications."""
from dataclasses import asdict, dataclass
import argparse
import hashlib
from itertools import permutations, product
import json
from tempfile import TemporaryDirectory

from handoff import Alarm, Pair, db, effects
from handoff_scope import uncovered
from model import STEP
from portfolio import CORNER, RESERVE, VERIFY, Case, Goal, bound


MODEL = "simon.local.duo.v1"
PREFIX = "phase1-duo/v1/"
MODES = ("bundled", "staggered")


@dataclass(frozen=True)
class Issue:
    key: str
    deadline: int
    review_resource: str
    executor_resource: str
    review: int          # complete CORNER stage duration, excluding reminder delivery
    execution: int       # complete local stage duration, including verification
    delay: int = CORNER.delivery
    reserve: int = RESERVE

    def __post_init__(self):
        fields = (self.deadline, self.review, self.execution, self.delay, self.reserve)
        if any(type(x) is not int or not 0 <= x <= 600 for x in fields):
            raise ValueError("unsupported virtual-minute input")
        if not self.review or not self.execution:
            raise ValueError("positive stage durations required")
        if not isinstance(self.key, str) or not 0 < len(self.key) <= 64:
            raise ValueError("invalid issue ID")
        # The experiment assumes approval and execution are different resource classes.
        for val, prefix in ((self.review_resource, "review/"), (self.executor_resource, "executor/")):
            if not isinstance(val, str) or not len(prefix) < len(val) <= 64 or not val.startswith(prefix):
                raise ValueError("explicit role-scoped resource identity required")

    @property
    def own_latest(self):
        return (self.deadline - self.delay - self.review - self.execution - self.reserve) // STEP * STEP


@dataclass(frozen=True)
class Stage:
    issue: str
    kind: str
    resource: str
    start: int
    end: int


@dataclass(frozen=True)
class Plan:
    now: int
    policy: str
    releases: tuple
    stages: tuple


def validate(issues, releases, stages, now):
    """Independent witness checker; never trusts a solver's protected flag."""
    if (type(now) is not int or now < 0 or now % STEP or not isinstance(issues, (tuple, list)) or len(issues) != 2
            or not all(isinstance(i, Issue) for i in issues) or len({i.key for i in issues}) != 2):
        return False
    if (not isinstance(releases, tuple) or not isinstance(stages, tuple)
            or len(releases) != 2 or len(stages) != 4
            or any(type(t) is not int or t < now or t % STEP for t in releases)):
        return False
    expected = {(x.key, k) for x in issues for k in ("review", "execution")}
    seen = {}
    for stage in stages:
        if (not isinstance(stage, Stage) or type(stage.start) is not int or type(stage.end) is not int
                or (stage.issue, stage.kind) not in expected or (stage.issue, stage.kind) in seen):
            return False
        seen[stage.issue, stage.kind] = stage
    for x, sent in zip(issues, releases, strict=True):
        a, b = seen[x.key, "review"], seen[x.key, "execution"]
        if (a.resource != x.review_resource or b.resource != x.executor_resource
                or a.start < sent + x.delay or a.end - a.start != x.review
                or b.start < a.end or b.end - b.start != x.execution
                or b.end + x.reserve > x.deadline):
            return False
    return all(a.resource != b.resource or a.end <= b.start or b.end <= a.start
               for i, a in enumerate(stages) for b in stages[i+1:])


def prove(issues, releases, now):
    """Try both orders per stage. For any fixed order earliest placement suffices."""
    for review in permutations(range(2)):
        free = {}
        ready = {}
        approvals = []
        for i in review:
            x = issues[i]
            s = max(releases[i] + x.delay, free.get(x.review_resource, 0))
            ready[i] = free[x.review_resource] = s + x.review
            approvals.append(Stage(x.key, "review", x.review_resource, s, s + x.review))
        for work in permutations(range(2)):
            free = {}
            tasks = []
            for i in work:
                x = issues[i]
                s = max(ready[i], free.get(x.executor_resource, 0))
                free[x.executor_resource] = s + x.execution
                tasks.append(Stage(x.key, "execution", x.executor_resource, s, s + x.execution))
            stages = tuple(approvals + tasks)
            if validate(issues, releases, stages, now):
                return stages
    return None


def choose(issues, now=0, mode="bundled"):
    """Defers individual alerts only after preserving latest feasible common alert."""
    if (not isinstance(issues, (tuple, list)) or len(issues) != 2 or type(now) is not int or now < 0 or now % STEP
            or not all(isinstance(i, Issue) for i in issues) or issues[0].key == issues[1].key
            or mode not in MODES):
        raise ValueError("two unique issues at a five-minute virtual decision tick expected")
    solo = tuple(i.own_latest for i in issues)
    if min(solo) < now:
        return None
    for t in range(min(solo), now - 1, -STEP):
        if stages := prove(issues, (t, t), now):
            best = Plan(now, mode, (t, t), stages)
            break
    else:
        return None
    if mode == "bundled":
        return best
    def score(times):
        return sum(times), -len(set(times)), tuple(times)
    for times in product(*(range(t, limit + 1, STEP) for limit in solo)):
        if score(times) > score(best.releases) and (stages := prove(issues, times, now)):
            best = Plan(now, mode, times, stages)
    return best


def local_admit(pair, issues, plan, *, permit_local=False):
    """Once per sandbox. Stage all alarm groups, then make the batch visible atomically.

    Only returns stage commitments. Actual local end-to-end receipts are observed
    separately. Hard gate is a complete current proof, never implied user approval.
    """
    if permit_local is not True:
        raise PermissionError("local timer simulation is not enabled")
    if (plan is None or not isinstance(plan, Plan) or plan.policy not in MODES
            or not validate(issues, plan.releases, plan.stages, plan.now)):
        raise ValueError("no validated joint schedule")
    if plan.policy == "bundled" and len(set(plan.releases)) != 1:
        raise ValueError("bundled plan has staggered timings")
    if (pair.realtime or pair.mode != "guarded" or len(pair.roles) != 2
            or len(set(pair.files.values())) != 2):
        raise ValueError("requires virtual guarded split timers")
    groups = {t: tuple(i.key for i, value in zip(issues, plan.releases, strict=True) if value == t)
              for t in sorted(set(plan.releases))}
    alarms = tuple(Alarm(PREFIX + str(t), 1, t, t) for t in groups)
    expected = [(a.job, a.rev, a.target, a.limit, 1) for a in alarms]
    wanted = json.dumps([MODEL, [asdict(i) for i in issues], asdict(plan)], sort_keys=True)
    fingerprint = hashlib.sha256(wanted.encode()).hexdigest()
    with db(pair.sink, 5) as c:
        c.execute("BEGIN IMMEDIATE")
        c.execute("CREATE TABLE IF NOT EXISTS duo_admission (slot INTEGER PRIMARY KEY CHECK(slot=1), fingerprint TEXT NOT NULL)")
        old = c.execute("SELECT fingerprint FROM duo_admission WHERE slot=1").fetchone()
        rows = c.execute("SELECT job,rev,target,lim,active FROM current").fetchall()
        if old:
            if old != (fingerprint,) or sorted(rows) != sorted(expected):
                raise RuntimeError("cannot rebind or repair a published admission automatically")
        else:
            if rows:
                raise RuntimeError("requires a dedicated local receiver")
            for a in alarms:
                if uncovered("split", a, pair.arm(a), "one_worker_or_timer"):
                    raise RuntimeError("not all local alarm groups are covered")
            c.executemany("INSERT INTO current VALUES(?,?,?,?,?)", expected)
            c.execute("INSERT INTO duo_admission VALUES(1,?)", (fingerprint,))
    return groups


TOPOLOGIES = {"separate": (False, False), "review": (True, False),
              "executor": (False, True), "both": (True, True)}
# Frozen dimensional fixtures, not random or representative of any user workload.
FIXTURES = (
    ("balanced", 0, ((115, 8, 11), (120, 12, 14))),
    ("loose_tail", 0, ((90, 5, 8), (165, 12, 21))),
    ("late_arrival", 10, ((70, 12, 9), (110, 7, 16))),
    ("both_tight", 0, ((75, 9, 12), (79, 8, 10))),
    ("swap_order", 5, ((125, 4, 30), (95, 20, 5))),
    ("asym_exec", 0, ((95, 18, 7), (140, 3, 35))),
    ("review_heavy", 0, ((148, 32, 3), (155, 29, 6))),
)


def fixture(shape, topology):
    share_review, share_executor = TOPOLOGIES[topology]
    return tuple(Issue(key, deadline, "review/" + ("same" if share_review else key),
                       "executor/" + ("same" if share_executor else key),
                       review + CORNER.extra_review, execution + CORNER.local_lag + VERIFY)
                 for key, (deadline, review, execution) in zip(("A", "B"), shape, strict=True))


def audit():
    rows = []
    for (name, now, shape), topology in product(FIXTURES, TOPOLOGIES):
        issues = fixture(shape, topology)
        solo = tuple(i.own_latest for i in issues)
        separate_ok = min(solo) >= now and prove(issues, solo, now) is not None
        bundled, staggered = (choose(issues, now, m) for m in MODES)
        if (bundled is None) != (staggered is None):
            raise AssertionError("staggered must preserve bundling's feasible set")
        if topology == "both":
            # Match the original shared solver under identical stage bounds.
            gs = tuple(Goal(x.key, x.deadline, review, 0, local, 1, 0)
                       for x, (_, review, local) in zip(issues, shape, strict=True))
            for t in range(now, max(i.deadline for i in issues) + STEP, STEP):
                if bool(prove(issues, (t, t), now)) != (bound(Case(gs), t, (CORNER,)) == 0):
                    raise AssertionError("disagreement with fully-shared Phase 0 solver")
        rows.append({"fixture": name, "topology": topology, "now": now,
                     "separate_claims_protected": min(solo) >= now,
                     "separate_actually_protected": separate_ok, "solo_latest": solo,
                     "bundled": bundled.releases if bundled else None,
                     "staggered": staggered.releases if staggered else None,
                     "delay_earned": sum(staggered.releases) - sum(bundled.releases) if bundled else None,
                     "extra_interruptions": len(set(staggered.releases)) - 1 if bundled else None})
    feasible = [r for r in rows if r["bundled"] is not None]
    wins = [r for r in feasible if r["delay_earned"] > 0]
    per_resource = {k: {"cases": len(c),
                        "jointly_feasible": sum(r["bundled"] is not None for r in c),
                        "false_separate": sum(r["separate_claims_protected"] and
                                              not r["separate_actually_protected"] for r in c),
                        "stagger_wins": sum(bool(r["delay_earned"]) for r in c)}
                    for k in TOPOLOGIES if (c := [r for r in rows if r["topology"] == k])}
    return {"rows": rows, "fixtures": len(rows), "joint_feasible": len(feasible),
            "separate_false_protection": sum(r["separate_claims_protected"] and
                                             not r["separate_actually_protected"] for r in rows),
            "stagger_delayed_issues_cases": len(wins),
            "stagger_delay_minutes": sum(r["delay_earned"] for r in wins),
            "stagger_extra_interruptions": sum(r["extra_interruptions"] for r in feasible),
            "resource_slices": per_resource}


def demo(mode):
    issues = fixture(FIXTURES[1][2], "both")
    plan = choose(issues, mode=mode)
    with TemporaryDirectory(prefix="simon_duoadmit_") as f, Pair(f) as pair:
        groups = local_admit(pair, issues, plan, permit_local=True)
        for t in groups:
            pair.call("tick", t)
            pair.call("tick", t)
        local_admit(pair, issues, plan, permit_local=True)
        receipts = [{"time": t, "issues": groups[t],
                     "local_receipts": [row[2] for row in effects(pair.sink, PREFIX + str(t))]}
                    for t in groups]
        if any(r["local_receipts"] != [r["time"]] for r in receipts):
            raise AssertionError("unexpected local timer result")
    return {"mode": mode, "plan": asdict(plan), "receipts": receipts, "scope": MODEL}


if __name__ == "__main__":
    ap = argparse.ArgumentParser(description=__doc__)
    ap.add_argument("operation", nargs="?", choices=("audit", "demo"), default="audit")
    ap.add_argument("--mode", choices=MODES, default="bundled")
    args = ap.parse_args()
    print(json.dumps(audit() if args.operation == "audit" else demo(args.mode), indent=2))
