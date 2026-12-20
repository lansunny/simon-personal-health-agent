"""Check coverage for a declared list of single failure events, independent of replay."""
import csv
from itertools import product
from tempfile import TemporaryDirectory

from handoff import Alarm, Pair, publish
from handoff_replay import STORAGE, FAULTS
from rolling_replay import OUT, save

SCOPES = {
    "one_worker": ("A_exit","B_exit"),
    "one_worker_or_timer": ("A_exit","B_exit","A_file","B_file"),
    "include_receiver": ("A_exit","B_exit","A_file","B_file","receiver"),
    "all": FAULTS,
}


def blockers(storage, owner):
    events = {owner+"_exit", owner+"_file", "receiver", "both_exit"}
    if storage=="shared":
        events.update(("A_file","B_file"))
    return events


def uncovered(storage, alarm, receipts, scope):
    """Return possible common failures before knowing which event will occur."""
    if storage not in STORAGE or scope not in SCOPES:
        raise ValueError("unsupported failure model")
    live = [k for k in ("A","B") if k in receipts and receipts[k][:2]==(k,alarm)
            and (k=="A" or storage!="solo")]
    missing = set(SCOPES[scope])
    if len({receipts[k][2] for k in live}) < len(live):
        return missing  # Two different roles in the same process do not count.
    for k in live:
        missing.intersection_update(blockers(storage,k))
    return missing


def audit():
    with (OUT/"handoff_grid.csv").open(encoding="utf-8-sig",newline="") as f:
        rows = list(csv.DictReader(f))
    keys = {(r["storage"],r["fault"],int(r["onset"]),int(r["recover"]),int(r["target"])) for r in rows}
    expected = {(s,f,o,o+d,t) for s,f,o,d,t in product(STORAGE,FAULTS,(45,55),(10,15,20),(50,60))}
    expected.update((s,"none",45,50,t) for s,t in product(STORAGE,(50,60)))
    assert keys==expected and len(keys)==len(rows)
    results = []
    for storage in STORAGE:
        with TemporaryDirectory(prefix="simon06_check_") as root, Pair(root,storage) as p:
            a = Alarm("scope-test",1,60,60)
            publish(p.sink,a)
            receipts = p.arm(a)
            for scope,faults in SCOPES.items():
                common = uncovered(storage,a,receipts,scope)
                part = [r for r in rows if r["storage"]==storage and r["fault"] in faults
                        and r["target"]=="60"]
                for r in part:
                    assert bool(int(r["missed"])) == (r["fault"] in common and int(r["recover"])>60)
                results.append(dict(storage=storage, scope=scope, receipts=len(receipts),
                                    common=" ".join(sorted(common)), covered=int(not common),
                                    runs=len(part), missed=sum(int(r["missed"]) for r in part)))
    for r in rows:
        roles = ("A",) if r["storage"]=="solo" else ("A","B")
        outage = all(r["fault"] in blockers(r["storage"],role) for role in roles)
        t = int(r["target"])
        if outage and int(r["onset"]) <= t < int(r["recover"]):
            t = int(r["recover"])
        assert r["effect"] == (str(t) if t<=60 else "")
        assert int(r["late_target"]) == (t>int(r["target"]))
        assert int(r["missed"]) == (t>60)
        assert int(r["duplicates"])==0
    return results


if __name__=="__main__":
    records = audit()
    save("handoff_scope.csv",records)
    for row in records:
        print(row)
