"""Isolated, single-writer crash experiment. Both endpoints are local SQLite files."""
import json
import os
import sqlite3
from contextlib import closing
from pathlib import Path

EXIT = 79


def crash(where, stage):
    if where == stage:
        os._exit(EXIT)  # Child process only. Intentionally bypass Python clean-up.


class Lab:
    """One incident per temporary directory. No network or actual notifications."""

    def __init__(self, root, deduplicate=True):
        self.db = Path(root) / "state.db"
        self.receiver = Path(root) / "mock.db"
        self.deduplicate = deduplicate
        with closing(sqlite3.connect(self.db)) as c:
            c.executescript("""
            CREATE TABLE IF NOT EXISTS state(
                id INTEGER PRIMARY KEY CHECK(id=1), rev INTEGER, due INTEGER,
                expires INTEGER, allowed INTEGER, asked INTEGER, approved INTEGER,
                escalated INTEGER, verified INTEGER, clock INTEGER);
            INSERT OR IGNORE INTO state VALUES(1,0,NULL,NULL,0,NULL,0,0,0,-1);
            CREATE TABLE IF NOT EXISTS inbox(id TEXT PRIMARY KEY, payload TEXT);
            CREATE TABLE IF NOT EXISTS outbox(
                token TEXT PRIMARY KEY, rev INTEGER, kind TEXT, status TEXT);
            """)
        with closing(sqlite3.connect(self.receiver)) as c:
            c.execute("CREATE TABLE IF NOT EXISTS effects(token TEXT, at INTEGER)")
            c.commit()

    def state(self):
        with closing(sqlite3.connect(self.db)) as c:
            c.row_factory = sqlite3.Row
            return dict(c.execute("SELECT * FROM state").fetchone())

    def effects(self):
        with closing(sqlite3.connect(self.receiver)) as c:
            return c.execute("SELECT token, at FROM effects ORDER BY rowid").fetchall()

    def queue(self):
        with closing(sqlite3.connect(self.db)) as c:
            return c.execute("SELECT token,status FROM outbox ORDER BY rowid").fetchall()

    def apply(self, event_id, now, op, rev, due=None, expires=None, fail=None):
        # expires is a separate, exclusive consent limit for a simulated draft.
        # It must never be taken to extend the scheduling guarantee.
        if op not in ("plan", "risk", "approve", "verify", "tick"):
            raise ValueError(op)
        payload = json.dumps([now, op, rev, due, expires])
        with closing(sqlite3.connect(self.db)) as c, c:
            c.row_factory = sqlite3.Row
            c.execute("BEGIN IMMEDIATE")
            seen = c.execute("SELECT payload FROM inbox WHERE id=?", (event_id,)).fetchone()
            if seen:
                if seen[0] != payload:
                    raise ValueError("event ID reused with a different payload")
                return
            s = dict(c.execute("SELECT * FROM state").fetchone())
            if now < s["clock"]:
                raise ValueError("use receipt time for late inputs")
            c.execute("INSERT INTO inbox VALUES(?,?)", (event_id, payload))
            if op in ("plan", "risk") and rev > s["rev"]:
                if op == "plan" and (due is None or expires is None or expires <= due):
                    raise ValueError("draft needs a due time and a separate consent expiry")
                s.update(rev=rev, due=now if op == "risk" else due, expires=expires,
                         allowed=int(op == "plan"), asked=None, approved=0, escalated=0, verified=0)
                c.execute("UPDATE outbox SET status='obsolete' WHERE status='pending'")
            token = lambda kind: f"{s['rev']}/{kind}"

            def enqueue(kind):
                c.execute("INSERT INTO outbox VALUES(?,?,?,'pending')", (token(kind), s["rev"], kind))

            def sent(kind):
                return c.execute("SELECT 1 FROM outbox WHERE token=? AND status='sent'",
                                 (token(kind),)).fetchone()

            if (op == "approve" and rev == s["rev"] and s["allowed"] and not s["approved"]
                    and sent("ask") and now < s["expires"]):
                s["approved"] = 1
                enqueue("draft")
                c.execute("UPDATE outbox SET status='obsolete' WHERE kind='final' AND status='pending'")
            if op == "verify" and rev == s["rev"] and s["approved"] and sent("draft"):
                s["verified"] = 1
            if s["rev"] and now >= s["due"] and s["asked"] is None:
                enqueue("ask")
                s["asked"] = now
            if (s["asked"] is not None and not s["approved"] and not s["escalated"]
                    and sent("ask") and now >= s["asked"]+10):
                s["escalated"] = 1
                enqueue("final")
            s["clock"] = now
            c.execute("""UPDATE state SET rev=:rev,due=:due,expires=:expires,allowed=:allowed,
                          asked=:asked,approved=:approved,escalated=:escalated,
                          verified=:verified,clock=:clock""", s)
            crash(fail, "uncommitted")
        crash(fail, "queued")

    def flush(self, now, fail=None):
        """Serial dispatch after draining new facts. No concurrent writers in this lab."""
        with closing(sqlite3.connect(self.db)) as c, closing(sqlite3.connect(self.receiver)) as sink:
            c.row_factory = sqlite3.Row
            if now < self.state()["clock"]:
                raise ValueError("dispatch clock went backwards")
            for row in c.execute("SELECT * FROM outbox WHERE status='pending' ORDER BY rowid").fetchall():
                s = self.state()
                key = row["token"]
                done = self.deduplicate and sink.execute("SELECT 1 FROM effects WHERE token=?", (key,)).fetchone()
                invalid = (row["rev"] != s["rev"] or (row["kind"] == "draft" and
                           (not s["approved"] or now >= s["expires"])))
                if not done and not invalid:
                    with sink:
                        sink.execute("INSERT INTO effects VALUES(?,?)", (key, now))
                    crash(fail, "accepted")
                with c:
                    status = "sent" if done or not invalid else "expired"
                    c.execute("UPDATE outbox SET status=? WHERE token=?", (status, key))
                    if row["kind"] == "ask" and status == "sent":
                        accepted = sink.execute("SELECT min(at) FROM effects WHERE token=?", (key,)).fetchone()[0]
                        c.execute("UPDATE state SET asked=?", (accepted,))
                    c.execute("UPDATE state SET clock=?", (now,))
                crash(fail, "recorded")
