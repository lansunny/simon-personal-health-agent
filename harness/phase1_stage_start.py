"""Isolated virtual stage receipts. No workers, timers, real-resource locks, or outward I/O."""
import json
from pathlib import Path

from handoff import db
from phase1_dynamic_admission import Issue, T
from phase1_kernel import encode
from phase1_resource_revision import Ledger, SCOPE, OBS, _stop, bounded_id, clock, digest

STAGE = "record_simulated_stage_start"
PROTO = "simon.phase1.simulated_stage_start.v1"


def bound(at, args):
    fields = {"task", "stage", "rev", "plan_hash", "observation_id"}
    if (not clock(at) or not isinstance(args, dict) or set(args) != fields
        or not bounded_id(args["task"]) or args["stage"] not in ("review", "execute")
        or type(args["rev"]) is not int or args["rev"] < 0
        or not bounded_id(args["observation_id"]) or not isinstance(args["plan_hash"], str)
        or len(args["plan_hash"]) != 64 or any(c not in "0123456789abcdef" for c in args["plan_hash"])):
        raise ValueError("invalid virtual start evidence request")
    return encode(args), digest(encode([PROTO, SCOPE, STAGE, at, args]))


class StageLedger(Ledger):
    def __init__(self, base, *, seed=False):
        # Keep the new triggers and tables outside the original experiment's state.
        super().__init__(Path(base) / "stage_start_v1", seed=seed)
        if seed:
            with db(self.sink, 5) as c:
                c.executescript("""
                CREATE TABLE IF NOT EXISTS sim_start_receipts(
                    scope TEXT NOT NULL, eid TEXT NOT NULL, at INTEGER NOT NULL, req_hash TEXT NOT NULL,
                    outcome TEXT NOT NULL, PRIMARY KEY(scope,eid));
                CREATE TABLE IF NOT EXISTS sim_started(
                    scope TEXT NOT NULL, task TEXT NOT NULL, stage TEXT NOT NULL,
                    eid TEXT NOT NULL, rev INTEGER NOT NULL, plan_hash TEXT NOT NULL,
                    lane TEXT NOT NULL, start INTEGER NOT NULL, end INTEGER NOT NULL CHECK(end>start),
                    PRIMARY KEY(scope,task,stage), UNIQUE(scope,eid));
                CREATE TRIGGER IF NOT EXISTS sim_guard_resource BEFORE INSERT ON resource_plan_events
                BEGIN
                  SELECT RAISE(ABORT,'resource id reused or receiver clock rollback')
                  WHERE EXISTS(SELECT 1 FROM sim_start_receipts WHERE scope=NEW.scope AND eid=NEW.eid)
                     OR NEW.at < COALESCE((SELECT MAX(at) FROM sim_start_receipts WHERE scope=NEW.scope),0)
                     OR NEW.at < COALESCE((SELECT MAX(at) FROM resource_plan_events WHERE scope=NEW.scope),0);
                END;
                """)

    def post(self, eid, kind, at, args):
        if kind != STAGE:
            return super().post(eid, kind, at, args)
        if not bounded_id(eid):
            raise ValueError("invalid event id")
        p, h = bound(at, args)
        with db(self.controller, 5) as c:
            c.execute("BEGIN IMMEDIATE")
            old = c.execute("SELECT seq,kind,at,payload,request_hash FROM inbox WHERE eid=?", (eid,)).fetchone()
            if old:
                if old[1:] != (kind, at, p, h):
                    raise ValueError("id bound to different request")
                return old[0]
            if at < c.execute("SELECT COALESCE(MAX(at),0) FROM inbox").fetchone()[0]:
                raise ValueError("virtual clock rollback")
            return c.execute("INSERT INTO inbox(eid,kind,at,payload,request_hash) VALUES(?,?,?,?,?)",
                             (eid, kind, at, p, h)).lastrowid

    def request(self, eid, at, task, stage, *, head=None, observation=OBS):
        if head is None:
            with db(self.sink, 5) as c:
                head = self._head(c)[:2]
        return self.post(eid, STAGE, at, dict(task=task, stage=stage, rev=head[0],
                         plan_hash=head[1], observation_id=observation))

    def _receive(self, event, fail=None):
        _, eid, kind, at, p, h = event
        if kind != STAGE:
            return super()._receive(event, fail)
        a = json.loads(p)
        if bound(at, a) != (p, h):
            raise RuntimeError("start request integrity failure")
        _stop(eid, "before_receipt", fail)
        with db(self.sink, 5) as c:
            c.execute("BEGIN IMMEDIATE")
            old = c.execute("SELECT at,req_hash,outcome FROM sim_start_receipts WHERE scope=? AND eid=?",
                            (SCOPE, eid)).fetchone()
            if old:
                if old[:2] != (at, h):
                    raise ValueError("receiver binding mismatch")
                return old[2]
            conflict = c.execute("SELECT 1 FROM resource_plan_events WHERE scope=? AND eid=?", (SCOPE,eid)).fetchone()
            latest = c.execute("""SELECT MAX(at) FROM (SELECT at FROM sim_start_receipts WHERE scope=?
                                   UNION ALL SELECT at FROM resource_plan_events WHERE scope=?)""",
                               (SCOPE,SCOPE)).fetchone()[0]
            if conflict or (latest is not None and at < latest):
                raise ValueError("receiver id conflict or clock rollback")
            rev, ph, plan = self._head(c)
            status, first = self._decide(c, eid, at, a, rev, ph, plan)
            out = encode(dict(eid=eid, status=status, at=at, task=a["task"], stage=a["stage"],
                              active_rev_at_receipt=rev, active_hash_at_receipt=ph, first_start_eid=first))
            c.execute("INSERT INTO sim_start_receipts VALUES(?,?,?,?,?)", (SCOPE,eid,at,h,out))
            _stop(eid, "before_commit", fail)
        _stop(eid, "after_commit", fail)
        return out

    def _decide(self, c, eid, at, a, rev, ph, plan):
        task, stage = a["task"], a["stage"]
        if (a["rev"], a["plan_hash"]) != (rev, ph):
            return "stale_head", None
        jobs = [Issue(**j) for j in plan["jobs"]]
        keys = [j.key for j in jobs]
        if len(keys) != len(set(keys)) or len(plan["starts"]) != len(keys):
            return "ambiguous_plan", None
        if task not in keys:
            return "unknown_task", None
        obs = a["observation_id"]
        proof = self._observation(c, obs, jobs, at)
        if (proof is None or obs != plan.get("observation_id", OBS)
                or ("observation_hash" in plan and proof != plan["observation_hash"])):
            return "unverified_lane", None
        prior = c.execute("SELECT eid FROM sim_started WHERE scope=? AND task=? AND stage=?",
                          (SCOPE, task, stage)).fetchone()
        if prior:
            return "already_simulated", prior[0]
        idx = keys.index(task)
        j = jobs[idx]
        review = stage == "review"
        lane = j.review_resource if review else j.executor_resource
        start = plan["starts"][idx][0 if review else 1]
        duration = j.review if review else j.execution
        if duration % T or not duration:
            return "invalid_duration", None
        if at != start:
            return "not_scheduled_now", None
        end = at + duration // T
        if not review and not c.execute("""SELECT 1 FROM sim_started WHERE scope=? AND task=?
                     AND stage='review' AND end<=?""",(SCOPE,task,at)).fetchone():
            return "no_elapsed_simulated_review", None
        if c.execute("SELECT 1 FROM sim_started WHERE scope=? AND lane=? AND start<? AND end>?",
                     (SCOPE,lane,end,at)).fetchone():
            return "occupied_simulated_lane", None
        c.execute("INSERT INTO sim_started VALUES(?,?,?,?,?,?,?,?,?)",
                  (SCOPE,task,stage,eid,rev,ph,lane,at,end))
        return "simulated_start_recorded", eid

    def evidence(self):
        with db(self.sink, 5) as c:
            c.execute("BEGIN")
            starts = list(c.execute("SELECT task,stage,eid,rev,lane,start,end FROM sim_started WHERE scope=? ORDER BY rowid",(SCOPE,)))
            records = [json.loads(x[0]) for x in c.execute("SELECT outcome FROM sim_start_receipts WHERE scope=? ORDER BY rowid",(SCOPE,))]
        return starts, records
