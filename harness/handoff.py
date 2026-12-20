"""Phase 0.6. Local two-process timer lab. No external effects or user DBs."""
from contextlib import contextmanager
from dataclasses import dataclass
from multiprocessing import get_context
from pathlib import Path
import os
import sqlite3
import time

CRASH = 76
POLL_MS = 10


def wall_ms():
    return time.time_ns() // 1_000_000


@contextmanager
def db(file, timeout=.08):
    c = sqlite3.connect(file, timeout=timeout)
    try:
        with c:
            yield c
    finally:
        c.close()


@contextmanager
def exclusive(file):
    with db(file) as c:
        c.execute("BEGIN EXCLUSIVE")
        yield


@dataclass(frozen=True)
class Alarm:
    job: str
    rev: int
    target: int
    limit: int

    def __post_init__(self):
        if self.rev < 1 or not self.job or self.target > self.limit:
            raise ValueError("invalid alarm")


def setup(timer_files, sink):
    for file in set(timer_files):
        with db(file) as c:
            c.execute("""CREATE TABLE IF NOT EXISTS timers(
                owner TEXT, job TEXT, rev INTEGER, target INTEGER, lim INTEGER,
                result TEXT, PRIMARY KEY(owner,job,rev))""")
    with db(sink) as c:
        c.executescript("""
        CREATE TABLE IF NOT EXISTS current(job TEXT PRIMARY KEY, rev INTEGER,
            target INTEGER, lim INTEGER, active INTEGER);
        CREATE TABLE IF NOT EXISTS effects(job TEXT, rev INTEGER, owner TEXT,
            at INTEGER, stale INTEGER);
        """)


def check_reminder(c, alarm, previous):
    """Only the exact live, undelivered reminder may be replaced."""
    if previous is not None and (previous.job != alarm.job or previous.rev >= alarm.rev):
        raise ValueError("invalid previous revision")
    expected = None if previous is None else (previous.rev, previous.target, previous.limit, 1)
    current = c.execute("SELECT rev,target,lim,active FROM current WHERE job=?",
                        (alarm.job,)).fetchone()
    if current != expected:
        raise RuntimeError("missing or stale predecessor, or reminder cancelled")
    if c.execute("SELECT 1 FROM effects WHERE job=?", (alarm.job,)).fetchone():
        raise RuntimeError("reminder already delivered")


def publish_reminder(sink, alarm, previous):
    """Serialize the final check and activation against accept() and cancellation."""
    with db(sink) as c:
        c.execute("BEGIN IMMEDIATE")
        check_reminder(c, alarm, previous)
        c.execute("INSERT OR REPLACE INTO current VALUES(?,?,?,?,1)",
                  (alarm.job, alarm.rev, alarm.target, alarm.limit))


def publish(sink, alarm, active=True, *, postpone_from=None):
    """Version changes and the simulated effect serialize on this same database."""
    key = (alarm.rev, alarm.target, alarm.limit, int(active))
    with db(sink) as c:
        c.execute("BEGIN IMMEDIATE")
        old = c.execute("SELECT rev,target,lim,active FROM current WHERE job=?", (alarm.job,)).fetchone()
        if postpone_from is not None:
            # Optional postponement of the SAME notification, never revocation.
            if not active or not old or not old[3] or old[0]!=postpone_from or alarm.target<=old[1]:
                return False
            if c.execute("SELECT 1 FROM effects WHERE job=?", (alarm.job,)).fetchone():
                return False
        if old and old[0] >= alarm.rev:
            if old[0] == alarm.rev and old != key:
                raise ValueError("conflicting revision")
            return False
        c.execute("INSERT OR REPLACE INTO current VALUES(?,?,?,?,?)", (alarm.job, *key))
        return True


def effects(sink, job):
    with db(sink) as c:
        return c.execute("SELECT rev,owner,at,stale FROM effects WHERE job=? ORDER BY rowid",
                         (job,)).fetchall()


def arm(file, owner, alarm):
    with db(file, 3) as c:
        c.execute("BEGIN IMMEDIATE")
        key = owner, alarm.job, alarm.rev
        c.execute("INSERT OR IGNORE INTO timers VALUES(?,?,?,?,?,'pending')",
                  (*key, alarm.target, alarm.limit))
        stored = c.execute("SELECT target,lim,result FROM timers WHERE owner=? AND job=? AND rev=?",
                           key).fetchone()
        if stored != (alarm.target, alarm.limit, "pending"):
            raise ValueError("timer conflicts or already closed")
    # The return runs only after commit. It is evidence of a timer, not delivery.
    return (owner, alarm, os.getpid())


def accept(sink, owner, a, moment, mode):
    """Only this simulated receiver can atomically reject stale or repeated work."""
    with db(sink) as c:
        c.execute("BEGIN IMMEDIATE")
        now = wall_ms() if moment is None else moment
        latest = c.execute("SELECT rev,target,lim,active FROM current WHERE job=?", (a.job,)).fetchone()
        stale = latest != (a.rev, a.target, a.limit, 1)
        if mode=="guarded" and stale:
            # Registration may commit on both worker stores before this revision
            # becomes visible here. Never emit without an exact active match,
            # but do not consume a still-live timer only because it arrived first.
            if latest is None or latest[0] < a.rev:
                return "pending" if now <= a.limit else "expired"
            return "rejected"
        if mode!="plain" and c.execute("SELECT 1 FROM effects WHERE job=? AND rev=?",
                                       (a.job, a.rev)).fetchone():
            return "duplicate"
        if now > a.limit:
            return "expired"
        if now < a.target:
            return "pending"
        c.execute("INSERT INTO effects VALUES(?,?,?,?,?)", (a.job,a.rev,owner,now,int(stale)))
        return "accepted"


def due(file, owner, moment):
    now = wall_ms() if moment is None else moment
    with db(file) as c:
        return [Alarm(*row) for row in c.execute(
            """SELECT job,rev,target,lim FROM timers WHERE owner=? AND result='pending'
               AND target<=? ORDER BY target,job,rev""", (owner,now))]


def dispatch(file, sink, owner, moment, mode, alarms, crash=False):
    log = []
    for a in alarms:
        result = accept(sink,owner,a,moment,mode)
        if crash and result=="accepted":
            os._exit(CRASH)
        # A staged row is already pending. Rechecks should not acquire a timer
        # store write lock just to persist the same state on every poll.
        if result != "pending":
            with db(file) as c:
                c.execute("UPDATE timers SET result=? WHERE owner=? AND job=? AND rev=?",
                          (result,owner,a.job,a.rev))
        log.append((a.job, a.rev, result))
    return log


def worker(pipe, file, sink, owner, mode, realtime):
    """No in-memory list of timers required, even on a brand new process."""
    pipe.send(os.getpid())
    held = None
    while True:
        auto = realtime and not pipe.poll(POLL_MS/1000)
        try:
            cmd, arg = ("tick",None) if auto else pipe.recv()
        except EOFError:
            return
        try:
            if cmd=="quit":
                return
            if cmd=="crash":
                os._exit(CRASH)
            if cmd=="arm":
                result = arm(file,owner,arg)
            elif cmd=="hold":
                held = due(file,owner,arg)
                result = len(held)
            elif cmd in ("tick","resume","after_accept"):
                alarms = held if cmd=="resume" else due(file,owner,arg)
                result = dispatch(file,sink,owner,arg,mode,alarms,cmd=="after_accept")
                held = None
            else:
                raise ValueError(cmd)
        except sqlite3.OperationalError as exc:
            if "locked" not in str(exc):
                raise
            result = "locked"
        except ValueError as exc:
            if cmd != "arm":
                raise
            # A competing controller can have staged this revision with a
            # different binding. Reject the registration without killing workers.
            result = str(exc)
        if not auto:
            pipe.send(result)


class Pair:
    """One real process per role. Virtual runs drive clocks, never perform dispatch."""
    def __init__(self, folder, storage="split", mode="guarded", realtime=False):
        if storage not in ("solo","shared","split") or mode not in ("plain","dedup","guarded"):
            raise ValueError("unsupported experiment")
        self.ctx = get_context("spawn")
        self.roles = ("A",) if storage=="solo" else ("A","B")
        root = Path(folder)
        self.files = {k: root/("A.db" if storage=="shared" else k+".db") for k in self.roles}
        self.sink = root/"receiver.db"
        self.mode, self.realtime = mode, realtime
        self.procs, self.pipes = {}, {}
        setup(self.files.values(), self.sink)

    def start(self, roles):
        roles = tuple(roles)
        for role in roles:
            if role in self.procs:
                raise ValueError("worker already running")
            local, remote = self.ctx.Pipe()
            process = self.ctx.Process(target=worker, args=(
                remote,self.files[role],self.sink,role,self.mode,self.realtime))
            process.start()
            remote.close()
            self.procs[role], self.pipes[role] = process, local
        for role in roles:
            if self.receive(role) != self.procs[role].pid:
                raise RuntimeError("worker not ready")

    def receive(self, role):
        if not self.pipes[role].poll(15):
            raise TimeoutError(role)
        return self.pipes[role].recv()

    def call(self, cmd, arg=None, roles=None):
        selected = tuple(self.procs if roles is None else roles)
        for role in selected:
            self.pipes[role].send((cmd,arg))
        return {role:self.receive(role) for role in selected}

    def arm(self, alarm, roles=None):
        selected = self.roles if roles is None else roles
        records = self.call("arm",alarm,selected)
        for k in selected:
            if records[k] != (k, alarm, self.procs[k].pid):
                raise RuntimeError("invalid acknowledgment")
        return records

    def stop(self, roles, cmd="crash", moment=None):
        roles = tuple(roles)
        for k in roles:
            self.pipes[k].send((cmd,moment))
        for k in roles:
            p = self.procs[k]
            p.join(15)
            if p.exitcode != (0 if cmd=="quit" else CRASH):
                raise RuntimeError((k,p.exitcode))
            self.pipes.pop(k).close()
            self.procs.pop(k).close()

    def __enter__(self):
        try:
            self.start(self.roles)
            return self
        except BaseException:
            self.__exit__(None,None,None)
            raise

    def __exit__(self, *exc):
        for k,p in self.procs.items():
            try:
                if p.is_alive():
                    self.pipes[k].send(("quit",None))
                    p.join(3)
            except (OSError, EOFError):
                pass
            finally:
                if p.is_alive():
                    p.terminate()
                    p.join()
                self.pipes[k].close()
                p.close()
        self.procs.clear()
        self.pipes.clear()
