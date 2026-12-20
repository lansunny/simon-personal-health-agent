"""Offline Natural Plan one-person partial-visibility probe benchmark; Python stdlib only.
Usage: python -B -X utf8 probe_bench.py [--root <Simon phase0>] [--out <report.json>].
Pre-specified outcome: a verified, instruction-consistent answer after <=3 slot queries.
This is NOT official Natural Plan exact-answer scoring, a live user study, or a model test.
"""
from __future__ import annotations
from collections import Counter,defaultdict
from dataclasses import dataclass
import argparse,hashlib,json,math,random,re
from itertools import product
from pathlib import Path

DAYS=('Monday','Tuesday','Wednesday','Thursday','Friday')
DRE='|'.join(DAYS)
TRE=r'(?:[01]?\d|2[0-3]):(?:00|30)'
RX=re.compile(rf'({DRE}) during|({TRE}) to ({TRE})')
ALL=('first','spaced','prior','cover','raw_cover')
def digest(x): return int.from_bytes(hashlib.sha256(str(x).encode()).digest()[:8],'big')
def half(t):
 h,m=map(int,t.split(':'));assert m in (0,30);return 2*(h-9)+m//30
def blk(day,a,b): return ((1<<(b-a))-1)<<(DAYS.index(day)*16+a)
def raw_rows(root):
 from calendar_tool import parse
 rows=[]
 for line in (root/'benchmark/questions.jsonl').read_text(encoding='utf-8').splitlines():
  q=json.loads(line); prompt=q['prompt'];cal=parse(prompt)
  body=prompt.rsplit('Here are the existing schedules',1)[1].split('Find a time',1)[0].split('\n\n',1)[0]
  ps=[l.strip() for l in body.splitlines()[1:] if l.strip()]
  marks=[]
  for person in ps:
   mask=0; day=None
   for m in RX.finditer(person):
    if m[1]:day=m[1];continue
    a,b=half(m[2]),half(m[3]);assert 0<=a<b<=16 and day in cal.days
    mask|=blk(day,a,b)
   if not mask:assert re.search('wide open|no meetings|free the entire',person)
   marks.append(mask)
  excl=0
  for day,l,r in cal.restrictions:
   if l<r:excl|=blk(day,(l-540)//30,(r-540)//30)
  w=cal.duration//30
  ss=tuple(DAYS.index(d)*16+j for d in cal.days for j in range(17-w))
  mask0=(1<<w)-1
  public=[s for s in ss if not excl&(mask0<<s)]
  if len(public)!=len(set(public)):raise RuntimeError('duplicate candidate')
  full=[s for s in public if not any(mask0<<s & p for p in marks)]
  # Verify independent per-person bitmap construction against the existing full-view adapter.
  from calendar_tool import format_slot
  assert [format_slot(DAYS[s//16],540+30*(s%16),30*w) for s in full]==list(cal.candidates())
  assert full,'template promises existence: '+q['key']
  # split on canonical anonymized full calendar, not key/label; no labels read
  signature=(cal.days,w,cal.earliest,excl,tuple(sorted(marks)))
  fp=digest(signature)
  hid=digest(('choose-person',q['key']))%len(marks)
  seen=excl
  for i,p in enumerate(marks):
   if i!=hid:seen|=p
  C=tuple(s for s in public if not (mask0<<s)&seen)
  rows.append(dict(key=q['key'],fp=fp,train=fp%10<5,people=len(ps),days=cal.days,w=w,req=cal.earliest,marks=marks,hid=hid,C=C,truth=tuple(full)))
 return rows
@dataclass(frozen=True)
class Observable:
 C:tuple; w:int; req:bool; people:int; days:tuple
def choose_order(ob,banks):
 C=ob.C; w=ob.w
 if not C: return {p:() for p in ALL}
 # All policies receive the same horizon, public candidate list, earliest flag, participants count.
 # Scenario library: calendars of training participants only, same horizon/meeting duration and
 # participant count if possible. Condition on instance's public original existence promise.
 group=banks.get((ob.days,w,ob.people),())
 if len(group)<24:group=banks.get((ob.days,w,None),())
 if not group:group=banks.get((ob.days,None,None),())
 bits=[(1<<w)-1<<s for s in C]
 # f_i = set of training-participant calendars for which slot i would be available
 free=[0]*len(C)
 for si,p in enumerate(group):
  for i,b in enumerate(bits):
   if not b&p:free[i]|=1<<si
 m=[x.bit_count() for x in free]
 prior=sorted(range(len(C)),key=lambda i:(-m[i],C[i]))
 # Marginal counts implicitly ignore cases where every candidate is infeasible;
 # including them in the denominator would not change the ranking.
 idx=set(range(len(C))); covered=0; cov=[]
 while idx:
  i=max(idx,key=lambda j:((free[j]&~covered).bit_count(),m[j],-C[j]))
  cov.append(C[i]);idx.remove(i);covered|=free[i]
 # A training-free heuristic maximizing temporal separation, tie-break earliest.
 spaced=[C[0]]; left=set(C[1:])
 while left:
  s=max(left,key=lambda j:(min(abs(j-k) for k in spaced),-j))
  left.remove(s); spaced.append(s)
 ret={'first':C,'spaced':tuple(spaced),'prior':tuple(C[i] for i in prior),'cover':tuple(cov),'raw_cover':tuple(cov)}
 if ob.req: # safe ready-made earliest certificate: cost is contiguous prefix.
  for mtd in ('spaced','prior','cover'):ret[mtd]=C
 return ret
def certifies(C, w, yes, no, earliest):
 """Verify an *explicit* YES; a failed slot means at least one cell is busy.
 Completeness: tentatively mark cells of any proposed earlier slot free plus
 all positive cells. If no negative interval is fully free, assigning every
 remaining unknown cell busy is a consistent witness for that earlier slot.
 Calendars are assumed stable within the observation revision.
 """
 if not yes:return False
 if not earliest:return True
 m0=(1<<w)-1
 known=0
 for s in yes: known|=m0<<s
 neg=[m0<<s for s in no]
 first=min(yes)
 for s in C:
  if s>=first:break
  hypot=known|(m0<<s)
  if not any(b&hypot==b for b in neg):return False
 return True

def selftest():
 # Feasible set ordered refinements vs exhaustive consistent worlds (<=4 cells).
 audited=0
 for n,w in product((2,3,4),(1,2)):
  if w>n:continue
  C=tuple(range(n-w+1)); m0=(1<<w)-1
  worlds=[]
  for busy in range(1<<n):
   worlds.append({s for s in C if not (m0<<s)&busy})
  for patt in product((-1,0,1),repeat=len(C)):
   yes={s for s,v in zip(C,patt) if v==1};no={s for s,v in zip(C,patt) if v==0}
   compatible=[f for f in worlds if yes<=f and not(f&no)]
   if not compatible:continue
   brute=bool(yes) and all(min(f)==min(yes) for f in compatible)
   assert certifies(C,w,yes,no,True)==brute,(w,C,yes,no)
   audited+=1
 return audited


def shifted(mask, delta):
 out=0
 for day in range(5):
  x=(mask>>(16*day))&65535
  y=(x<<1)&65535 if delta==1 else x>>1
  out|=y<<(16*day)
 return out

def revision_replay(x,orders):
 """Stress arm: v2 is original hidden schedule; construct v1 by +/-30m
 shifted meetings (clipped within each working day). Current contents are
 hidden from the policies. One prior explicit yes is supplied. No API calls.
 """
 if x['req']:return None
 end=x['marks'][x['hid']]
 old=shifted(end,1 if digest(('shift',x['key']))%2 else -1)
 if old==end:return None
 m=(1<<x['w'])-1
 C=x['C']; oldlegal=[s for s in C if not old&(m<<s)]
 if not oldlegal:return None
 receipt=oldlegal[0]; actual=set(x['truth'])
 policies={'retry_prior':(receipt,)+tuple(s for s in orders['prior'] if s!=receipt),'retry_cover':(receipt,)+tuple(s for s in orders['cover'] if s!=receipt),'retry_first':(receipt,)+tuple(s for s in C if s!=receipt),'ignore_prior':orders['prior'],'first':C}
 return dict(was_correct=receipt in actual,probes={name:next(i for i,s in enumerate(order,1) if s in actual) for name,order in policies.items()})

def digest_revision(data):
 ds=[r for r in data if r['revision'] is not None]; d=[r['revision'] for r in ds]
 summary={'cases':len(d),'unverified_reuse_correct_by_chance':sum(v['was_correct'] for v in d),'unverified_reuse_wrong':sum(not v['was_correct'] for v in d),'unverified_reuse_fresh_certificates':0,'methods':{}}
 for name in ('retry_prior','retry_cover','retry_first','ignore_prior','first'):
  summary['methods'][name]={'verified_by_1':sum(v['probes'][name]<=1 for v in d),'verified_by_2':sum(v['probes'][name]<=2 for v in d),'verified_by_3':sum(v['probes'][name]<=3 for v in d),'eventual_queries':sum(v['probes'][name] for v in d)}
 mapped=[{'fp':r['fp'],'pol':{k:{'cert':v} for k,v in r['revision']['probes'].items()}} for r in ds]
 summary['reconfirm_plus_cover_vs_reconfirm_plus_prior']=paired(mapped,'retry_cover','retry_prior')
 summary['reconfirm_plus_prior_vs_ignore_old_receipt']=paired(mapped,'retry_prior','ignore_prior')
 return summary

def run(rows):
 banks=defaultdict(list)
 for x in rows:
  if x['train']:
   for k in ((x['days'],x['w'],x['people']),(x['days'],x['w'],None),(x['days'],None,None)):
    banks[k].extend(x['marks'])
 audits=[]
 for x in rows:
  if x['train']:continue
  C=x['C']; truth=set(x['truth'])
  # No hidden mask/truth is passed to rankers.
  ob=Observable(C,x['w'],x['req'],x['people'],x['days'])
  orders=choose_order(ob,banks)
  assert all(set(seq)==set(C) and len(seq)==len(C) for seq in orders.values())
  audit={'key':x['key'],'fp':str(x['fp']),'w':x['w'],'req':x['req'],'cand':len(C),'valid':len(truth),'pol':{}}
  for name,seq in orders.items():
   seen=set(); legal=None; cert=None; exact=None
   for j,s in enumerate(seq,1):
    seen.add(s)
    if s in truth and legal is None:
     legal=j
     # If immediately reported, is it correct in hindsight? It need not be certified.
     exact=not ob.req or s==min(truth)
    valid_seen=seen&truth
    if certifies(C,ob.w,valid_seen,seen-truth,ob.req):
     cert=j;break
   assert cert is not None
   audit['pol'][name]={'legal':legal,'cert':cert,'first_feasible_is_required':exact}
  audit['revision']=revision_replay(x,orders)
  audits.append(audit)
 return audits
def paired(data,a,b,cap=3):
 # One masked participant per source question. Bootstrap canonical-question clusters.
 d=defaultdict(list)
 for r in data:d[r['fp']].append(int(r['pol'][a]['cert']<=cap)-int(r['pol'][b]['cert']<=cap))
 vals=[(sum(v),len(v)) for v in d.values()]
 if not vals:return None
 rng=random.Random(92315); sims=[]
 for j in range(4000):
  choices=rng.choices(vals,k=len(vals));sims.append(100*sum(s for s,n in choices)/sum(n for s,n in choices))
 sims.sort()
 gain=sum(r['pol'][a]['cert']<=cap<r['pol'][b]['cert'] for r in data);loss=sum(r['pol'][b]['cert']<=cap<r['pol'][a]['cert'] for r in data)
 return dict(gain=gain,loss=loss,pp=round(100*(gain-loss)/len(data),2),ci95_pp=[round(sims[99],2),round(sims[3899],2)])
def describe(data):
 return dict(n=len(data),sources=len({r['fp'] for r in data}),by_method={a:dict(verified_hits={str(cap):sum(r['pol'][a]['cert']<=cap for r in data) for cap in [1,2,3,5]},legal_hits3=sum(r['pol'][a]['legal']<=3 for r in data),first_legal_wrong_objective=sum(not r['pol'][a]['first_feasible_is_required'] for r in data),total_probes_to_cert=sum(r['pol'][a]['cert'] for r in data)) for a in ALL},cover_vs_first=paired(data,'cover','first'),cover_vs_prior=paired(data,'cover','prior'))
def main():
 p=argparse.ArgumentParser(description=__doc__);p.add_argument('--root',type=Path,default=Path(__file__).resolve().parent);p.add_argument('--out',type=Path);p.add_argument('--rows',type=Path);args=p.parse_args()
 import sys;sys.path.insert(0,str(args.root.resolve()))
 rows=raw_rows(args.root); train=[r for r in rows if r['train']]; data=run(rows)
 assert not (set(str(r['fp']) for r in train)&set(r['fp'] for r in data))
 counts={'version':3,'revision_stress':digest_revision(data),'tiny_world_cases_checked':selftest(),'all_public':len(rows),'train_n':len(train),'train_sources':len({r['fp'] for r in train}),'test_n':len(data),'groups':{}}
 for label,group in [('all',data),('any_slot',[r for r in data if not r['req']]),('earliest',[r for r in data if r['req']]),('any_with_options',[r for r in data if not r['req'] and r['cand']>1]),('any_width2',[r for r in data if not r['req'] and r['w']==2])]:
  counts['groups'][label]=describe(group)
 out=json.dumps(counts,ensure_ascii=False,indent=2,sort_keys=True)+'\n'
 if args.out:args.out.write_text(out,encoding='utf-8')
 if args.rows:args.rows.write_text(''.join(json.dumps(r,separators=(',',':'))+'\n' for r in data),encoding='utf-8')
 print(out)
if __name__=='__main__':main()
