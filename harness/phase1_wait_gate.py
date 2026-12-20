"""Advisory only: resource ledger projection -> cross-layer one-command WAIT decision."""
from dataclasses import asdict, dataclass, replace
from hashlib import sha256
import json
from tempfile import TemporaryDirectory

from cross_layer_wait import Case, joined, sample
from handoff_cert import Contract
from phase1_resource_revision import Ledger, OBS, PROTOCOL, SCOPE, declared_jobs


@dataclass(frozen=True)
class Action:
    logical_id: str
    job: str
    stage: str  # review or execution


@dataclass(frozen=True)
class Epoch:
    action: Action
    rev: int
    plan_hash: str
    now: int
    generation: int  # authoritative action-specific evidence generation


@dataclass(frozen=True)
class Evidence:
    epoch: Epoch
    contract: Contract
    obs: str
    slots: frozenset[int]  # complete (possibly empty) set, not a sampled prefix
    complete: bool


@dataclass(frozen=True)
class Decision:
    status: str
    reason: str
    tick: int
    witness: int | None = None
    token: str | None = None
    previous_wait_invalidated: bool = False


def check(snapshot, action, tick, generation, evidence, previous=None):
    """Recompute at EVERY decision. Trusted inputs are a current local snapshot, clock,
    generation and action. Missing or stale evidence is NOT evidence of impossibility.
    A digest binds contents for comparison; it is not authentication or a send permit.
    """
    def finish(status, reason, witness=None, token=None):
        lost = bool(previous and previous.status == "WAIT" and
                    (status != "WAIT" or previous.token != token or previous.witness != witness))
        return Decision(status, reason, tick, witness, token, lost)

    def integer(v):
        return type(v) is int and v >= 0

    if (not integer(tick) or not integer(generation) or not isinstance(action, Action)
            or any(not isinstance(s,str) or not s for s in (action.logical_id,action.job,action.stage))
            or action.stage not in ("review","execution")):
        return finish("UNKNOWN", "invalid_request")
    if previous and tick < previous.tick:
        return finish("UNKNOWN", "clock_rollback")
    if not isinstance(snapshot,dict) or snapshot.get("protocol") != PROTOCOL or snapshot.get("scope") != SCOPE:
        return finish("UNKNOWN","missing_active_head")
    rev, phash = snapshot.get("active_plan_rev"), snapshot.get("active_plan_hash")
    if not integer(rev) or not isinstance(phash,str) or len(phash) != 64:
        return finish("UNKNOWN","missing_active_head")
    rows=snapshot.get("active_starts")
    starts=rows.get(action.job) if isinstance(rows,dict) else None
    if not isinstance(starts,(list,tuple)) or len(starts)!=2 or not all(integer(s) for s in starts):
        return finish("UNKNOWN","no_active_stage")
    stage_start=starts[int(action.stage=="execution")]
    epoch=Epoch(action,rev,phash,tick,generation)
    if (not isinstance(evidence,Evidence) or not isinstance(evidence.epoch,Epoch)
            or not all(integer(n) for n in (evidence.epoch.rev,evidence.epoch.now,evidence.epoch.generation))
            or evidence.epoch != epoch):
        return finish("UNKNOWN","missing_or_mismatched_evidence")
    p=evidence.contract
    if (evidence.complete is not True or not isinstance(p,Contract) or p.now!=tick
            or type(p.inclusive) is not bool or type(evidence.slots) is not frozenset):
        return finish("UNKNOWN","partial_or_stale_contract")
    try:
        case=Case(p,min(stage_start,p.deadline),evidence.slots,evidence.obs)
        allowed=joined(case)
    except (ValueError, TypeError):
        return finish("UNKNOWN","invalid_bounds_or_evidence")
    # Stage start is from the active head, NEVER the candidate receipt. One tick
    # is one five-minute slot throughout this fixture (not actual wall-clock time).
    body=dict(epoch=asdict(epoch),stage_start=stage_start,contract=asdict(p),
              obs=evidence.obs,slots=sorted(evidence.slots),complete=True)
    token=sha256(json.dumps(body,sort_keys=True,separators=(",",":")).encode()).hexdigest()
    future=sorted(s for s in allowed if s>tick)
    if future:
        return finish("WAIT","future_common_slot",future[0],token)
    if tick in allowed:
        return finish("NOW_ONLY","no_future_slot",tick,token)
    return finish("NO_ROBUST_SLOT","empty_joint_under_declared_contract",None,token)


def demo():
    a=Action("notice-B-v1","B","execution")
    with TemporaryDirectory() as tmp:
        ledger=Ledger(tmp,seed=True)
        snap=ledger.inspect()
        epoch=Epoch(a,snap["active_plan_rev"],snap["active_plan_hash"],1,0)
        e=Evidence(epoch,sample().contract,"unknown",frozenset({1,3}),True)
        rows={}
        def record(label,decision):
            rows[label]=asdict(decision)
            return decision
        def observe(s,t,g,x,old=None):
            return check(s,a,t,g,x,old)
        record("pairwise_trap",observe(snap,1,0,e))
        e=replace(e,epoch=replace(epoch,generation=1),slots=e.slots|{2})
        first=record("add_common_t2",observe(snap,1,1,e))
        record("updated_evidence_missing",observe(snap,1,2,e,first))
        record("fresh_t2_removed",observe(snap,1,2,replace(e,epoch=replace(epoch,generation=2),
                                                          slots=frozenset({1,3})),first))
        j=next(j for j in declared_jobs() if j.key=="C")
        r=ledger.post("proposal","resource_admit",1,dict(job=asdict(j),base_rev=0,observation_id=OBS))
        ledger.drain()
        record("staged_not_active",observe(ledger.inspect(),1,1,e,first))
        record("new_tick_stale_read",observe(ledger.inspect(),2,1,e,first))
        fresh=replace(e,epoch=replace(e.epoch,now=2),contract=replace(e.contract,now=2))
        record("new_tick_fresh_now_only",observe(ledger.inspect(),2,1,fresh,first))
        ledger.post("activate","resource_activate",2,dict(candidate_rev=r,observation_id=OBS))
        ledger.drain()
        after=ledger.inspect()
        record("active_rev_changed_old_evidence",observe(after,2,1,fresh,first))
        new=replace(fresh,epoch=replace(fresh.epoch,rev=after["active_plan_rev"],plan_hash=after["active_plan_hash"]))
        record("rebound_active_rev",observe(after,2,1,new,first))
        return {"scope":"offline advisory replay only","rows":rows,"physical_actions":after["physical_actions"]}


if __name__=="__main__":
    print(json.dumps(demo(),indent=2))
