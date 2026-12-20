"""Phase 0.7. Pure virtual decisions. No network, models, private input or real effects."""
from dataclasses import dataclass

STEP, DEADLINE, PREP, COMMIT, RESPONSE = 5, 60, 15, 5, 10
LAST_SEND = DEADLINE - COMMIT
LAST_PREP = LAST_SEND - PREP
GENERIC = "有一项状态需要核对，请打开本地应用查看。"
STATES = ("approved", "pending", "revoked", "replaced", "done")
CLOSED = ("revoked", "replaced", "done")
# Independent permission for a public template, permission for a generic alert,
# and availability of the notification route. No implicit grant across scopes.
PROFILES = {"both": (True,True,True), "notice": (False,True,True),
            "draft": (True,False,True), "none": (False,False,True),
            "offline": (True,True,False)}


@dataclass(frozen=True)
class Case:
    truth: str
    authority_at: int
    service_at: int
    reaction: int | None
    profile: str

    def __post_init__(self):
        if self.truth not in STATES or self.profile not in PROFILES:
            raise ValueError("unknown world")
        for x in (self.authority_at, self.service_at, self.reaction):
            if x is not None and (x<0 or x%STEP):
                raise ValueError("requires nonnegative grid times")
        if self.reaction == 0:
            raise ValueError("response takes at least one tick")


@dataclass(frozen=True)
class Rule:
    prep_at: int | None
    notice_at: int | None  # None means no reminder during authority outage
    scale_notice: bool = False


RULES = {
    "freeze": Rule(None,None),
    "notice": Rule(None, LAST_PREP-RESPONSE),
    "eager": Rule(0,0),
    "fixed30": Rule(LAST_PREP,LAST_PREP-RESPONSE),
    "staged": Rule(LAST_PREP,LAST_SEND-RESPONSE,True),
    "staged20": Rule(LAST_PREP,LAST_SEND-20,True),
}


@dataclass(frozen=True)
class View:
    now: int
    status: str
    service: bool
    local_permit: bool
    alert_permit: bool
    ready_at: int | None
    notified: bool


def decide(v, rule):
    """Return only actions permitted by the visible snapshot. No future input."""
    if v.status not in ("approved","pending","unknown") or v.now>LAST_SEND:
        return ()
    actions = []
    if v.ready_at is None and v.now<=LAST_PREP:
        if v.status=="approved" or (v.local_permit and rule.prep_at is not None
                                    and v.now>=rule.prep_at):
            actions.append("prepare")
    if v.status=="approved" and v.service and v.ready_at is not None and v.ready_at<=v.now:
        return ("request_commit",)
    unable = v.ready_at is None and v.now>LAST_PREP
    if v.alert_permit and not v.notified and (v.status!="approved" or not v.service or unable):
        at = rule.notice_at
        if at is None:
            if v.status!="unknown":
                actions.append("notice")
        else:
            if rule.scale_notice and not v.local_permit and v.ready_at is None:
                at -= PREP
            if v.now >= at:
                actions.append("notice")
    return tuple(actions)


def run(case, rule, trace=None, *, veto_at=None):
    """A signed response can be observed only after the authority returns.
    The service reports readiness, but no grant. Final validation occurs at effect time.
    """
    local, notice_grant, online = PROFILES[case.profile]
    alarm = started = signed = committed = purged = None
    delivered = None
    speculative = denied = 0
    for t in range(0, LAST_SEND+1, STEP):
        if delivered is not None and case.reaction is not None and delivered+case.reaction==t:
            if case.truth=="pending":
                signed = t
        status = "unknown" if t < case.authority_at else case.truth
        if status=="pending" and signed is not None:
            status="approved"
        if veto_at is not None and t>=veto_at:
            # A separately delivered, version-bound stop can only shrink permissions.
            status = "revoked"
        v = View(t,status,t>=case.service_at,local,notice_grant,
                 None if started is None else started+PREP, alarm is not None)
        actions = decide(v,rule)
        if trace is not None:
            trace.append((t,status,actions))
        if status in CLOSED:
            purged = t if started is not None else None
            break
        if "prepare" in actions:
            started = t
            speculative = int(status!="approved")
            assert local or not speculative
        if "notice" in actions:
            assert notice_grant
            alarm = t
            if online:
                delivered = t
        if "request_commit" in actions:
            # The small clock model has monotone restoration and stable post-read state.
            # Mid-write revocation and unknown outcomes are injected separately.
            authorized = case.truth=="approved" or (case.truth=="pending" and signed is not None)
            if not authorized or t<case.authority_at or t<case.service_at:
                denied += 1
                break
            committed = t+COMMIT
            break
    if started is not None and purged is None:
        purged = committed or DEADLINE
    active = case.truth in ("pending","approved")
    return dict(prepared=started, notified=alarm, delivered=delivered, signed=signed,
                committed=committed, purged=purged, speculative=speculative,
                prepared_unused=int(started is not None and committed is None),
                held_minutes=0 if started is None else purged-started,
                blocked_attempts=denied, completed=int(committed is not None),
                missed=int(active and committed is None),
                stale_notice=int(delivered is not None and not active),
                no_notice=int(case.truth=="pending" and delivered is None),
                notice_failed=int(alarm is not None and delivered is None),
                message=GENERIC if delivered is not None else "")


def feasible(case):
    """Existence of a safe on-time schedule under the case assumptions.
    Optimistic reference knows response time. No action can beat preparation at 0
    with a permit, or the first verified grant without one.
    """
    local, notice, reachable = PROFILES[case.profile]
    if case.truth in CLOSED:
        return False
    approval = case.authority_at
    if case.truth=="pending":
        if not notice or not reachable or case.reaction is None:
            return False
        approval = max(approval,case.reaction)
    ready = PREP if local else approval+PREP
    return max(approval,ready,case.service_at)+COMMIT <= DEADLINE
