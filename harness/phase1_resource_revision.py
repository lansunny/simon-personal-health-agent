"""Isolated Phase 1 local reservation lifecycle; no alarms, workers, or external effects."""
import argparse
from dataclasses import asdict, replace
import hashlib
import json
import os
from pathlib import Path

from handoff import db
from phase1_dynamic_admission import Case, Issue, decide, job, validate
from phase1_kernel import encode

PROTOCOL = "simon.phase1.resource_revision.v1"
DIRECTORY = "simon_phase1_resource_revision_v1"
SCOPE = "local-research-only"
OBS = "fixture-declared-v1"
CRASH = 74


def digest(txt):
    return hashlib.sha256(txt.encode("utf-8")).hexdigest()


def bounded_id(x):
    return isinstance(x, str) and 0 < len(x) <= 80


def clock(x):
    return type(x) is int and 0 <= x <= 120


def binding(kind, at, args):
    if (kind not in ("resource_admit", "resource_activate") or not clock(at)
            or not isinstance(args, dict) or not bounded_id(args.get("observation_id"))):
        raise ValueError("unsupported local event")
    if kind == "resource_admit":
        if set(args) != {"job", "base_rev", "observation_id"} or type(args["base_rev"]) is not int or args["base_rev"] < 0:
            raise ValueError("invalid resource_admit")
        try:
            j = Issue(**args["job"])
        except (TypeError, ValueError) as exc:
            raise ValueError("invalid job") from exc
        if j.delay or j.reserve or any(v % 5 for v in (j.deadline, j.review, j.execution)):
            raise ValueError("unsupported resource duration")
        args = {**args, "job": asdict(j)}
    elif (set(args) != {"candidate_rev", "observation_id"}
          or type(args["candidate_rev"]) is not int or args["candidate_rev"] < 1):
        raise ValueError("invalid resource_activate")
    payload = encode(args)
    return payload, digest(encode({"protocol": PROTOCOL, "scope": SCOPE, "kind": kind, "at": at, "args": args}))


def declared_jobs():
    return (job("A",9,"q","shared",3,2), job("B",9,"b","b",1,1),
            job("C",6,"q","shared",1,2), job("D",10,"d","d",1,1))


def initial():
    a,b,*_ = declared_jobs()
    return {"jobs":[asdict(a),asdict(b)], "starts":[[0,5],[0,2]], "releases":[0,0], "lead":2}


def fixture_lanes():
    return encode({j.key:[j.review_resource,j.executor_resource] for j in declared_jobs()})


def tuple_starts(rows):
    return tuple(tuple(p) for p in rows)


def _stop(eid, point, fail):
    if fail == (eid, point):
        os._exit(CRASH)


class Ledger:
    def __init__(self, base, *, seed=False):
        self.root = Path(base) / DIRECTORY
        self.controller = self.root / "controller.db"
        self.sink = self.root / "receiver.db"
        if not seed:
            if not self.controller.is_file() or not self.sink.is_file():
                raise ValueError("resource ledger not initialized")
            return
        self.root.mkdir(parents=True, exist_ok=True)
        with db(self.controller, 5) as c:
            c.executescript("""
            CREATE TABLE IF NOT EXISTS inbox (
                seq INTEGER PRIMARY KEY, eid TEXT UNIQUE NOT NULL,
                kind TEXT NOT NULL, at INTEGER NOT NULL, payload TEXT NOT NULL,
                request_hash TEXT NOT NULL, outcome TEXT);
            """)
        with db(self.sink, 5) as c:
            c.executescript("""
            CREATE TABLE IF NOT EXISTS resource_plan_head (
                scope TEXT PRIMARY KEY, active_rev INTEGER NOT NULL,
                plan_hash TEXT NOT NULL, canonical_plan TEXT NOT NULL);
            CREATE TABLE IF NOT EXISTS resource_lane_observations (
                scope TEXT NOT NULL, id TEXT NOT NULL, valid_from INTEGER NOT NULL,
                valid_through INTEGER NOT NULL, canonical_lanes TEXT NOT NULL, PRIMARY KEY(scope,id));
            CREATE TABLE IF NOT EXISTS resource_plan_events (
                scope TEXT NOT NULL, eid TEXT NOT NULL, kind TEXT NOT NULL, at INTEGER NOT NULL,
                request_hash TEXT NOT NULL, base_rev INTEGER, candidate_rev INTEGER,
                plan_hash TEXT, canonical_plan TEXT, outcome TEXT NOT NULL, PRIMARY KEY(scope,eid));
            CREATE UNIQUE INDEX IF NOT EXISTS resource_accepted_candidate ON
                resource_plan_events(scope,candidate_rev)
                WHERE canonical_plan IS NOT NULL;
            """)
            p=encode(initial())
            c.execute("INSERT OR IGNORE INTO resource_plan_head VALUES(?,0,?,?)",(SCOPE,digest(p),p))
            c.execute("INSERT OR IGNORE INTO resource_lane_observations VALUES(?,?,0,120,?)",
                      (SCOPE,OBS,fixture_lanes()))

    def post(self,eid,kind,at,args):
        if not bounded_id(eid):
            raise ValueError("invalid event id")
        payload,key=binding(kind,at,args)
        with db(self.controller,5) as c:
            c.execute("BEGIN IMMEDIATE")
            old=c.execute("SELECT seq,kind,at,payload,request_hash FROM inbox WHERE eid=?",(eid,)).fetchone()
            if old:
                if old[1:] != (kind,at,payload,key):
                    raise ValueError("event id has a different canonical payload")
                return old[0]
            if at < c.execute("SELECT COALESCE(MAX(at),0) FROM inbox").fetchone()[0]:
                raise ValueError("virtual clock rollback")
            return c.execute("INSERT INTO inbox(eid,kind,at,payload,request_hash) VALUES(?,?,?,?,?)",
                             (eid,kind,at,payload,key)).lastrowid

    @staticmethod
    def _head(c):
        rev,h,p=c.execute("SELECT active_rev,plan_hash,canonical_plan FROM resource_plan_head WHERE scope=?",
                          (SCOPE,)).fetchone()
        if digest(p)!=h:
            raise RuntimeError("active plan integrity failure")
        return rev,h,json.loads(p)

    @staticmethod
    def _observation(c,id_,jobs,at):
        row=c.execute("SELECT valid_from,valid_through,canonical_lanes FROM resource_lane_observations WHERE scope=? AND id=?",
                      (SCOPE,id_)).fetchone()
        if row is None or not row[0]<=at<=row[1]:
            return None
        lanes=json.loads(row[2])
        if any(lanes.get(j.key)!=[j.review_resource,j.executor_resource] for j in jobs):
            return None
        return digest(encode(list(row)))

    def _receive(self,event,fail=None):
        seq,eid,kind,at,payload,key=event
        args=json.loads(payload)
        if binding(kind,at,args)!=(payload,key):
            raise RuntimeError("invalid durable inbox binding")
        _stop(eid,"before_receipt",fail)
        with db(self.sink,5) as c:
            c.execute("BEGIN IMMEDIATE")
            existing=c.execute("SELECT kind,at,request_hash,outcome FROM resource_plan_events WHERE scope=? AND eid=?",
                               (SCOPE,eid)).fetchone()
            if existing:
                if existing[:3]!=(kind,at,key):
                    raise ValueError("receiver event id has a different canonical payload")
                return existing[3]
            head,h,active=self._head(c)
            plan=None
            base=None
            rev=None
            phash=None
            if kind=="resource_admit":
                base=args["base_rev"]
                jobs=tuple(Issue(**j) for j in active["jobs"])+(Issue(**args["job"]),)
                proof=self._observation(c,args["observation_id"],jobs,at)
                if base!=head:
                    status="stale_base"
                elif proof is None:
                    status="unverified"
                else:
                    seed=Case(jobs,tuple(active["releases"])+(at,),tuple_starts(active["starts"]),at,active["lead"])
                    status,witness=decide(seed,confirmed_lane_map=True)
                    if witness is not None:
                        status="candidate_accepted"
                        rev=seq
                        candidate={"jobs":[asdict(j) for j in jobs], "starts":witness,
                                   "releases":seed.releases,"lead":seed.lead,"accepted_at":at,
                                   "base_rev":head, "base_hash":h,
                                   "observation_id":args["observation_id"], "observation_hash":proof}
                        plan=encode(candidate); phash=digest(plan)
            else:
                rev=args["candidate_rev"]
                p=c.execute("""SELECT base_rev,plan_hash,canonical_plan FROM resource_plan_events
                               WHERE scope=? AND candidate_rev=? AND canonical_plan IS NOT NULL""",(SCOPE,rev)).fetchone()
                if p is None:
                    status="unknown_candidate"
                else:
                    base,phash,payload_plan=p
                    if digest(payload_plan)!=phash:
                        raise RuntimeError("candidate plan integrity failure")
                    candidate=json.loads(payload_plan)
                    jobs=tuple(Issue(**j) for j in candidate["jobs"])
                    proof=self._observation(c,args["observation_id"],jobs,at)
                    if base!=head or candidate["base_hash"]!=h:
                        status="stale_base"
                    elif (args["observation_id"]!=candidate["observation_id"] or proof is None
                          or proof!=candidate["observation_hash"]):
                        status="unverified"
                    elif at<candidate["accepted_at"]:
                        status="unverified"
                    else:
                        starts=tuple_starts(candidate["starts"])
                        old=tuple_starts(active["starts"])
                        snapshot=Case(jobs,tuple(candidate["releases"]),old,at,active["lead"])
                        if any(t<=at+snapshot.lead and starts[i][j]!=t
                               for i,pair in enumerate(old) for j,t in enumerate(pair)):
                            status="activation_lock_conflict"
                        elif any(t<at for i,pair in enumerate(starts) for j,t in enumerate(pair)
                                 if i>=len(old) or old[i][j]>at+snapshot.lead):
                            status="activation_window_passed"
                        elif not validate(snapshot,starts):
                            status="unverified"
                        else:
                            q=c.execute("""UPDATE resource_plan_head SET active_rev=?,plan_hash=?,canonical_plan=?
                                            WHERE scope=? AND active_rev=? AND plan_hash=?""",
                                        (rev,phash,payload_plan,SCOPE,base,h))
                            if q.rowcount!=1:
                                raise RuntimeError("unexpected CAS miss under receiver write lock")
                            status="activated"
            out=encode({"eid":eid,"kind":kind,"at":at,"status":status,
                        "base_rev":base,"candidate_rev":rev,"plan_hash":phash,
                        "active_rev_at_receipt": rev if status=="activated" else head})
            c.execute("INSERT INTO resource_plan_events VALUES(?,?,?,?,?,?,?,?,?,?)",
                      (SCOPE,eid,kind,at,key,base,rev,phash,plan,out))
            _stop(eid,"before_commit",fail)
        _stop(eid,"after_commit",fail)
        return out

    def drain(self, *, fail=None):
        with db(self.controller,5) as c:
            c.execute("BEGIN IMMEDIATE")
            event=c.execute("""SELECT seq,eid,kind,at,payload,request_hash FROM inbox
                               WHERE outcome IS NULL ORDER BY seq LIMIT 1""").fetchone()
            if event is None:
                return False
            out=self._receive(event,fail)
            c.execute("UPDATE inbox SET outcome=? WHERE seq=?",(out,event[0]))
        return True

    def inspect(self):
        with db(self.controller,5) as c:
            pending=[eid for eid, in c.execute("SELECT eid FROM inbox WHERE outcome IS NULL ORDER BY seq")]
        with db(self.sink,5) as c:
            c.execute("BEGIN")
            rev,h,plan=self._head(c)
            receipts=[json.loads(out) for out, in c.execute(
                "SELECT outcome FROM resource_plan_events WHERE scope=? ORDER BY rowid",(SCOPE,))]
        return {"protocol":PROTOCOL,"scope":SCOPE,"active_plan_rev":rev,"active_plan_hash":h,
                "active_starts":{j["key"]:p for j,p in zip(plan["jobs"],plan["starts"],strict=True)},
                "durable_resource_receipts":receipts,"pending_projection":pending,
                "physical_actions":0}


def main():
    parser=argparse.ArgumentParser(description=__doc__)
    parser.add_argument("op",choices=("init","drain","status"))
    parser.add_argument("--state",type=Path,required=True)
    parser.add_argument("--fail-eid")
    parser.add_argument("--fail-point",choices=("before_receipt","before_commit","after_commit"))
    args=parser.parse_args()
    q=Ledger(args.state,seed=args.op=="init")
    if args.op=="drain":
        while q.drain(fail=(args.fail_eid,args.fail_point)): pass
    print(encode(q.inspect()))


if __name__=="__main__":
    main()
