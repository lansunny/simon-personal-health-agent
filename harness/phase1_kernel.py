"""Phase 1 local kernel slice: durable input -> guarded replan -> simulated reminder.

One case, one trusted scenario producer, virtual minutes, two local timer workers.
Deliberately no network, model calls, calendar writes, or external notification tools.
"""
import argparse
import json
import os
from pathlib import Path
import sqlite3
from tempfile import TemporaryDirectory

from guard import guard
from handoff import Alarm, Pair, db, effects, publish
from harness import schedule
from portfolio_replay import case_at

JOB = "phase1-portfolio"
VERSION = "simon.phase1.local.v1"
# Registry (capability -> event) is closed: payloads can never name a Python callable.
TOOLS = {"observe": "read.synthetic_calendar", "tick": "advance.virtual_clock",
         "cancel": "cancel.local_reminder"}
DEMO = (("start", "observe", 0, {"busy": [], "budget": 64}),
        ("meeting", "observe", 10, {"busy": [[55, 115]], "budget": 64}),
        ("early", "tick", 25, {}), ("old", "tick", 40, {}))


def encode(data):
    return json.dumps(data, ensure_ascii=True, sort_keys=True, separators=(",", ":"))


def checked(eid, tool, at, args):
    if tool not in TOOLS:
        raise PermissionError("unregistered tool (only local simulation is allowed)")
    if not isinstance(eid, str) or not eid or len(eid) > 160:
        raise ValueError("invalid event id")
    if type(at) is not int or not 0 <= at <= 1440 or not isinstance(args, dict):
        raise ValueError("invalid clock or arguments")
    if tool != "observe":
        if args:
            raise ValueError("unexpected arguments")
        return {}
    if set(args) != {"busy", "budget"} or type(args["budget"]) is not int or not 0 <= args["budget"] <= 1024:
        raise ValueError("invalid observation or search budget")
    busy = args["busy"]
    if not isinstance(busy, (tuple, list)) or len(busy) > 32:
        raise ValueError("invalid busy windows")
    for w in busy:
        if (not isinstance(w, (tuple, list)) or len(w) != 2 or
                any(type(i) is not int for i in w) or not 0 <= w[0] < w[1] <= 1440):
            raise ValueError("invalid busy window")
    # Overlap/touching windows are the same observation as their sorted union.
    merged = []
    for start, end in sorted(busy):
        if merged and start <= merged[-1][1]:
            merged[-1][1] = max(merged[-1][1], end)
        else:
            merged.append([start, end])
    return {"busy": merged, "budget": args["budget"]}


class Kernel:
    def __init__(self, base, *, allow_notice=None):
        self.root = Path(base) / "simon_phase1_local_v1"
        self.root.mkdir(parents=True, exist_ok=True)
        self.file = self.root / "controller.db"
        with db(self.file, 5) as c:
            c.executescript("""
                CREATE TABLE IF NOT EXISTS config (id INTEGER PRIMARY KEY CHECK(id=1),
                    version TEXT NOT NULL, notice INTEGER NOT NULL);
                CREATE TABLE IF NOT EXISTS inbox (seq INTEGER PRIMARY KEY, eid TEXT UNIQUE NOT NULL,
                    tool TEXT NOT NULL, at INTEGER NOT NULL, payload TEXT NOT NULL, outcome TEXT);
            """)
            c.execute("INSERT OR IGNORE INTO config VALUES(1,?,?)",
                      (VERSION, int(allow_notice is True)))
            version, permission = c.execute("SELECT version,notice FROM config WHERE id=1").fetchone()
            if version != VERSION:
                raise ValueError("unsupported kernel state")
            if allow_notice is not None and bool(permission) != allow_notice:
                raise ValueError("cannot silently change stored local notice policy")
            self.allow_notice = bool(permission)

    def post(self, eid, tool, at, args):
        payload = encode(checked(eid, tool, at, args))
        key = (tool, at, payload)
        with db(self.file, 5) as c:
            c.execute("BEGIN IMMEDIATE")
            old = c.execute("SELECT seq,tool,at,payload FROM inbox WHERE eid=?", (eid,)).fetchone()
            if old:
                if old[1:] != key:
                    raise ValueError("event id has a different binding")
                return old[0]
            last_at = c.execute("SELECT COALESCE(MAX(at),0) FROM inbox").fetchone()[0]
            if at < last_at:
                raise ValueError("clock rollback; publish late data at observation time")
            return c.execute("INSERT INTO inbox(eid,tool,at,payload) VALUES(?,?,?,?)",
                             (eid, *key)).lastrowid

    @staticmethod
    def _current(pair):
        with db(pair.sink) as c:
            return c.execute("SELECT rev,target,lim,active FROM current WHERE job=?", (JOB,)).fetchone()

    @staticmethod
    def _check_registered(pair, current):
        # arm() commits to both stores before publishing. Check the durable rows
        # on replay rather than mistaking a controller checkpoint for a receiver receipt.
        for owner, file in pair.files.items():
            with db(file) as c:
                found = c.execute("SELECT target,lim FROM timers WHERE owner=? AND job=? AND rev=?",
                                  (owner, JOB, current[0])).fetchone()
            if found != tuple(current[1:3]):
                raise RuntimeError("published plan lacks matching local timer evidence")

    def _apply(self, pair, seq, tool, at, args):
        cur = self._current(pair)
        if cur is not None and cur[0] > seq:
            raise RuntimeError("receiver ahead of this controller event; reconciliation needed")
        if tool == "cancel":
            if not cur or cur[3] or cur[0] == seq:
                expected = (seq, at, at, 0)
                if cur != expected:
                    publish(pair.sink, Alarm(JOB, seq, at, at), active=False)
                    if self._current(pair) != expected:
                        raise RuntimeError("failed to fence current notice")
            return {"status": "cancelled", "prior_receipts": len(effects(pair.sink, JOB))}
        if tool == "tick":
            # A replay after receipt commit is safe here ONLY because receiver + dedup
            # share one SQLite transaction. No external provider is behind this tool.
            pair.call("tick", at)
            rows = effects(pair.sink, JOB)
            return {"status": "observed_local_receipt" if rows else "no_local_receipt",
                    "receipts": [[r, t] for r, _, t, _ in rows]}
        if cur and not cur[3]:
            return {"status": "cancelled_scope"}
        if not self.allow_notice:
            return {"status": "notice_not_permitted"}
        if effects(pair.sink, JOB):
            return {"status": "already_notified"}  # a replan is not a fresh goal
        case = case_at(50, tuple(tuple(w) for w in args["busy"]))
        budget = args["budget"]
        if cur is not None and cur[0] == seq:
            # Crash after publication, before the consuming transaction's checkpoint.
            advice = guard(case, at, budget)
            if cur != (seq, advice.alert_at, advice.alert_at, 1):
                raise RuntimeError("published target disagrees with replay: manual review")
            self._check_registered(pair, cur)
            return {"status": advice.status, "target": cur[1], "exact": advice.exact}
        prior = Alarm(JOB, *cur[:3]) if cur else None
        result = schedule(pair, JOB, seq, case, at, budget=budget, previous=prior)
        if result.blockers or result.alarm.rev != seq:
            raise RuntimeError("unexpected coverage/revision: require manual review")
        return {"status": result.status, "target": result.alarm.target, "exact": result.exact}

    def drain(self, *, stop_after=None, fail_after_effect=None):
        """Failpoint exits ONLY this controller process, for CLI regression tests."""
        n = 0
        with Pair(self.root) as pair:
            while stop_after is None or n < stop_after:
                with db(self.file, 5) as c:
                    c.execute("BEGIN IMMEDIATE")
                    event = c.execute("SELECT seq,eid,tool,at,payload FROM inbox WHERE outcome IS NULL "
                                      "ORDER BY seq LIMIT 1").fetchone()
                    if not event:
                        break
                    seq, eid, tool, at, payload = event
                    outcome = self._apply(pair, seq, tool, at, json.loads(payload))
                    if eid == fail_after_effect:
                        # Workers use manual tick only and stop when this pipe owner exits.
                        # The receiver DB has committed; the controller transaction hasn't.
                        os._exit(73)
                    c.execute("UPDATE inbox SET outcome=? WHERE seq=?", (encode(outcome), seq))
                n += 1
        return n

    def report(self):
        with db(self.file, 5) as c:
            rows = c.execute("SELECT seq,eid,tool,at,outcome FROM inbox ORDER BY seq").fetchall()
        sink = self.root / "receiver.db"
        receipts = effects(sink, JOB) if sink.is_file() else []
        return {"protocol": VERSION, "scope": "local_virtual_single_job",
                "pending": [eid for _, eid, _, _, val in rows if val is None],
                "applied": [{"seq":seq, "eid":eid, "tool":cmd, "at":at, **json.loads(val)}
                            for seq, eid, cmd, at, val in rows if val is not None],
                "local_receipts": [{"rev":r, "at":t, "stale":bool(s)} for r, _, t, s in receipts]}


def main():
    ap = argparse.ArgumentParser(description=__doc__)
    ap.add_argument("operation", choices=("demo", "seed", "resume", "status"), nargs="?", default="demo")
    ap.add_argument("--state", type=Path, help="local sandbox parent; needed for multi-process replay")
    ap.add_argument("--stop-after", type=int)
    ap.add_argument("--fail-after-effect", help="lab only: abruptly exit before journaling a given event")
    ns = ap.parse_args()
    if ns.operation != "demo" and ns.state is None:
        ap.error("--state required except for temporary demo")
    if ns.stop_after is not None and ns.stop_after < 0:
        ap.error("negative stop count")
    with TemporaryDirectory(prefix="simon_phase1_") as tmp:
        if ns.operation in ("resume", "status") and not (ns.state / "simon_phase1_local_v1" / "controller.db").is_file():
            ap.error("state not initialized: seed first")
        k = Kernel(ns.state or tmp, allow_notice=True if ns.operation in ("demo", "seed") else None)
        if ns.operation in ("demo", "seed"):
            for e in DEMO:
                k.post(*e)
        if ns.operation in ("demo", "resume"):
            k.drain(stop_after=ns.stop_after, fail_after_effect=ns.fail_after_effect)
        print(encode(k.report()))


if __name__ == "__main__":
    main()
