"""Offline single-command cross-layer wait witness; no I/O except its JSON report."""
from dataclasses import dataclass, replace
from itertools import combinations
import json

from handoff_cert import Contract, certificate


@dataclass(frozen=True)
class Case:
    contract: Contract
    stage_start: int
    slots: frozenset[int]  # available dispatch slots of a compatible active plan
    obs: str = "unknown"

    def __post_init__(self):
        if type(self.stage_start) is not int or not 0 <= self.stage_start <= self.contract.deadline:
            raise ValueError("stage_start outside receiver horizon")
        if self.obs not in ("unknown", "complete_empty"):
            raise ValueError("unsupported observation")
        if any(type(s) is not int or not 0 <= s <= self.contract.deadline for s in self.slots):
            raise ValueError("invalid dispatch slot")


def layer_sets(c):
    p = c.contract
    ticks = frozenset(range(p.now, p.deadline+1))
    band = certificate(p, c.obs)
    return {
        "plan": frozenset(s for s in ticks if s+p.delay_max <= c.stage_start),
        "revision_sender": ticks & c.slots,
        "receiver": frozenset(s for s in ticks if band and band[0] <= s <= band[1]),
    }


def joined(c):
    return frozenset.intersection(*layer_sets(c).values())


def loss_witness(c, s):
    """Independent chronological receiver: do not call handoff_cert's world/receiver helpers."""
    p = c.contract
    if s < p.now or s > p.deadline:
        return ("outside_decision_horizon",)
    if s not in c.slots:
        return ("no_sender_slot",)
    for old in [None, *range(p.earliest, p.latest+1)]:
        if c.obs == "complete_empty" and old is not None and old < p.now:
            continue  # same-tick admission after read is still possible
        for delay in range(p.delay_min, p.delay_max+1):
            delivered = sorted([s+delay] + ([] if old is None else [old]))
            commits = []
            for tick in delivered:
                if tick > p.deadline:
                    continue
                if commits:
                    age = tick-commits[-1]
                    if (age <= p.ttl if p.inclusive else age < p.ttl):
                        continue
                commits.append(tick)
            if len(commits) != 1:
                return ("wrong_effect_count", old, delay, tuple(commits))
            if commits[0] > c.stage_start:
                return ("stage_miss", old, delay, tuple(commits))
    return None


def chronological(c):
    return frozenset(s for s in range(c.contract.now, c.contract.deadline+1)
                     if loss_witness(c, s) is None)


def sample():
    return Case(Contract(2,3,1,0,0,1,5), 2, frozenset({1,3}))


def example(c):
    return {"layers": {k: sorted(v) for k,v in layer_sets(c).items()},
            "joined": sorted(joined(c)), "chronological": sorted(chronological(c)),
            "witness": {s: loss_witness(c,s) for s in range(c.contract.now,c.contract.deadline+1)}}


def grid():
    # Finite declared parameter product, not a sample from real traffic.
    counts = dict(cases=0, physically_feasible=0, join_vs_oracle_set_mismatches=0,
                  local_nonempty_false_accept=0, pairwise_false_accept=0,
                  sender_hull_false_accept=0)
    h = 5
    for now in (1,2,3):
        ticks = frozenset(range(now,h+1))
        for early,late in ((1,1),(1,3),(2,3),(2,4),(3,4)):
          for d0,d1 in ((0,0),(0,1),(1,2)):
           for ttl in (0,1,2):
            for inc in (False,True):
             p = Contract(early,late,now,d0,d1,ttl,h,inc)
             for obs in ("unknown","complete_empty"):
              for when in range(now,h+1):
               base = Case(p,when,ticks,obs)
               layers = layer_sets(base)
               plan, recv = layers["plan"], layers["receiver"]
               # Factor only the known sender schedule; physics still replayed by world.
               witnessed = chronological(base)
               for mask in range(1 << len(ticks)):
                slots = frozenset(s for s in ticks if mask & (1 << (s-now)))
                truth = witnessed & slots
                actual = plan & recv & slots
                hull = frozenset(range(min(slots),max(slots)+1)) if slots else slots
                counts["cases"] += 1
                counts["physically_feasible"] += bool(truth)
                counts["join_vs_oracle_set_mismatches"] += actual != truth
                counts["local_nonempty_false_accept"] += bool(plan and recv and slots and not truth)
                counts["pairwise_false_accept"] += all(a & b for a,b in combinations((plan,recv,slots),2)) and not truth
                counts["sender_hull_false_accept"] += bool(plan & recv & hull and not truth)
    return counts


def report():
    c = sample()
    repair = replace(c,slots=c.slots | {2})
    expiry = Case(Contract(1,2,1,0,0,2,5),2,frozenset({1,3}))
    late = replace(expiry,contract=replace(expiry.contract,now=2))
    return {"pairwise_trap": example(c), "one_slot_repair": example(repair),
            "before_wait": example(expiry), "after_one_tick_no_new_evidence": example(late),
            "grid": grid()}


if __name__ == "__main__":
    print(json.dumps(report(),indent=2))