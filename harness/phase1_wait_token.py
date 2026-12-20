"""Durable local wait ownership. No background scheduler, live provider or external dispatcher."""
from contextlib import contextmanager
from dataclasses import asdict
import argparse, json, os
from pathlib import Path
from tempfile import TemporaryDirectory

from cross_layer_wait import Case, joined, sample
from handoff import db
from handoff_cert import Contract
from phase1_kernel import encode
from phase1_resource_revision import Ledger, PROTOCOL, SCOPE, clock, digest, bounded_id, binding
from phase1_wait_gate import check, Action, Epoch, Evidence

CRASH = 79
SCHEMA = """
CREATE TABLE IF NOT EXISTS wt_clock(id INTEGER PRIMARY KEY CHECK(id=1), at INTEGER NOT NULL);
INSERT OR IGNORE INTO wt_clock VALUES(1,0);
CREATE TABLE IF NOT EXISTS wt_obs(action TEXT PRIMARY KEY, rev INTEGER NOT NULL, ph TEXT NOT NULL,
 gen INTEGER NOT NULL, facts TEXT NOT NULL, sampled INTEGER NOT NULL);
CREATE TABLE IF NOT EXISTS wt_token(id TEXT PRIMARY KEY, action TEXT NOT NULL, rev INTEGER NOT NULL,
 ph TEXT NOT NULL, gen INTEGER NOT NULL, facts_hash TEXT NOT NULL, armed INTEGER NOT NULL,
 due INTEGER NOT NULL CHECK(due>armed), state TEXT NOT NULL);
CREATE UNIQUE INDEX IF NOT EXISTS wt_one_live ON wt_token(action) WHERE state='ARMED';
CREATE TABLE IF NOT EXISTS wt_out(action TEXT PRIMARY KEY, id TEXT NOT NULL UNIQUE, at INTEGER NOT NULL,
 wake_proof TEXT NOT NULL);
CREATE TRIGGER IF NOT EXISTS wt_no_resource_backdating BEFORE INSERT ON resource_plan_events
 WHEN NEW.at < (SELECT at FROM wt_clock WHERE id=1)
 BEGIN SELECT RAISE(ABORT,'resource event precedes accepted wait clock'); END;
"""

def key(a):
    if (not isinstance(a, Action) or not bounded_id(a.logical_id) or not bounded_id(a.job)
            or a.stage not in ('review','execution')):
        raise ValueError("invalid logical stage")
    return encode(asdict(a))

def snap(c):
    rev,h,p = Ledger._head(c)
    return dict(protocol=PROTOCOL,scope=SCOPE,active_plan_rev=rev,active_plan_hash=h,
        active_starts={j['key']:s for j,s in zip(p['jobs'],p['starts'],strict=True)})

def advance(c, at):
    if not clock(at):
        raise ValueError("invalid virtual tick")
    last=c.execute("SELECT MAX(at) FROM (SELECT at FROM wt_clock UNION ALL SELECT at FROM resource_plan_events)").fetchone()[0]
    if at<last:
        raise ValueError("virtual clock rollback")
    c.execute("UPDATE wt_clock SET at=? WHERE id=1",(at,))

def decode_obs(a, row):
    rev,h,g,f,t=row
    b=json.loads(f)
    return Evidence(Epoch(a,rev,h,t,g),Contract(now=t,**b['contract']),b['obs'],frozenset(b['slots']),True)

def includes_now(s,a,t,e,d):
    # Gate's primary status prefers a FUTURE slot. WAIT is not equivalent to
    # "now forbidden" or "now allowed"; ask the exact current joint set.
    if d.status not in ('WAIT','NOW_ONLY'): return False
    start=s['active_starts'][a.job][int(a.stage=='execution')]
    return t in joined(Case(e.contract,min(start,e.contract.deadline),e.slots,e.obs))

class WaitStore(Ledger):
    def __init__(self, base, *, seed=False):
        super().__init__(Path(base)/'wait_tokens_v1',seed=seed)
        if seed:
            with db(self.sink,5) as c: c.executescript(SCHEMA)

    @contextmanager
    def decision_tx(self,t):
        # Lock ordering matches Ledger.drain: controller first, then local sink.
        # Otherwise an older accepted activation could be permanently stranded when
        # the wake advances the receiver clock before the queued activation drains.
        with db(self.controller,5) as ctl:
            ctl.execute("BEGIN IMMEDIATE")
            if ctl.execute("SELECT 1 FROM inbox WHERE outcome IS NULL AND at<=? LIMIT 1",(t,)).fetchone():
                raise RuntimeError('drain due resource events before decision')
            with db(self.sink,5) as c:
                c.execute("BEGIN IMMEDIATE")
                advance(c,t)
                yield c

    def post(self,eid,kind,at,args):
        # Preserve the base ledger's canonical envelope and retry semantics, but
        # reject NEW events predating the shared virtual clock before enqueueing.
        if not bounded_id(eid): raise ValueError('invalid event id')
        p,h=binding(kind,at,args)
        with db(self.controller,5) as ctl:
            ctl.execute("BEGIN IMMEDIATE")
            prior=ctl.execute("SELECT seq,kind,at,payload,request_hash FROM inbox WHERE eid=?",(eid,)).fetchone()
            if prior:
                if prior[1:]!=(kind,at,p,h): raise ValueError('event id conflict')
                return prior[0]
            with db(self.sink,5) as c:
                last=c.execute("SELECT at FROM wt_clock WHERE id=1").fetchone()[0]
            last=max(last,ctl.execute("SELECT COALESCE(MAX(at),0) FROM inbox").fetchone()[0])
            if at<last: raise ValueError('virtual clock rollback')
            return ctl.execute("INSERT INTO inbox(eid,kind,at,payload,request_hash) VALUES(?,?,?,?,?)",
                               (eid,kind,at,p,h)).lastrowid

    def observe(self,e):
        """Trusted simulated source supplies a newly sampled COMPLETE snapshot; no lazy re-stamping."""
        if not isinstance(e,Evidence) or not isinstance(e.epoch,Epoch):
            raise ValueError('missing observation')
        a=e.epoch.action; k=key(a); t=e.epoch.now; g=e.epoch.generation
        with self.decision_tx(t) as c:
            s=snap(c)
            d=check(s,a,t,g,e)
            if d.status=='UNKNOWN': raise ValueError(d.reason)
            facts=asdict(e.contract); facts.pop('now')
            raw=encode(dict(contract=facts,obs=e.obs,slots=sorted(e.slots)))
            row=(e.epoch.rev,e.epoch.plan_hash,g,raw,t)
            old=c.execute("SELECT rev,ph,gen,facts,sampled FROM wt_obs WHERE action=?",(k,)).fetchone()
            if old and (old[2]>g or (old[2]==g and old[:4]!=row[:4])):
                raise ValueError('observation generation rollback or equivocation')
            c.execute("INSERT OR REPLACE INTO wt_obs VALUES(?,?,?,?,?,?)",(k,*row))
            return d.status

    def arm(self, a, t):
        k=key(a)
        with self.decision_tx(t) as c:
            s=snap(c)
            row=c.execute("SELECT rev,ph,gen,facts,sampled FROM wt_obs WHERE action=?",(k,)).fetchone()
            if not row: return 'UNKNOWN',None
            e=decode_obs(a,row)
            if c.execute("SELECT 1 FROM wt_out WHERE action=?",(k,)).fetchone():
                return 'ALREADY_NOTED',None
            d=check(s,a,t,row[2],e)
            if d.status!='WAIT': return d.status,None
            old=c.execute("SELECT state FROM wt_token WHERE id=?",(d.token,)).fetchone()
            if old: return old[0],d.token
            c.execute("UPDATE wt_token SET state='SUPERSEDED' WHERE action=? AND state='ARMED'",(k,))
            c.execute("INSERT INTO wt_token VALUES(?,?,?,?,?,?,?,?,?)",
                      (d.token,k,row[0],row[1],row[2],digest(row[3]),t,d.witness,'ARMED'))
            return 'ARMED',d.token

    def cancel(self,id_,t):
        with self.decision_tx(t) as c:
            c.execute("UPDATE wt_token SET state='CANCELLED' WHERE id=? AND state='ARMED'",(id_,))
            r=c.execute('SELECT state FROM wt_token WHERE id=?',(id_,)).fetchone()
            return r[0] if r else 'UNKNOWN_TOKEN'

    def wake(self,id_,t,*,fail=None):
        with self.decision_tx(t) as c:
            r=c.execute("SELECT action,rev,ph,gen,facts_hash,due,state FROM wt_token WHERE id=?",(id_,)).fetchone()
            if not r: return 'UNKNOWN_TOKEN'
            k,rev,ph,gen,fhash,due,state=r
            if state!='ARMED': return state
            s=snap(c)
            row=c.execute("SELECT rev,ph,gen,facts,sampled FROM wt_obs WHERE action=?",(k,)).fetchone()
            if (s['active_plan_rev'],s['active_plan_hash'])!=(rev,ph): result='STALE_PLAN'
            elif row is None or row[:3]!=(rev,ph,gen) or digest(row[3])!=fhash: result='STALE_EVIDENCE'
            elif t>due: result='EXPIRED'
            elif t<due: return 'NOT_DUE'
            elif row[4]!=t: return 'FRESH_OBSERVATION_REQUIRED'
            else:
                a=Action(**json.loads(k)); e=decode_obs(a,row); decision=check(s,a,t,gen,e)
                if not includes_now(s,a,t,e,decision): result='RECHECK_REQUIRED'
                else:
                    c.execute("INSERT INTO wt_out VALUES(?,?,?,?)",(k,id_,t,decision.token))
                    result='LOCAL_NOTE'
            n=c.execute("UPDATE wt_token SET state=? WHERE id=? AND state='ARMED'",(result,id_)).rowcount
            if n!=1: raise RuntimeError('unreachable state collision')
            if fail=='before': os._exit(CRASH)
        if fail=='after': os._exit(CRASH)
        return result

    def report(self):
        with db(self.sink,5) as c:
            c.execute("BEGIN")
            tokens=list(c.execute('SELECT id,due,state FROM wt_token ORDER BY rowid'))
            notes=list(c.execute('SELECT id,at,wake_proof FROM wt_out ORDER BY rowid'))
            return dict(tokens=tokens,simulated_notes=notes,physical_actions=0)

def fixture(s,t,gen=0,slots=(1,2,3)):
    from dataclasses import replace
    a=Action('notice-B','B','execution'); head=s.inspect()
    p=replace(sample().contract,now=t)
    return Evidence(Epoch(a,head['active_plan_rev'],head['active_plan_hash'],t,gen),p,'unknown',frozenset(slots),True)

def demo():
    with TemporaryDirectory() as tmp:
        s=WaitStore(tmp,seed=True)
        e=fixture(s,1); s.observe(e)
        state,tid=s.arm(e.epoch.action,1)
        early=s.wake(tid,1); nofresh=s.wake(tid,2)
        s.observe(fixture(s,2))
        first=s.wake(tid,2); replay=WaitStore(tmp).wake(tid,2)
        return dict(scope='local simulated outbox only',armed=state,early=early,no_fresh_read=nofresh,
                    first=first,replay_receipt=replay,**s.report())

def main():
    ap=argparse.ArgumentParser(description=__doc__); ap.add_argument('op',choices=['demo','worker'])
    ap.add_argument('--state');ap.add_argument('--token');ap.add_argument('--tick',type=int)
    ap.add_argument('--fail',choices=['before','after'])
    a=ap.parse_args()
    if a.op=='demo': print(encode(demo()))
    else:
        if a.state is None or not a.token or a.tick is None: ap.error('worker needs state, token and tick')
        print(encode(dict(receipt=WaitStore(a.state).wake(a.token,a.tick,fail=a.fail))))
if __name__=='__main__': main()
