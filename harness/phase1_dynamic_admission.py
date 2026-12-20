"""Synthetic reservation experiment: one arrival into a previously feasible portfolio.

All time values are ticks of five virtual minutes. No I/O except JSON stdout, no
grant of permission, no live timer and no change to the existing runtime.
"""
from dataclasses import dataclass
from itertools import combinations, permutations, product
import argparse
import json
import random
from phase1_duo_admission import Issue

SEED = 821301
SEEDS = tuple(range(SEED, SEED + 12))
MODES = ("separate", "review", "executor", "both", "mixed")
# The solver internally works in unit ticks. Issue itself uses project minutes.
T = 5


@dataclass(frozen=True)
class Case:
    jobs: tuple
    releases: tuple     # earliest delivered notice, tick units: no further delay
    old: tuple          # (review start, execution start) per existing job, ticks
    now: int
    lead: int           # precommitted stages starting <= now+lead cannot move


def job(key, due, r, e, rt, et):
    return Issue(key, due*T, "review/"+r, "executor/"+e, rt*T, et*T, 0, 0)


def tables(c):
    rr = [j.review_resource for j in c.jobs]
    ee = [j.executor_resource for j in c.jobs]
    dur = [(j.review//T, j.execution//T) for j in c.jobs]
    due = [j.deadline//T for j in c.jobs]
    return rr, ee, dur, due


def book(c):
    return {(i,p):t for i, pair in enumerate(c.old) for p,t in enumerate(pair)}


def bounds(c, frozen):
    """Fixed equality for promised stages. All unstarted movable work starts >= now."""
    old = book(c)
    return {k:t for k,t in old.items() if t <= c.now+c.lead or k in frozen}


def validate(c, starts):
    if (not isinstance(starts, (list,tuple)) or len(starts) != len(c.jobs)
            or any(not isinstance(pair, (tuple,list)) or len(pair)!=2 for pair in starts)):
        return False
    rr,ee,dur,due = tables(c)
    locks = bounds(c, ())
    occupied = {}
    for i,(a,b) in enumerate(starts):
        u,v = dur[i]
        if not all(type(t) is int and t >= 0 for t in (a,b)):
            return False
        if a < c.releases[i] or b < a+u or b+v > due[i]:
            return False
        for p,k,t,d in ((0,rr[i],a,u),(1,ee[i],b,v)):
            if (i,p) in locks:
                if t != locks[i,p]: return False
            elif t < c.now: return False
            occ = occupied.setdefault(k, set())
            cells = set(range(t,t+d))
            if occ & cells: return False
            occ.update(cells)
    return True


def orders(names):
    """Only permute jobs actually sharing a lane (not irrelevant lane interleavings)."""
    lanes = {}
    for i,name in enumerate(names):
        lanes.setdefault(name,[]).append(i)
    return tuple(tuple(i for group in per for i in group)
                 for per in product(*(tuple(permutations(v)) for v in lanes.values())))


def search(c, frozen=()):
    rr,ee,dur,due=tables(c); n=len(rr)
    locks=bounds(c, frozen)
    q = lambda i,p: locks[i,p] if (i,p) in locks else c.now
    ex_orders=orders(ee)
    for ro in orders(rr):
        free={}; a=[0]*n
        for i in ro:
            a[i]=max(c.releases[i],q(i,0),free.get(rr[i],0))
            if (i,0) in locks and a[i]!=locks[i,0]: break
            free[rr[i]]=a[i]+dur[i][0]
        else:
            for eo in ex_orders:
                free={}; b=[0]*n
                for i in eo:
                    b[i]=max(a[i]+dur[i][0],q(i,1),free.get(ee[i],0))
                    if (i,1) in locks and b[i]!=locks[i,1]: break
                    free[ee[i]]=b[i]+dur[i][1]
                    if free[ee[i]]>due[i]: break
                else:
                    witness=tuple(zip(a,b))
                    assert validate(c,witness)
                    return witness
    return None


def edits(c, starts):
    return sum(starts[i][p] != t for (i,p),t in book(c).items())


def certify(c):
    # For fixed lane orders, left packing respects fixed appointments or fails;
    # a later prefix cannot rescue a missed upper bound. Searching subsets with
    # most retained starts first selects minimum churn in the exact feasible set.
    potential=tuple(k for k,t in book(c).items() if t>c.now+c.lead)
    if (x:=search(c,potential)) is not None:
        return x
    if search(c) is None:
        return None
    for must_keep in range(len(potential)-1,-1,-1):
        for frozen in combinations(potential,must_keep):
            if (x:=search(c,frozen)) is not None:
                return x
    raise AssertionError("feasibility mismatch")


def greedy_keep(c):
    """Strong cheap tie-break: try fixing reservations in four predetermined orders.
    No offset threshold and no access to the evaluation results or hidden state.
    Each feasibility check remains exact. Greedy retention need not be optimal.
    """
    early=tuple(k for k,t in sorted(book(c).items(),key=lambda kt:(kt[1],kt[0]))
                if t>c.now+c.lead)
    by_job=tuple(sorted(early))
    if (x:=search(c,early)) is not None: return x
    if (initial:=search(c)) is None: return None
    best=initial
    for sequence in dict.fromkeys((early,early[::-1],by_job,by_job[::-1])):
        fixed=set()
        witness=initial
        for k in sequence:
            w=search(c,fixed|{k})
            if w is not None: fixed.add(k);witness=w
        if edits(c,witness)<edits(c,best): best=witness
    return best


def decide(c, *, confirmed_lane_map=False):
    """A missing/invalid contract is not a proof of conflict. No execution."""
    if (confirmed_lane_map is not True or not isinstance(c,Case)
            or any(not isinstance(x, tuple) for x in (c.jobs,c.old,c.releases))):
        return "unverified",None
    n=len(c.jobs)
    if (n not in (3,4) or len(c.old)!=n-1 or len(c.releases)!=n
            or any(not isinstance(j,Issue) for j in c.jobs)
            or len({j.key for j in c.jobs})!=n or type(c.now)!=int or type(c.lead)!=int
            or min(c.now,c.lead)<0 or any(type(t)!=int or t<0 for t in c.releases)
            or c.releases[-1]!=c.now or any(j.delay or j.reserve or j.deadline%T
              or j.review%T or j.execution%T for j in c.jobs)
            or any(not isinstance(p,tuple) or len(p)!=2
                   or any(type(t)!=int or t<0 for t in p) for p in c.old)):
        return "unverified",None
    # Reject malformed original ledgers instead of reporting the urgent arrival infeasible.
    base=Case(c.jobs[:-1],c.releases[:-1],c.old,c.now,c.lead)
    if not validate(base,c.old): return "unverified",None
    x=certify(c)
    return ("refused_under_contract",None) if x is None else ("admitted",x)


def oracle(c):
    """Different algorithm: bit-packs occupancy for every grid assignment per job.
    Returns minimum number of changed old starts, None for infeasible.
    """
    rr,ee,dur,due=tables(c); best=999
    old=book(c); locks={k:t for k,t in old.items() if t<=c.now+c.lead}
    domains=[]
    for i in range(len(rr)):
        u,v=dur[i]
        def domain(p,lo,hi):
            if (i,p) in locks:
                t=locks[i,p]
                return (t,) if lo<=t<=hi else ()
            return range(max(c.now,lo),hi+1)
        opts=[]
        for a in domain(0,c.releases[i],due[i]-u-v):
            for b in domain(1,a+u,due[i]-v):
                cost=int((i,0) in old and old[i,0]!=a)+int((i,1) in old and old[i,1]!=b)
                opts.append((cost,((1<<u)-1)<<a,((1<<v)-1)<<b))
        domains.append(sorted(opts))
    idx=sorted(range(len(rr)),key=lambda i:len(domains[i]))
    def go(pos,occupied,cost):
        nonlocal best
        if cost>=best: return
        if pos==len(idx): best=cost; return
        i=idx[pos]
        for d,rev,exe in domains[i]:
            if d+cost>=best: break
            if occupied.get(rr[i],0)&rev or occupied.get(ee[i],0)&exe: continue
            s=dict(occupied);s[rr[i]]=s.get(rr[i],0)|rev;s[ee[i]]=s.get(ee[i],0)|exe
            go(pos+1,s,cost+d)
    go(0,{},0)
    return None if best==999 else best


def shape(mode,n,seed,lead):
    rng=random.Random(seed)
    def lane(i,role):
        if (mode==role or mode=="both"): return "shared"
        if mode=="mixed": return str((i if role=="review" else i//2)%2)
        return str(i)
    names=[(lane(i,"review"),lane(i,"executor")) for i in range(n)]
    durations=[(rng.randint(1,3),rng.randint(1,3)) for _ in range(n)]
    releases=[rng.randrange(3) for _ in range(n-1)]
    # Build an already safe snapshot, including staggered bookings. Previously booked
    # windows, not a made-up least-cost before-world, are the actual input to all policies.
    deadlines=[]; old=[]; avail={}
    for i in range(n-1):
        r,e=names[i];u,v=durations[i]
        a=max(releases[i],avail.get(("r",r),0))+rng.randrange(3)
        b=max(a+u,avail.get(("e",e),0))+rng.randrange(3)
        avail["r",r]=a+u;avail["e",e]=b+v
        old.append((a,b));deadlines.append(b+v+rng.randint(1,3))
    now=rng.randint(1,4); releases.append(now)
    u,v=durations[-1]; deadlines.append(now+u+v+rng.randint(0,3))
    jobs=tuple(job(chr(65+i),deadlines[i],*names[i],*durations[i]) for i in range(n))
    return Case(jobs,tuple(releases),tuple(old),now,lead)


HOLDOUT = tuple(range(741900, 741912))


def audit(seeds=SEEDS):
    rows=[]
    for n,mode,seed,lead in product((3,4),MODES,seeds,(0,1)):
        c=shape(mode,n,seed,lead)
        fixed=search(c,book(c))
        anyplan=search(c)
        status,opt=decide(c,confirmed_lane_map=True)
        assert status!='unverified'
        cheap=greedy_keep(c)
        ref=oracle(c)
        assert (opt is None)==(anyplan is None)==(cheap is None)==(ref is None)
        if opt is not None: assert edits(c,opt)==ref
        rows.append(dict(n=n,mode=mode,seed=seed,lead=lead,static=int(fixed is not None),
                         joint=int(opt is not None),any_edits=None if anyplan is None else edits(c,anyplan),
                         greedy_edits=None if cheap is None else edits(c,cheap),min_edits=ref))
    def roll(rows):
        good=[r for r in rows if r["joint"]]
        return dict(cases=len(rows),frozen_admitted=sum(r["static"] for r in rows),
                    jointly_admitted=len(good),jointly_refused=len(rows)-len(good),
                    saved_vs_frozen=sum(not r["static"] for r in good),
                    first_witness_edits=sum(r["any_edits"] for r in good),
                    greedy_edits=sum(r["greedy_edits"] for r in good),
                    improved_over_greedy=sum(r["min_edits"]<r["greedy_edits"] for r in good),
                    minimal_edits=sum(r["min_edits"] for r in good),
                    cases_fewer_edits=sum(r["min_edits"]<r["any_edits"] for r in good))
    return {"study":"simon.dynamic-admission.ticks.v1","seed_range":[min(seeds),max(seeds)],"summary":roll(rows),
            "by_topology":{m:roll([r for r in rows if r["mode"]==m]) for m in MODES},
            "by_lead":{l:roll([r for r in rows if r["lead"]==l]) for l in (0,1)},"rows":rows}


if __name__=="__main__":
    parser=argparse.ArgumentParser(description=__doc__)
    parser.add_argument("--rows",action="store_true",help="include each reproducible case")
    parser.add_argument('--holdout',action='store_true',help='evaluate a disjoint frozen seed block')
    args=parser.parse_args(); result=audit(HOLDOUT if args.holdout else SEEDS)
    if not args.rows: result.pop("rows")
    print(json.dumps(result,indent=2,sort_keys=True))
