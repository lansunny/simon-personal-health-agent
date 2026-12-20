"""Offline demonstration with synthetic plans. No API keys, no live reminders."""
from argparse import ArgumentParser
from tempfile import TemporaryDirectory

from handoff import Pair, effects
from harness import schedule
from portfolio import CORNER, describe, simulate, window
from portfolio_replay import BUSY, case_at, clock


def demo(budget):
    with TemporaryDirectory(prefix="simon_demo_") as folder, Pair(folder) as pair:
        run(pair, budget)


def run(p, budget):
    first = schedule(p, "portfolio", 1, case_at(50), 0)
    original = first.advice
    case = case_at(50,BUSY[1])
    now = 10
    updated = schedule(p, "portfolio", 2, case, now, budget, previous=first.alarm)
    revised = updated.advice
    print("Simon Harness | 三项目标 · 合成日历 · 本地模拟")
    print("14:00 论文、面试、出行材料共用一台设备。原提醒点",clock(original.alert_at))
    print("14:10 收到会议变更，14:55 至 15:55 无法确认。")
    old_loss = simulate(case,original.witness,original.alert_at,CORNER)[0]
    print(f"原计划在更新后的最坏情形下损失 {old_loss} 分，撤回原建议。")
    print(f"节点预算 {budget}，实际扩展 {revised.expanded}，可验证的提醒点 {clock(revised.alert_at)}")
    print("范围内已证最晚" if revised.exact else "尚未证实这是最后机会，保留更早提醒")
    print(describe(case,revised.witness))
    reference = window(case,now,(CORNER,))
    print("事后枚举核对，最晚可行时刻",clock(reference.last_safe))
    assert old_loss>0 and revised.alert_at<=reference.last_safe
    assert simulate(case,revised.witness,revised.alert_at,CORNER)[0]==0
    if updated.blockers:
        raise RuntimeError("insufficient timer coverage")
    print("两份持久化回执已登记。共同故障仍包括",list(updated.common_failures))
    p.stop(("A",))
    p.call("tick",updated.alarm.target)
    p.start(("A",))
    p.call("tick",first.alarm.target)
    log = effects(p.sink,"portfolio")
    if log != [(2,"B",updated.alarm.target,0)]:
        raise RuntimeError(f"unexpected receipts {log}")
    print(f"{clock(log[0][2])} 主进程已退出，备用 B 接管。重启后旧版本未生效，模拟提醒共 {len(log)} 次。")
    print("没有调用模型、发送真实通知或执行提交。")


if __name__=="__main__":
    parser = ArgumentParser()
    parser.add_argument("--budget",type=int,default=64)
    demo(parser.parse_args().budget)
