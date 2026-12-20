"""One local walk-through of offline Simon capabilities; no scheduler or external provider."""
import argparse
import json
from dataclasses import asdict
from pathlib import Path
from tempfile import TemporaryDirectory

from handoff_cert import Contract
from phase1_resource_revision import OBS, declared_jobs
from phase1_stage_start import StageLedger
from phase1_wait_gate import Action, Epoch, Evidence
from phase1_wait_token import WaitStore


def same_head(left, right):
    keys = ("scope", "active_plan_rev", "active_plan_hash", "active_starts")
    if any(left[k] != right[k] for k in keys):
        raise RuntimeError("两套本地台账计划不一致，本演示停止")
    return left


def scenario(base, mode="normal"):
    """Caller supplies a new, empty directory; scenario uses only simulated facts."""
    if mode not in {"normal", "missing-sample", "missing-review", "superseded-evidence"}:
        raise ValueError("unknown scenario")
    if any(Path(base).iterdir()):
        raise ValueError("demo requires an empty directory")
    w, stages = WaitStore(base, seed=True), StageLedger(base, seed=True)
    action = Action("A-execution-notice-v1", "A", "execution")
    events = []

    def head():
        return same_head(w.inspect(), stages.inspect())

    def record(t, event, **facts):
        events.append(dict(tick=t, event=event, **facts))

    def must(actual, expected):
        if actual != expected:
            raise RuntimeError(f"验收失败: {actual!r} != {expected!r}")
        return actual

    def resource(eid, kind, t, args):
        # Both real local ledgers consume the same envelope. This is deterministic
        # fanout in this demonstration, NOT a cross-ledger atomic transaction.
        result = []
        for receiver in (w, stages):
            receiver.post(eid, kind, t, args)
            must(receiver.drain(), True)
            receipt = receiver.inspect()["durable_resource_receipts"][-1]
            must(receipt["eid"], eid)
            result.append(receipt)
        must(result[0], result[1])
        head()
        return result[0]

    def observe(t, generation, slots=(2, 3)):
        h = head()
        return w.observe(Evidence(Epoch(action, h["active_plan_rev"], h["active_plan_hash"], t, generation),
                                  Contract(1, 3, t, 0, 0, 5, 8, True),
                                  "unknown", frozenset(slots), True))

    def stage(eid, t, kind):
        h = head()
        stages.request(eid, t, "A", kind, head=(h["active_plan_rev"], h["active_plan_hash"]))
        must(stages.drain(), True)
        r = stages.evidence()[1][-1]
        must(r["eid"], eid)
        return r["status"]

    def notes():
        return len(w.report()["simulated_notes"])

    first = head()
    before = first["active_starts"]["A"][1]
    incoming = next(j for j in declared_jobs() if j.key == "C")
    proposal = resource("add-C", "resource_admit", 0, dict(job=asdict(incoming), base_rev=0, observation_id=OBS))
    must(proposal["status"], "candidate_accepted")
    candidate = proposal["candidate_rev"]
    record(0, "紧急任务 C 生成候选方案；尚未切换", candidate=candidate,
           active=head()["active_plan_rev"], A_execution=before)
    if mode != "missing-review":
        record(0, "模拟台账记录 A 开始审核", result=must(stage("A-review", 0, "review"), "simulated_start_recorded"))
    must(observe(1, 0), "WAIT")
    status, old = w.arm(action, 1)
    must(status, "ARMED")
    record(1, "按旧计划登记等待", due=w.report()["tokens"][-1][1])
    activated = resource("activate-C", "resource_activate", 2, dict(candidate_rev=candidate, observation_id=OBS))
    must(activated["status"], "activated")
    after = head()["active_starts"]["A"][1]
    must((before, after), (5, 6))
    record(2, "新计划生效；A 的模拟执行预约顺延",
           active=head()["active_plan_rev"], old_tick=before, new_tick=after)
    stale = must(w.wake(old, 2), "STALE_PLAN")
    must(notes(), 0)
    record(2, "旧定时器到点，凭证作废", result=stale, local_intents=notes())
    must(observe(2, 1), "WAIT"); status, new = w.arm(action, 2)
    must(status, "ARMED")
    if old == new: raise RuntimeError("新旧凭证不应相同")
    record(2, "依据新计划重新登记等待", due=w.report()["tokens"][-1][1])
    # Reopen prior SQLite state to stand in for a worker restart.
    w = WaitStore(base)
    missing = must(w.wake(new, 3), "FRESH_OBSERVATION_REQUIRED")
    must(notes(), 0)
    record(3, "工作器重开；缺少此刻新观测，保持不动", result=missing, local_intents=notes())
    if mode != "missing-sample":
        must(observe(3, 1), "NOW_ONLY")
        must(w.wake(new, 3), "LOCAL_NOTE")
        w = WaitStore(base)
        replay = must(w.wake(new, 3), "LOCAL_NOTE")
        must(notes(), 1)
        record(3, "新观测核验通过；重复唤醒只返回同一笔本地意向", replay=replay, local_intents=notes())
        if mode == "superseded-evidence":
            current = must(observe(3, 2, slots=()), "NO_ROBUST_SLOT")
            old_receipt = must(w.wake(new, 3), "LOCAL_NOTE")
            record(3, "新观测已撤销所有可用时刻；旧回执仅代表过去，不提出模拟开工请求",
                   current=current, historical_receipt=old_receipt, local_intents=notes())
        else:
            record(before, "旧预约时间提前尝试，模拟台账拒绝",
               result=must(stage("A-too-early", before, "execute"), "not_scheduled_now"))
            expected = "no_elapsed_simulated_review" if mode == "missing-review" else "simulated_start_recorded"
            record(after, "按当前预约独立核对前置审核与资源后，记录模拟阶段结果",
               result=must(stage("A-at-reserved-slot", after, "execute"), expected))
    else:
        record(3, "没有新观测，不提交下一阶段模拟请求", local_intents=notes())
    starts, receipts = stages.evidence()
    executions = sum(r[0:2] == ("A", "execute") for r in starts)
    must(executions, int(mode == "normal"))
    return dict(mode=mode, events=events, summary=dict(
        active_revision=head()["active_plan_rev"], local_intents=notes(),
        recorded_execution_starts=executions, simulated_stage_receipts=len(receipts),
        external_calls=0), boundary="一个虚拟刻为五分钟。两套本地 SQLite 台账对照同一计划；没有外部通知、实际开工或跨库事务。")


def main():
    p = argparse.ArgumentParser(description="Simon 本地验收：改计划之后，旧定时器还能做什么？")
    p.add_argument("--scenario", choices=("normal", "missing-sample", "missing-review", "superseded-evidence"), default="normal")
    p.add_argument("--json", action="store_true", help="输出机器可读的过程和统计")
    args = p.parse_args()
    with TemporaryDirectory() as base:
        result = scenario(base, args.scenario)
    if args.json:
        print(json.dumps(result, ensure_ascii=False)); return
    print("Simon 验收：紧急任务插入后，A 能不能按旧预约执行？")
    for row in result["events"]:
        print(f"第 {row['tick']} 刻｜{row['event']}：" +
              "，".join(f"{k}={v}" for k, v in row.items() if k not in {"event", "tick"}))
    summary=result["summary"]
    print(f"结果：{summary['local_intents']} 笔本地意向，{summary['recorded_execution_starts']} 次模拟开工，0 次外部调用。")
    print(result["boundary"])


if __name__ == "__main__":
    main()
