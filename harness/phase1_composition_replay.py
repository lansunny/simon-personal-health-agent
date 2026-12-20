"""Bounded offline resource-composition replay. No policy changes or external tools."""
import json
from dataclasses import dataclass
from itertools import combinations, permutations
from tempfile import TemporaryDirectory

from guard import guard
from handoff import Pair
from harness import schedule, trace
from model import STEP
from portfolio import CORNER, RESERVE, VERIFY, Case, Goal, Plan, bound, simulate, window


GOALS = (Goal("A", 105, 10, 7, 10, 100, 4),
         Goal("B", 110, 10, 8, 10, 65, 5))
TOPOLOGIES = {
    # Distinct ids denote independent human approval or executor lanes.
    "independent": ((0, 1), (0, 1)),
    "approval_shared": ((0, 0), (0, 1)),
    "executor_shared": ((0, 1), (0, 0)),
    "both_shared": ((0, 0), (0, 0)),
}
CONTROL_RELEASES = {
    "minus_one_tick": (35, 40),
    "at_individual_boundaries": (40, 45),
    "A_late_B_at_boundary": (45, 45),
    "A_at_boundary_B_late": (40, 50),
}


@dataclass(frozen=True)
class Witness:
    lost: int
    approvals: tuple
    executions: tuple


def reference(release, topology):
    """Tiny exact offline oracle, not a new runtime scheduler.

    One deterministic CORNER world. Release is when a request is sent, not when
    consent is assumed. Each modeled review must still occupy the indicated
    human lane; there is no real consent or execution. Enumerate both resource
    orders over all subsets, then place each stage as early as its order allows.
    """
    if len(release) != 2 or any(type(v) is not int or v < 0 for v in release):
        raise ValueError("two nonnegative integer alert times required")
    human, executor = TOPOLOGIES[topology]
    best = None
    for size in range(3):
        for ids in combinations(range(2), size):
            for approval in permutations(ids):
                available = {}
                ready = {}
                reviews = []
                for i in approval:
                    lane = human[i]
                    start = max(available.get(lane, 0), release[i] + CORNER.delivery)
                    end = start + GOALS[i].review + CORNER.extra_review
                    ready[i] = available[lane] = end
                    reviews.append((i, lane, start, end))
                for execution in permutations(ids):
                    free = {}
                    jobs = []
                    for i in execution:
                        lane = executor[i]
                        start = max(ready[i], free.get(lane, 0))
                        end = start + GOALS[i].local + CORNER.local_lag + VERIFY
                        if end + RESERVE > GOALS[i].deadline:
                            break
                        free[lane] = end
                        jobs.append((i, lane, start, end))
                    else:
                        lost = sum(g.miss for i, g in enumerate(GOALS) if i not in ids)
                        w = Witness(lost, tuple(reviews), tuple(jobs))
                        if best is None or w.lost < best.lost:
                            best = w
    return best


def grids(topology):
    return tuple((t, reference((t, t), topology))
                 for t in range(0, min(g.deadline for g in GOALS) + 1, STEP))


def unpack(w):
    return {"hard_loss": w.lost, "retained_jobs": [GOALS[i].name for i, *_ in w.executions],
            "approvals": [[GOALS[i].name, r, a, b] for i, r, a, b in w.approvals],
            "executions": [[GOALS[i].name, r, a, b] for i, r, a, b in w.executions]}


def report():
    individual = [window(Case((g,)), worlds=(CORNER,)).last_safe for g in GOALS]
    common_grid = {top: max(t for t, w in grids(top) if not w.lost) for top in TOPOLOGIES}
    return {"scope": "deterministic_offline_CORNER_no_busy_virtual_minutes",
            "individual_boundaries": individual, "common_alert_boundaries": common_grid,
            "controls": {name: {"release": release, "outcomes":
                                {top: unpack(reference(release, top)) for top in TOPOLOGIES}}
                         for name, release in CONTROL_RELEASES.items()},
            "both_shared_at_boundary":
                unpack(reference((common_grid["both_shared"],) * 2, "both_shared")),
            "both_shared_at_next_tick":
                unpack(reference((common_grid["both_shared"] + STEP,) * 2, "both_shared"))}


def live_local_pair():
    """Exercise the actual two timer workers + SQLite receiver; external I/O is absent."""
    with TemporaryDirectory(prefix="simon_composition_") as solo:
        with Pair(solo) as p:
            separate = [schedule(p, g.name, 1, Case((g,)), 0) for g in GOALS]
            p.call("tick", 35)
            before = [len(trace(p, g.name)) for g in GOALS]
            p.call("tick", 40)
            midway = [len(trace(p, g.name)) for g in GOALS]
            p.call("tick", 45)
            p.call("tick", 45)  # repeat cannot add receiver rows
            rows = {g.name: [[rev, at, bool(stale)] for rev, _, at, stale in trace(p, g.name)]
                    for g in GOALS}
    with TemporaryDirectory(prefix="simon_composition_joint_") as joint:
        with Pair(joint) as p:
            combined = schedule(p, "combined", 1, Case(GOALS), 0)
            p.call("tick", 15)
            p.call("tick", 15)
            jointly = [[rev, at, bool(stale)] for rev, _, at, stale in trace(p, "combined")]
    # Same two apparently valid reminders can lose a goal after delivery.
    return {"local_receipts_independent_jobs_same_sink": rows,
            "local_receipts_counts_at_35_40": [before, midway],
            "separate_timer_targets": [x.alarm.target for x in separate],
            "local_receipt_joint_job": jointly, "joint_timer_target": combined.alarm.target}


def check():
    """Compare exact models only in their common domain."""
    r = report()
    assert r["individual_boundaries"] == [40, 45]
    assert r["common_alert_boundaries"] == {
        "independent": 40, "approval_shared": 25, "executor_shared": 15, "both_shared": 15,
    }
    assert guard(Case(GOALS), 0, 64).alert_at == r["common_alert_boundaries"]["both_shared"]
    # A common send time + both resources shared is representable by portfolio.py.
    for t, w in grids("both_shared"):
        assert w.lost == bound(Case(GOALS), t, (CORNER,)), (t, w)
    # Both independent is expressible as two one-goal solves, including staggered alerts.
    for rel in CONTROL_RELEASES.values():
        assert reference(rel, "independent").lost == sum(
            bound(Case((g,)), t, (CORNER,)) for g, t in zip(GOALS, rel, strict=True))
    # For the common boundary, replay an explicit joint witness via existing simulate.
    w = reference((15, 15), "both_shared")
    plan = Plan(tuple(i for i, *_ in w.approvals), tuple(i for i, *_ in w.executions),
                frozenset(i for i, *_ in w.executions))
    assert simulate(Case(GOALS), plan, 15, CORNER)[0] == 0
    expected = {
        "minus_one_tick": [0, 65, 65, 65],
        "at_individual_boundaries": [0, 65, 65, 65],
        "A_late_B_at_boundary": [100, 100, 100, 100],
        "A_at_boundary_B_late": [65, 65, 65, 65],
    }
    for name, controls in r["controls"].items():
        assert [w["hard_loss"] for w in controls["outcomes"].values()] == expected[name]
    actual = live_local_pair()
    assert actual == {
        "local_receipts_independent_jobs_same_sink": {"A": [[1,40,False]], "B": [[1,45,False]]},
        "local_receipts_counts_at_35_40": [[0,0],[1,0]], "separate_timer_targets":[40,45],
        "local_receipt_joint_job": [[1,15,False]], "joint_timer_target":15,
    }
    r["actual_timer_replay"] = actual
    r["comparisons"] = {"common_grid_ticks_both_shared": len(grids("both_shared")),
                        "staggered_independent_cases": len(CONTROL_RELEASES)}
    return r


if __name__ == "__main__":
    print(json.dumps(check(), indent=2))
