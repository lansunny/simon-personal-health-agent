"""Real worker processes, simulated effects. Keep the virtual grid and wall probes separate."""
from contextlib import nullcontext
from itertools import product
from statistics import median
from tempfile import TemporaryDirectory
from time import perf_counter, sleep

from handoff import Alarm, Pair, effects, exclusive, publish, wall_ms
from rolling_replay import OUT, save

STORAGE = ("solo","shared","split")
FAULTS = ("A_exit","B_exit","both_exit","A_file","B_file","receiver")
MODES = ("plain","dedup","guarded")


def scenario(pair, storage, fault, recover, offset, onset=45):
    # Both targets see the same fault, after durable registration.
    alarms = [Alarm(f"{fault}-{onset}-{recover}-{t}",1,offset+t,offset+60) for t in (50,60)]
    for alarm in alarms:
        publish(pair.sink, alarm)
        pair.arm(alarm)
    down = [k for k in pair.roles if fault in (k+"_exit","both_exit")]
    file = pair.sink if fault=="receiver" else pair.files.get(fault[0]) if fault.endswith("_file") else None
    for t in range(50,onset,5):
        pair.call("tick",offset+t)
    if down:
        pair.stop(down)
    def tick(t):
        replies = pair.call("tick",offset+t)
        for k, result in replies.items():
            blocked = file is not None and t < recover and file in (pair.sink, pair.files[k])
            if blocked and t in (50,60) and result != "locked":
                raise RuntimeError((fault, t, k, result))
    with exclusive(file) if file else nullcontext():
        for t in range(max(onset,50),recover,5):
            tick(t)
    if down:
        pair.start(down)
    for t in range(recover,76,5):
        tick(t)
    for a in alarms:
        log = effects(pair.sink, a.job)
        assert len(log) <= 1 and all(not row[3] for row in log)
        first = log[0][2] if log else None
        assert not log or a.target <= first <= a.limit
        yield dict(storage=storage, fault=fault, onset=onset, recover=recover, target=a.target-offset,
                   receipts=len(pair.roles), effect=None if not log else first-offset,
                   missed=int(not log), late_target=int(not log or first>a.target),
                   delay=None if not log else first-a.target, duplicates=max(0,len(log)-1))


def grid():
    rows = []
    for storage in STORAGE:
        with TemporaryDirectory(prefix="simon06_") as folder, Pair(folder,storage) as p:
            cases = [("none",45,5)] + list(product(FAULTS,(45,55),(10,15,20)))
            for i,(fault,onset,duration) in enumerate(cases):
                rows.extend(scenario(p,storage,fault,onset+duration,100*i,onset))
    return rows


def races():
    rows = []
    for mode in MODES:
        with TemporaryDirectory(prefix="simon06_race_") as root, Pair(root,mode=mode) as p:
            for n,kind in enumerate(("simultaneous","after_accept","cancel","replace","offline_old")):
                t = 100*n+10
                alarm = Alarm(kind,1,t,t+20)
                publish(p.sink,alarm)
                p.arm(alarm)
                if kind=="simultaneous":
                    p.call("hold",t)
                    p.call("resume",t)
                elif kind=="after_accept":
                    # A is the only caller to the receiver before the crash.
                    p.stop(("A",),"after_accept",t)
                    p.call("tick",t+5)
                    p.start(("A",))
                    p.call("tick",t+10)
                else:
                    if kind=="offline_old":
                        p.stop(("B",))
                    else:
                        held = p.call("hold",t)
                        assert set(held.values()) == {1}
                    revised = Alarm(kind,2,t+10,t+25)
                    publish(p.sink,revised,active=kind!="cancel")
                    if kind=="offline_old":
                        p.arm(revised,("A",))
                        p.start(("B",))
                    else:
                        p.call("resume",t+5)
                        if kind=="replace":
                            p.arm(revised)
                    p.call("tick",t+10)
                p.call("tick",t+15)
                log = effects(p.sink,kind)
                versions = [r[0] for r in log]
                required = [] if kind=="cancel" else [2] if kind in ("replace","offline_old") else [1]
                stale = sum(r[3] for r in log)
                duplicates = len(log)-len(set(versions))
                if mode=="guarded":
                    assert versions == required, (kind,log)
                rows.append(dict(mode=mode, kind=kind, effects=len(log), stale=stale, duplicates=duplicates,
                                 missing=len(set(required)-set(versions)), versions=" ".join(map(str,sorted(versions)))))
    return rows


def live(repeats=4):
    rows = []
    for fault in ("standby","restart","restart_late","receiver_lock"):
        with TemporaryDirectory(prefix="simon06_wall_") as folder, Pair(folder,realtime=True) as p:
            for i in range(repeats):
                job = fault + str(i)
                target = wall_ms()+900
                a = Alarm(job,1,target,target+2000)
                publish(p.sink,a)
                receipts = p.arm(a)
                ack = wall_ms()
                if ack>=target:
                    raise RuntimeError("setup slower than lead time")
                restart = None
                if fault=="standby":
                    p.stop(("A",))
                elif fault in ("restart","restart_late"):
                    p.stop(p.roles)
                    if fault=="restart_late":
                        sleep(max(0,(target+100-wall_ms())/1000))
                    start = perf_counter()
                    p.start(p.roles)
                    restart = round((perf_counter()-start)*1000,2)
                else:
                    with exclusive(p.sink):
                        sleep(max(0,(target+150-wall_ms())/1000))
                # No tick commands. Sleep through the scheduled instant.
                sleep(max(0,(target+60-wall_ms())/1000))
                log = effects(p.sink,job)
                while not log and wall_ms() < a.limit+100:
                    sleep(.02)
                    log = effects(p.sink,job)
                if fault=="standby":
                    p.start(("A",))
                sleep(.05)
                log = effects(p.sink,job)
                assert len(log)<=1 and all(r[2]>=target and not r[3] for r in log)
                rows.append(dict(fault=fault, run=i+1, ack_lead_ms=target-ack,
                                 primary_pid=receipts["A"][2], standby_pid=receipts["B"][2],
                                 owner=log[0][1] if log else "", restart_ms=restart,
                                 offset_ms=log[0][2]-target if log else None, missed=int(not log)))
    return rows


def report(rows, race, real):
    out = ["# 实验 06 · 进程中断与备用接管", "",
           "## 真实子进程，虚拟分钟", "",
           "每行 37 次。故障始于第 45 或 55 分钟，持续 10、15 或 20 分钟。最后允许执行的时刻为第 60 分钟。"
           "错过目标包含最终未执行。四类缺失按原因分开计数。", "",
           "| 计时器 | 目标 | 错过目标 | 最终未执行 | 仅一个进程退出 | 双退出 | 计时器库锁定 | 接收端锁定 |",
           "|---|---:|---:|---:|---:|---:|---:|---:|"]
    for store,t in product(STORAGE,(50,60)):
        part = [r for r in rows if r["storage"]==store and r["target"]==t]
        lost = [r["fault"] for r in part if r["missed"]]
        nums = [sum(r["late_target"] for r in part),len(lost),
                lost.count("A_exit")+lost.count("B_exit"),lost.count("both_exit"),
                lost.count("A_file")+lost.count("B_file"),lost.count("receiver")]
        out.append(f"| {store} | {t} | "+" | ".join(map(str,nums))+" |")
    out.extend(["","## 双进程分库 · 单独比较故障时序", "",
                "| 故障起点 | 目标 | 已收到两份回执 | 错过目标 | 最终未执行 |",
                "|---:|---:|---:|---:|---:|"])
    for onset,t in product((45,55),(50,60)):
        part = [r for r in rows if r["storage"]=="split" and r["target"]==t
                and r["onset"]==onset and r["fault"]!="none"]
        out.append(f"| {onset} | {t} | {sum(r['receipts']==2 for r in part)} | "
                   f"{sum(r['late_target'] for r in part)} | {sum(r['missed'] for r in part)} |")
    out.extend(["","## 发送竞态与版本变更 · 每种接收端 5 例","",
                "| 模式 | 效果记录 | 重复 | 已失效版本 | 缺少预期版本 |",
                "|---|---:|---:|---:|---:|"])
    for mode in MODES:
        vals = [sum(r[k] for r in race if r["mode"]==mode) for k in
                ("effects","duplicates","stale","missing")]
        out.append(f"| {mode} | "+" | ".join(map(str,vals))+" |")
    out.extend(["","## 实时时钟 · 毫秒", "",
                "计时器由工作进程独立轮询。记录接收端在写事务内通过校验的时间减去计划时间，仅汇总成功接受的动作。"
                "接收端锁定组计划在到点后 150 毫秒解除。","",
                "| 条件 | 运行 | 未执行 | 最小偏移 | 中位偏移 | 最大偏移 | 重启耗时中位数 |",
                "|---|---:|---:|---:|---:|---:|---:|"])
    for fault in ("standby","restart","restart_late","receiver_lock"):
        part = [r for r in real if r["fault"]==fault]
        offsets = [r["offset_ms"] for r in part if not r["missed"]]
        starts = [r["restart_ms"] for r in part if r["restart_ms"] is not None]
        vals = [min(offsets),median(offsets),max(offsets)] if offsets else ["—"]*3
        vals.append(round(median(starts),2) if starts else "—")
        out.append(f"| {fault} | {len(part)} | {len(part)-len(offsets)} | "+" | ".join(map(str,vals))+" |")
    out.extend(["","仅限本机临时 SQLite 与模拟动作。虚拟分钟回放不计启动耗时，实测毫秒结果随环境变化。"])
    return "\n".join(out)+"\n"


if __name__ == "__main__":
    data = grid()
    save("handoff_grid.csv",data)
    racing = races()
    save("handoff_races.csv",racing)
    probes = live()
    save("handoff_live.csv",probes)
    text = report(data,racing,probes)
    (OUT/"handoff_report.md").write_text(text,encoding="utf-8")
    print(text)
