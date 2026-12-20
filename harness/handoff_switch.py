"""Interrupt a voluntary reschedule after each operation. The old alarm remains valid."""
from itertools import product
from tempfile import TemporaryDirectory

from handoff import Alarm, Pair, publish, effects
from rolling_replay import save


def switch_cases():
    rows = []
    with TemporaryDirectory(prefix="simon06_switch_") as folder, Pair(folder) as p:
        for order,cut,down in product(("activate_first","stage_first"),range(4),(False,True)):
            i = len(rows)
            job = f"postpone-{i}"
            t = i*100
            old = Alarm(job,1,t+50,t+50)
            new = Alarm(job,2,t+60,t+60)
            publish(p.sink,old)
            p.arm(old)
            operations = ("publish","A","B") if order=="activate_first" else ("A","B","publish")
            for step in operations[:cut]:
                if step=="publish":
                    if not publish(p.sink,new,postpone_from=old.rev):
                        raise RuntimeError("unexpected refusal to defer")
                else:
                    p.arm(new,(step,))
            if down:
                p.stop(("A",))
            p.call("tick",t+50)
            p.call("tick",t+60)
            if down:
                p.start(("A",))
                p.call("tick",t+65)
            log = effects(p.sink,job)
            assert len(log)<=1 and not any(r[3] for r in log)
            rows.append(dict(order=order,steps=cut,down=int(down),
                             accepted=" ".join(str(r[0]) for r in log),missed=int(not log),
                             duplicate=0))
        # Boundary interleaving: old notification wins just before the attempted switch.
        for guarded in (False,True):
            t = len(rows)*100
            job = f"boundary-{t}"
            old,new = Alarm(job,1,t+50,t+50),Alarm(job,2,t+60,t+60)
            publish(p.sink,old)
            p.arm(old)
            p.arm(new)
            p.call("tick",t+50)
            changed = publish(p.sink,new,postpone_from=1 if guarded else None)
            assert changed != guarded
            p.call("tick",t+60)
            log = effects(p.sink,job)
            rows.append(dict(order="check_sent" if guarded else "version_only",
                             steps=3,down=0,accepted=" ".join(str(r[0]) for r in log),
                             missed=int(not log),duplicate=max(0,len(log)-1)))
    return rows


if __name__=="__main__":
    rows = switch_cases()
    save("handoff_switch.csv",rows)
    for r in rows:
        print(r)
