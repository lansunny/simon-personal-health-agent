"""Local experiment: ambiguous reminder delivery across two independent SQLite stores.

This is a toy receiver with declared bounds, NOT an integration with a real provider.
Run: python -B -X utf8 handoff_remote.py (prints metrics; no network, API or user DBs).
"""
from dataclasses import dataclass
from hashlib import sha256
from itertools import product
import json
from pathlib import Path
import sqlite3
from tempfile import TemporaryDirectory
from contextlib import contextmanager

DEADLINE = 8
TTL = 6          # inclusive, measured from each first accepted key
LAST_ORIGINAL = 4  # hard bound on admission of the initially sent request
MODES = ("stop", "blind", "lookup_retry", "settled_lookup", "key_only", "bounded_key", "contract")
FAULTS = ("lost_before", "lost_after", "local_crash", "in_flight")


@contextmanager
def connection(path):
    con = sqlite3.connect(path)
    try:
        with con:
            yield con
    finally:
        con.close()


@dataclass(frozen=True)
class Intent:
    job: str
    rev: int
    body: str = "A scheduled check is due"

    @property
    def key(self):
        return json.dumps([self.job,self.rev,"local-reminder"],separators=(",",":"))

    @property
    def digest(self):
        # One revision must not quietly change recipient, body or deadline.
        wire=json.dumps(["simulated-inbox",self.key,self.body,DEADLINE],separators=(",",":"))
        return sha256(wire.encode("utf-8")).hexdigest()


class Lab:
    def __init__(self,root):
        self.outbox=Path(root)/"outbox.db"
        self.receiver=Path(root)/"simulated-provider.db"
        with connection(self.outbox) as c:
            c.execute("CREATE TABLE IF NOT EXISTS intent(k PRIMARY KEY,dig,knowledge)")
        with connection(self.receiver) as c:
            c.executescript("""
                CREATE TABLE IF NOT EXISTS permit(k PRIMARY KEY, dig, active INTEGER);
                CREATE TABLE IF NOT EXISTS ledger(k, dig, at INTEGER);
                CREATE INDEX IF NOT EXISTS ledger_idx ON ledger(k,at);
            """)

    def arm(self, a):
        with connection(self.outbox) as c:
            c.execute("INSERT INTO intent VALUES(?,?,'UNKNOWN')",(a.key,a.digest))
        with connection(self.receiver) as c:
            c.execute("INSERT INTO permit VALUES(?,?,1)",(a.key,a.digest))

    def revoke(self,a):
        with connection(self.receiver) as c:
            c.execute("UPDATE permit SET active=0 WHERE k=?",(a.key,))

    def probe(self,a,t,up):
        if not up:
            return "UNAVAILABLE"
        with connection(self.receiver) as c:
            seen=c.execute("SELECT dig FROM ledger WHERE k=? AND at>=? AND at<=? LIMIT 1",
                           (a.key,t-TTL,t)).fetchone()
        if seen:
            return "COMMITTED" if seen==(a.digest,) else "MISMATCH"
        # Absence past the retention guarantee cannot distinguish an old commit.
        return "NOT_SEEN" if t<=TTL else "HISTORY_UNKNOWN"

    def send(self,a,t,keyed):
        # Provider owns the effect; the outbox is never part of this transaction.
        with connection(self.receiver) as c:
            c.execute("BEGIN IMMEDIATE")
            p=c.execute("SELECT dig,active FROM permit WHERE k=?",(a.key,)).fetchone()
            if p!=(a.digest,1) or t>DEADLINE:
                return "REFUSED"  # refuses THIS call, not a statement about past effects
            if keyed:
                seen=c.execute("SELECT dig FROM ledger WHERE k=? AND at>=? LIMIT 1",
                               (a.key,t-TTL)).fetchone()
                if seen:
                    return "COMMITTED" if seen==(a.digest,) else "MISMATCH"
            c.execute("INSERT INTO ledger VALUES(?,?,?)",(a.key,a.digest,t))
            return "COMMITTED"

    def record(self,a,knowledge):
        with connection(self.outbox) as c:
            row=c.execute("UPDATE intent SET knowledge=? WHERE k=? AND dig=?",
                          (knowledge,a.key,a.digest))
            if row.rowcount!=1:
                raise ValueError("conflicting/nonexistent local intent")

    def status(self,a):
        with connection(self.outbox) as c:
            return c.execute("SELECT knowledge FROM intent WHERE k=? AND dig=?",(a.key,a.digest)).fetchone()[0]

    def truth(self,a):
        # Oracle for scoring only; neither recovery strategy nor probe uses this.
        with connection(self.receiver) as c:
            return [t for (t,) in c.execute("SELECT at FROM ledger WHERE k=? ORDER BY rowid",(a.key,))]


def recover(lab,a,t,mode,lookup_up,active):
    """Client may know its prior attempt and local cancellation, not the fault or oracle."""
    if mode not in MODES:
        raise ValueError(mode)
    if lab.status(a) != "UNKNOWN":
        return False
    tried_probe=mode in ("lookup_retry","settled_lookup","contract")
    observation=lab.probe(a,t,lookup_up) if tried_probe else "UNAVAILABLE"
    if observation=="COMMITTED":
        lab.record(a,"COMMITTED")
        return False
    if (mode in ("settled_lookup","contract") and observation=="NOT_SEEN" and not active):
        # This model fences an already-revoked revision at the provider, so no
        # in-flight delivery can be admitted after this check. No TTL gap here.
        lab.record(a,"NOT_COMMITTED")
        return False
    if not active or t>DEADLINE:
        return False
    if mode=="stop" or (mode=="lookup_retry" and observation!="NOT_SEEN"):
        return False
    if mode=="settled_lookup" and (observation!="NOT_SEEN" or t<LAST_ORIGINAL):
        # An empty read while the original could still arrive is not a negative receipt.
        return False
    keyed=mode in ("key_only","bounded_key","contract")
    if mode in ("bounded_key","contract") and max(t,LAST_ORIGINAL)>TTL:
        # Reuse is provably inside the guarantee ONLY if all admission times
        # are bounded. Key-only is deliberately the naive TTL ablation.
        return False
    result=lab.send(a,t,keyed)
    if result=="COMMITTED":
        lab.record(a,"COMMITTED")
    return True


def run_case(lab,ident,fault,recovery,lookup_up,active,mode):
    a=Intent(ident,1)
    lab.arm(a)
    keyed=mode in ("key_only","bounded_key","contract")
    if fault in ("lost_after","local_crash"):
        # Lost response and crash-before-local-commit have the same durable state.
        # These are deterministic logical cuts; we do not kill the OS process here.
        assert lab.send(a,0,keyed)=="COMMITTED"
    if not active:
        lab.revoke(a)  # effective locally AND at simulated provider at t=1
    if fault=="in_flight" and LAST_ORIGINAL<=recovery:
        lab.send(a,LAST_ORIGINAL,keyed)
    retry=recover(lab,a,recovery,mode,lookup_up,active)
    if fault=="in_flight" and LAST_ORIGINAL>recovery:
        lab.send(a,LAST_ORIGINAL,keyed)
    truth=lab.truth(a)
    knowledge=lab.status(a)
    return dict(method=mode,fault=fault,recovery=recovery,lookup_up=int(lookup_up),
                active=int(active),knowledge=knowledge,attempted_again=int(retry),
                truth=" ".join(map(str,truth)),effects=len(truth),
                missed=int(active and not truth),duplicate=int(len(truth)>1),
                wrong_status=int((knowledge=="COMMITTED" and not truth) or
                                 (knowledge=="NOT_COMMITTED" and bool(truth))),
                after_revoke=int(not active and any(t>=1 for t in truth)))


def experiment():
    rows=[]
    with TemporaryDirectory(prefix="simon_remote_") as d:
        lab=Lab(d)
        # Fixed factorial timings; never interpret these as independent users.
        for n,(fault,t,lookup,active) in enumerate(product(FAULTS,(2,5,7,9),(False,True),(False,True))):
            for mode in MODES:
                rows.append(run_case(lab,f"{n}:{mode}",fault,t,lookup,active,mode))
    return rows


def summary(rows):
    return [dict(mode=m,scenarios=len(s),active=sum(r["active"] for r in s),
                 missed_active=sum(r["missed"] for r in s),duplicate=sum(r["duplicate"] for r in s),
                 unknown=sum(r["knowledge"]=="UNKNOWN" for r in s),retry=sum(r["attempted_again"] for r in s),
                 wrong_status=sum(r["wrong_status"] for r in s),after_revoke=sum(r["after_revoke"] for r in s))
            for m in MODES for s in ([r for r in rows if r["method"]==m],)]


if __name__ == "__main__":
    import argparse
    import csv
    parser=argparse.ArgumentParser(description=__doc__)
    parser.add_argument("--csv", type=Path, help="optional destination for the complete paired scenario grid")
    args=parser.parse_args()
    rows=experiment()
    if args.csv:
        with args.csv.open("w",encoding="utf-8",newline="") as f:
            writer=csv.DictWriter(f,fieldnames=rows[0]); writer.writeheader(); writer.writerows(rows)
    print(json.dumps(summary(rows),indent=2))