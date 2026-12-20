"""Replay real DeepSeek proposals as new busy intervals in a synthetic Monday workload."""
from collections import Counter
from tempfile import TemporaryDirectory
from calendar_tool import SLOT, parse, minutes
from deepseek_calendar import read as load, sample
from harness import schedule, verify, trace
from handoff import Pair
from portfolio import CORNER, window
from portfolio_replay import case_at
from rolling_replay import save


def bench():
    questions,proposals=sample()
    pending=[]
    with TemporaryDirectory(prefix="simon_flow_") as folder, Pair(folder) as pair:
        for key,p in proposals.items():
            tool=parse(questions[key]["prompt"])
            candidate=verify(tool,p["answer"])
            match=SLOT.fullmatch(candidate.value.strip())
            if not match:
                raise ValueError("No verified proposal for "+key)
            day,start,end=match.groups()
            # Hypothetical user accepts this schedule. No actual calendars are changed.
            busy=((minutes(start)-540,minutes(end)-540),) if day=="Monday" else ()
            base=case_at(50)
            changed=case_at(50,busy)
            old=schedule(pair,key,1,base,0)
            new=schedule(pair,key,2,changed,0,previous=old.alarm)
            exact=window(changed,0,(CORNER,)).alert_at
            pending.append(dict(key=key,proposal=p["answer"],issue=candidate.reason,
                source=candidate.source,meeting=candidate.value,before=old.alarm.target,
                target=new.alarm.target,oracle=exact,status=new.status))
        pair.stop(("A",))
        for t in sorted(set(r["target"] for r in pending)):
            pair.call("tick",t)
        pair.start(("A",))
        pair.call("tick",100)
        for r in pending:
            logs=trace(pair,r["key"])
            r.update(effects=len(logs),old_effects=sum(a[0]!=2 for a in logs),
                     timely=int(logs==[(2,"B",r["target"],0)] and r["target"]<=r["oracle"]))
    return pending


if __name__=="__main__":
    rows=bench()
    save("agent_flow.csv",rows)
    print(len(rows),Counter(r["source"] for r in rows),Counter(r["status"] for r in rows))
    print("earlier",sum(r["target"]<r["before"] for r in rows),
          "exact",sum(r["target"]==r["oracle"] for r in rows),
          "distinct times",Counter(r["target"] for r in rows),
          "timely",sum(r["timely"] for r in rows),
          "stale",sum(r["old_effects"] for r in rows))
