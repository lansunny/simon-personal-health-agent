"""Single-replay admissibility certificates for an uncertain simulated reminder.

Discrete ticks. No network, original is omitted or commits once, retry is admitted
within [send+d0,send+d1], sink retains a key after the first *actual* commitment
(non-refreshing), and enforces a deadline and immutable version at admission.
The oracle enumerates every hidden order; policy receives only declared bounds.
"""
from dataclasses import dataclass, replace
from itertools import product
import json


@dataclass(frozen=True)
class Contract:
    earliest: int
    latest: int
    now: int
    delay_min: int
    delay_max: int
    ttl: int
    deadline: int
    inclusive: bool = True
    def __post_init__(self):
        if not (0<=self.earliest<=self.latest<=self.deadline and
                0<=self.now<=self.deadline and 0<=self.delay_min<=self.delay_max and self.ttl>=0):
            raise ValueError("invalid integer time contract")
        if not all(type(x) is int for x in (self.earliest,self.latest,self.now,
                self.delay_min,self.delay_max,self.ttl,self.deadline)):
            raise ValueError("integer ticks required")
    @property
    def radius(self):
        # When a store expires a key at exactly age TTL on integer ticks, its
        # last guaranteed age is TTL-1. Continuous strict bounds are OPEN.
        return self.ttl-int(not self.inclusive)


OBS = ("unknown","complete_empty")


def residual(p,obs):
    if obs not in OBS:
        raise ValueError("use unknown for unavailable, late partial or stale lookups")
    # Even after a complete empty read, original at this same tick might be
    # admitted immediately AFTER the read. Never discard that tie world.
    low=max(p.earliest,p.now) if obs=="complete_empty" else p.earliest
    return low,p.latest


def certificate(p,obs):
    e,l=residual(p,obs)
    if e>l:  # No earlier request can have committed or remain in flight.
        lower,upper=p.now,p.deadline-p.delay_max
    else:
        lower=max(p.now,l-p.radius-p.delay_min)
        upper=min(e+p.radius-p.delay_max,p.deadline-p.delay_max)
    return (lower,upper) if lower<=upper else None


def original_knowledge(p,obs):
    """Belief about whether original WILL ever commit, before a proposed replay."""
    e,l=residual(p,obs)
    return "NOT_COMMITTED" if e>l else "UNKNOWN"


def worlds(p,obs):
    # Independently select only worlds consistent with evidence *at this tick*.
    times=(None,*range(p.earliest,p.latest+1))
    if obs=="unknown": return times
    if obs=="complete_empty": return tuple(t for t in times if t is None or t>=p.now)
    raise ValueError(obs)


def effects(p,original,arrival):
    # The two actions have the same payload, revision and ID. Receiver orders
    # admissions, uses a nonrefreshing key record, and refuses after deadline.
    commits=[]
    for t in sorted(v for v in (original,arrival) if v is not None):
        if t>p.deadline: continue
        if commits:
            age=t-commits[-1]
            hit=(age<=p.ttl) if p.inclusive else (age<p.ttl)
            if hit: continue
        commits.append(t)
    return tuple(commits)


def contrary(p,obs,send):
    """Return an explicit feasible hidden history defeating 'exactly one by deadline'."""
    for t in worlds(p,obs):
        for delay in range(p.delay_min,p.delay_max+1):
            log=effects(p,t,send+delay)
            if len(log)!=1:
                return (t,send,delay,log)
    return None


def safe_sends(p,obs):
    return [r for r in range(p.now,p.deadline+1) if contrary(p,obs,r) is None]


def manual(p,obs):
    # Strong hand policy: check both extreme admissions with both extreme retry
    # delays at every candidate send time. No knowledge of the realized world.
    e,l=residual(p,obs)
    for r in range(p.now,p.deadline+1):
        if r+p.delay_max>p.deadline: continue
        if e>l or all(abs((r+d)-c)<=p.radius for d,c in product(
                      (p.delay_min,p.delay_max),(e,l))):
            return r
    return None


def grids():
    # Two deterministic grids. The second one changes time origin,
    # queue width and TTL boundary semantics; not a held-out user dataset.
    for e,l,now,delays,ttl in product((0,),(2,4,7,8),(0,2,4,6,8),
                                      ((0,0),(0,1)),(2,4,6)):
        yield "base", Contract(e,l,now,*delays,ttl,8)
    for e,span,now,delays,ttl,inc in product((1,2),(2,5,8),(1,3,5,7,10),
                                         ((1,2),(0,3),(2,4)),(1,3,5),(False,True)):
        yield "shift",Contract(e,e+span,now,*delays,ttl,12,inc)


def audit():
    totals={}
    for group,p in grids():
        s=totals.setdefault(group,dict(config_observations=0,sends_checked=0,
                  excluded_sends_with_witness=0,feasible=0,immediate_safe=0,
                  blind_now_unsafe=0,safe_only_after_wait=0,manual_disagree=0,
                  certificate_disagree=0,false_original_certainty=0,avoidable_unknown=0,unknown=0,
                  forced_abstentions=0,empty_read_extra_feasible=0))
        base_safe=None
        for obs in OBS:
            s["config_observations"]+=1
            times=safe_sends(p,obs); proof=certificate(p,obs)
            if obs=="unknown":
                base_safe=bool(times)
            elif times and not base_safe:
                s["empty_read_extra_feasible"]+=1
            proposed=[] if proof is None else list(range(proof[0],proof[1]+1))
            s["sends_checked"]+=p.deadline-p.now+1
            s["excluded_sends_with_witness"]+=p.deadline-p.now+1-len(times)
            s["certificate_disagree"]+=int(proposed!=times)
            s["manual_disagree"]+=int(manual(p,obs)!=(times[0] if times else None))
            if times:
                s["feasible"]+=1
                if times[0]==p.now:
                    s["immediate_safe"]+=1
                else:
                    s["safe_only_after_wait"]+=1
            else:
                s["forced_abstentions"]+=1
            s["blind_now_unsafe"]+=int(p.now not in times)
            belief=original_knowledge(p,obs)
            possible={w is not None for w in worlds(p,obs)}
            s["unknown"]+=int(belief=="UNKNOWN")
            s["false_original_certainty"]+=int(
                belief=="NOT_COMMITTED" and True in possible)
            s["avoidable_unknown"]+=int(belief=="UNKNOWN" and possible!={True,False})
    return totals


def misspecification():
    examples=[
      ("retention too optimistic",Contract(0,8,0,0,0,6,8),"unknown",{"ttl":5}),
      ("original admission delayed",Contract(0,5,0,0,0,4,10),"unknown",{"latest":8}),
      ("retry admission delayed",Contract(0,6,4,0,0,4,10),"unknown",{"delay_max":1}),
      ("inclusive assumed at a strict boundary",Contract(0,8,0,0,0,6,8),"unknown",{"inclusive":False}),
    ]
    result={}
    for name,p,obs,changes in examples:
        send=certificate(p,obs)[0]
        bad=contrary(replace(p,**changes),obs,send)
        assert bad is not None
        result[name]=dict(send=send,original=bad[0],delay=bad[2],effects=bad[3])
    # In fact original may already have committed at 0. Reporting a stale empty
    # (beyond complete history) as authoritative falsely recommends a fresh send.
    p=Contract(0,4,7,0,0,6,8)
    false_proof=certificate(p,"complete_empty")
    bad=contrary(p,"unknown",false_proof[0])
    assert certificate(p,"unknown") is None and bad
    result["expired history mislabeled complete"]=dict(send=bad[1],original=bad[0],delay=bad[2],effects=bad[3])
    return result


if __name__=="__main__":
    print(json.dumps(dict(audit=audit(),outside_contract=misspecification()),indent=2))