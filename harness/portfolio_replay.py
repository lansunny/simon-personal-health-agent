"""Reproducible three-goal experiment. Runs without networks, clocks or user data."""
import csv
from dataclasses import replace
from itertools import product
from pathlib import Path
from statistics import mean as avg

from portfolio import (Case, Goal, WORLDS, SHIFT, OUTSIDE, METRICS, PRIOR, evaluate, CORNER, advise,
                       bound, select, simulate, window, independent, mean, cvar,
                       dro, describe, plans)

BASE = (
    Goal("论文", 170, 15, 20, 45, 100, 20),
    Goal("面试", 195, 10, 25, 50, 65, 12),
    Goal("出行", 215, 10, 15, 35, 40, 8),
)
BUSY = ((), ((55, 115),), ((20, 90),), ((40, 70), (105, 140)))


def case_at(slack, busy=(), device=0, discount=1, spacing=0):
    goals = tuple(replace(g, deadline=g.deadline + slack + i * spacing,
                          quality=g.quality // discount) for i, g in enumerate(BASE))
    return Case(goals, busy, device)


def clock(t):
    return "无" if t is None else f"{14 + t // 60:02}:{t % 60:02}"


def record(table, name):
    runs = [x for x in table if x["strategy"] == name]
    def value(k):
        return avg(x[k] for x in runs)
    return (f"| {name} | {value('avg_loss'):.2f} | {value('shift_loss'):.2f} | "
            f"{value('tail'):.2f} | {value('regret'):.2f} | {value('hard_worst'):.2f} | "
            f"{sum(x['extra_hard'] > 0 for x in runs)} |")


def example():
    prev = case_at(50)
    current = case_at(50, BUSY[1])
    before = window(prev)
    after = window(current, now=10)
    late = window(current, now=35)
    sent = after.alert_at
    entry = select(current, evaluate(current, sent))[0]["损失优先"]
    result = ["## 同一场会议，在三个时刻产生不同决策", "",
              f"- 14:00 三个目标同时待处理。分别算再取最早，得到 {clock(independent(prev))}。"
              f"共享设备排队后，最后提醒点为 **{clock(before.last_safe)}**。",
              f"- 14:10 得知 14:55–15:55 的会议。最后提醒提前至 **{clock(sent)}**，"
              f"再晚 5 分钟，最坏硬损失由 0 升到 {bound(current, sent + 5)}。",
              f"- 若 14:35 才得知同一场会议，应在 {clock(late.alert_at)} 立即提示。"
              f"最坏硬损失至少 {late.minimum_loss} 分，维持这一最小值最迟到 {clock(late.last_best)}。"
              "此时只展示取舍，不能替用户放弃任何目标。", "",
              f"按 {clock(sent)} 发出一次组合提醒并得到逐项批准时的候选安排如下。", "",
              describe(current, entry.plan), "",
              "| 模拟情景 | 任务 | 环节 | 开始 | 结束 | 截止 |",
              "|---|---|---|---|---|---|"]
    for w in (WORLDS[2], WORLDS[3], WORLDS[5]):
        trace = []
        simulate(current, entry.plan, sent, w, trace)
        for i, phase, start, end in trace:
            g = current.goals[i]
            result.append(f"| {w.name} | {g.name} | {phase} | {clock(start)} | "
                          f"{clock(end)} | {clock(g.deadline)} |")
    result.extend(["", "### 错过全保窗口时，给用户看的取舍", "",
                   "下表在 14:35 计算，各行按同一计划在六个环境下回放。损失分是演示设定。", "",
                   "| 策略 | 最坏硬损失 | 平均总损失 | 计划 |", "|---|---:|---:|---|"])
    for name, r in select(current, evaluate(current, 35))[0].items():
        result.append(f"| {name} | {max(r.hard)} | {mean(r.loss):.2f} | {describe(current, r.plan)} |")
    result.extend(["", "### 把时延和云端故障叠加后", "",
                   f"会议出现前应把 {clock(before.last_safe)} 提前到 {clock(advise(prev)[0].last_safe)}。"
                   f"加入会议后，最后提醒为 {clock(advise(current, 10)[0].last_safe)}。"
                   "下表固定在 14:35 才收到日历更新，仅改变面试失约的损失权重。", "",
                   "| 面试权重 | 最坏硬损失 | 最迟维持当前损失的时刻 | 待用户确认的取舍 |",
                   "|---:|---:|---|---|"])
    for weight in (65, 500):
        revised = replace(current, goals=tuple(replace(g, miss=weight) if i == 1 else g
                                               for i, g in enumerate(current.goals)))
        timing, p = advise(revised, 35)
        result.append(f"| {weight} | {timing.minimum_loss} | {clock(timing.last_best)} | {describe(revised, p)} |")
    return result


def save_csv(path, records):
    with path.open("w", newline="", encoding="utf-8-sig") as f:
        writer = csv.DictWriter(f, fieldnames=list(records[0]))
        writer.writeheader()
        writer.writerows(records)


def main():
    runs, timings, raw = [], [], []
    radius_test = {0.0: [], 0.05: [], 0.1: [], 0.2: [], 0.5: [], 1.0: []}
    for slack, busy, device, spacing in product((-25, 0, 20, 50, 80), BUSY, (0, 55), (0, 80)):
        case = case_at(slack, busy, device, spacing=spacing)
        key = f"S{slack}_B{BUSY.index(busy)}_D{device}_G{spacing}"
        w = window(case)
        strict, recommended = advise(case)
        separate = independent(case)
        timings.append(dict(case=key, spacing=spacing, safe=w.last_safe, alert=w.alert_at, best_until=w.last_best,
                            min_hard=w.minimum_loss, separate=separate,
                            corner_safe=strict.last_safe, corner_alert=strict.alert_at,
                            corner_min=strict.minimum_loss, corner_best=strict.last_best,
                            corner_at_old_alert=bound(case, w.alert_at, (CORNER,)),
                            suggestion=describe(case, recommended) if recommended else "无可用退路",
                            hard_at_separate=bound(case, separate),
                            hard_at_alert=bound(case, w.alert_at)))
        # All seven policies receive the same decision instant and observations.
        for discount in (1, 2):
            case = case_at(slack, busy, device, discount, spacing)
            rows = evaluate(case, w.alert_at)
            picks, oracle = select(case, rows)
            for name, r in picks.items():
                worst = max(r.hard)
                total = r.loss
                regret = max(x - y for x, y in zip(total, oracle))
                runs.append(dict(case=key, discount=discount, strategy=name,
                                 alert=w.alert_at, hard_worst=worst, extra_hard=worst-w.minimum_loss,
                                 avg_loss=mean(total), shift_loss=mean(total, SHIFT),
                                 worst_total=max(total), tail=round(cvar(total), 6),
                                 tv=round(dro(total), 6), regret=regret,
                                 outside_hard=simulate(case, r.plan, w.alert_at, OUTSIDE)[0],
                                 plan=describe(case, r.plan)))
                for i, world in enumerate(WORLDS):
                    raw.append(dict(case=key, discount=discount, strategy=name,
                                    world=world.name, prior=PRIOR[i], shift=SHIFT[i],
                                    hard=r.hard[i], loss=total[i], oracle=oracle[i]))
            for radius, scores in radius_test.items():
                r = min(rows, key=lambda x: (round(dro(x.loss, radius=radius), 8),
                                             round(mean(x.loss), 8), max(x.hard)))
                scores.append((mean(r.loss), mean(r.loss, SHIFT), max(r.hard)-w.minimum_loss))
    safe = [x for x in timings if x["safe"] is not None]
    strict_safe = [x for x in timings if x["corner_safe"] is not None]
    lost = [x for x in safe if x["corner_safe"] is None]
    advance = [x for x in strict_safe if x["safe"] > x["corner_safe"]]
    missed = [x for x in safe if x["hard_at_separate"] > 0]
    groups = []
    for spacing in (0, 80):
        group = [r for r in safe if r["spacing"] == spacing]
        late = [r for r in group if r["hard_at_separate"] > 0]
        groups.append(f"| {'紧凑' if not spacing else '错开'} | {len(group)} | {len(late)} | "
                      f"{avg(x['separate'] - x['safe'] for x in group):.1f} |")
    report = ["# Phase 0 实验 02 · 三个目标共享一个人和一台设备", "",
              "所有结果均为合成压力测试。时间从 14:00 起算。硬损失是没有保住验收窗口的任务权重之和，总损失另含简版质量代价，越低越好。",
              "", "## 什么时候必须提醒", "",
              f"- {len(timings)} 组时间表中有 {len(safe)} 组在开始时能用一套固定计划覆盖六种情景。"
              f"另外 {len(timings)-len(safe)} 组一开始就无法全保，直接进入人工取舍。",
              f"- 在可全保的 {len(safe)} 组中，逐项倒排再取最早提醒，仍有 {len(missed)} 组"
              "会错过联合窗口。此处即使允许在迟到时刻重新选择最佳计划也无法恢复全保。",
              f"- 联合倒排在这 {len(safe)} 组中错过 {sum(x['hard_at_alert'] > 0 for x in safe)} 组。"
              "这是同一有界模型内求解与回放的一致性检查。", "",
              "| 时间表 | 起初可全保 | 逐项倒排错过联合窗口 | 联合提醒平均提前（分钟） |",
              "|---|---:|---:|---:|", *groups, "",
              "## 决策建议用更严格的故障组合", "",
              "将送达 10 分钟、每项额外确认 10 分钟、本地额外 15 分钟、云端中断同时放入上界。"
              "对每个固定排程，该情景的硬损失不低于六个单独情景。概率评分只在达到最低硬损失的候选中进行。", "",
              f"- {len(safe)} 组原可全保排期里，{len(lost)} 组在并发上界下从开始就无法全保，必须直接提示冲突。",
              f"- 仍可全保的 {len(strict_safe)} 组中，{len(advance)} 组需要更早提醒。"
              f"沿用旧时间会让其中 {sum(x['corner_at_old_alert'] > 0 for x in strict_safe)} 组错过全保机会。",
              "- 下方七种策略的比较保留原来的六情景集。并发上界只用于单列的严格提醒与建议，未虚构联合概率。", "",
              "## 同一提醒时刻，七种选择规则的代价", "",
              f"每组时间表设置两档简版质量代价，共 {len(runs)//len(METRICS)} 个决策实例。"
              f"每个实例包含 {len(plans(3))} 个候选，选定后在六个情景逐一回放。"
              "表中前五个数值列都是逐实例计算后再求平均。最后一列是实例计数。", "",
              "| 规则 | 先验均值 | 概率漂移后均值 | 最差 10% 均值 | 最大遗憾 | 最坏硬损失 | 存在可避免的额外硬损失 |",
              "|---|---:|---:|---:|---:|---:|---:|",
              *[record(runs, name) for name in METRICS], "",
              "总变差半径敏感性如下。改变事前的概率不确定性范围，回放时仍使用同一组概率漂移。", "",
              "| 半径 | 先验均值 | 漂移后均值 | 有额外硬损失的实例 |", "|---|---:|---:|---:|"]
    for radius, values in radius_test.items():
        a, b, c = zip(*values)
        report.append(f"| {radius:.2f} | {avg(a):.2f} | {avg(b):.2f} | {sum(x > 0 for x in c)} |")
    report += ["", "## 不能覆盖的失效", "",
               "加入训练与决策时未列入的双通道故障，云端不可用且本地材料损坏。"
               f"全部 {len(runs)} 个策略选择中有 {sum(x['outside_hard'] == 205 for x in runs)} 个损失全部 205 分。"
               "仅修改既有情景的概率无法修复这一缺口。", ""] + example()
    out = Path(__file__).resolve().parent / "results"
    out.mkdir(exist_ok=True)
    save_csv(out / "joint_windows.csv", timings)
    save_csv(out / "risk_scores.csv", runs)
    save_csv(out / "risk_worlds.csv", raw)
    (out / "portfolio_report.md").write_text("\n".join(report) + "\n", encoding="utf-8")
    print("\n".join(report))


if __name__ == "__main__":
    main()
