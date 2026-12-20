"""Bounded proposal verification + recoverable, versioned local dispatch."""
from dataclasses import dataclass
from typing import Protocol
from guard import Advice, guard
from handoff import Alarm, Pair, check_reminder, db, effects, publish_reminder
from handoff_scope import uncovered
from portfolio import CORNER, simulate


class Tool(Protocol):
    def issue(self, answer: str) -> str: ...
    def repair(self, answer: str) -> str: ...


@dataclass(frozen=True)
class Decision:
    value: str
    reason: str
    source: str


def verify(tool: Tool, proposal, retry=None, fallback=True):
    """Optional one model retry. Never accept a correction without checking it."""
    reason = tool.issue(proposal)
    if not reason:
        return Decision(proposal,"","initial")
    if retry is not None:
        proposal = retry(proposal,reason)
        reason = tool.issue(proposal)
        if not reason:
            return Decision(proposal,"","retry")
    if fallback:
        repaired = tool.repair(proposal)
        if repaired and not tool.issue(repaired):
            return Decision(repaired,reason,"solver")
    return Decision("",reason,"abstain")


@dataclass(frozen=True)
class Schedule:
    alarm: Alarm
    status: str
    exact: bool
    blockers: tuple
    advice: Advice
    common_failures: tuple


def schedule(pair: Pair, job, rev, case, now, budget=64, previous=None,
             scope="one_worker_or_timer"):
    """Use on split worker stores. Creates a simulated request for attention only."""
    if pair.mode != "guarded" or pair.files.get("A")==pair.files.get("B") or len(pair.roles)!=2:
        raise ValueError("requires guarded reception and separate worker stores")
    decision=guard(case,now,budget)
    at=decision.alert_at
    if at>now and (decision.witness is None or simulate(case,decision.witness,at,CORNER)[0]):
        raise ValueError("unverified wait")
    alarm=Alarm(job,rev,at,at)
    # Preflight avoids reserving timers for an already invalid request. Only
    # the transaction after registration has authority to activate a revision.
    with db(pair.sink) as c:
        check_reminder(c, alarm, previous)
    acks=pair.arm(alarm)
    gaps=tuple(sorted(uncovered("split",alarm,acks,scope)))
    status=decision.status
    if gaps and at>now:
        # No active version has changed yet. Invalidate the unactivated future timer.
        alarm=Alarm(job,rev+1,now,now)
        acks=pair.arm(alarm)
        status="uncovered"
    common=tuple(sorted(uncovered("split",alarm,acks,"all")))
    publish_reminder(pair.sink,alarm,previous)
    return Schedule(alarm,status,decision.exact and status!="uncovered",gaps,decision,common)


def trace(pair, job):
    return effects(pair.sink,job)
