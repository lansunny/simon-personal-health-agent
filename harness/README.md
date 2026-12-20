# Simon Harness · 运行与复现

[项目首页](../README.md) · [三分钟验收](REVIEW.md) · [模型评测](BENCHMARK.md) · [部分可见日程](PROBE_BENCH.md) · [持久化控制器](PHASE1_KERNEL.md)

这个目录包含可以单独运行的长期任务实验。每个入口都使用明确的输入和判定条件，便于复查模型候选、可行排程、定时器登记与本地回执之间的区别。

## 从这里运行

以下命令都从仓库的 `harness/` 目录运行。建议使用 Python 3.12。前三个演示及定向验收只需标准库，无需健康应用配置。

```bash
cd harness
python -B -X utf8 demo.py
python -B -X utf8 phase1_kernel.py demo
python -B -X utf8 simon_acceptance_demo.py --scenario missing-review
python -B -X utf8 review.py
```

| 想检查的行为 | 操作 | 观察点 |
| --- | --- | --- |
| 预算耗尽 | 给 `demo.py` 追加 `--budget 0` | 初始方案支持等到 14:20。允许扩展后支持等到 14:25。 |
| 日程输入重放 | 运行 [控制器示例](PHASE1_KERNEL.md) | 初始版本在第 40 分钟提醒，会议事件把它提前到第 25 分钟，最终只有版本 2 的回执。 |
| 动态插单 | 对照 [四种情景](SIMON_ACCEPTANCE_DEMO.md) | 正常时登记一次模拟开工。缺少审核或最新观测时不能开工。 |
| 控制进程意外退出 | 运行 `python -B -X utf8 -m unittest -v test_phase1_kernel` | 在四个事件的本地效果提交后、进度写入前分别退出。恢复后与不中断执行比较。 |

## 读代码的顺序

1. [`harness.py`](harness.py) 的 `verify()` 接收候选、检查器和可选重试函数。结果区分首轮通过、重试通过、规则重算和放弃交付。[`calendar_tool.py`](calendar_tool.py) 是一个针对 Natural Plan 英文模板的适配器。
2. [`guard.py`](guard.py) 的 `guard()` 在多个提醒时刻之间分配同一份搜索预算。[`search.py`](search.py) 中的 `Engine.advance()` 可暂停并保留搜索前沿。[`portfolio.py`](portfolio.py) 按给定耗时和资源约束回放完整方案。
3. [`schedule()`](harness.py) 复查等待依据，在两个独立工作库登记计时器，再检查故障覆盖范围。若存在未覆盖的指定故障，未来提醒会退回当前时刻，并记录原因。
4. [`publish_reminder()` 与 `accept()`](handoff.py) 通过同一个模拟接收端串行化版本切换和本地执行。[`phase1_kernel.py`](phase1_kernel.py) 保存输入顺序与消费进度，在崩溃后核对版本和回执。
5. [`agent_bench.py`](agent_bench.py) 串联候选验证与改期回放。[`probe_bench.py`](probe_bench.py) 单独研究信息不完整时的询问顺序。模拟获得时段可用的回答不会授予预订权限。

## 重现实验

在独立的 Python 3.12 环境中安装 [研究依赖](requirements.txt)。与健康应用的根目录依赖分开安装。

```bash
python -m pip install -r requirements.txt
python -B -X utf8 review.py --bench
python -B -X utf8 -m unittest -q
```

- [`review.py --bench`](review.py) 在临时目录重算模型评分、询问记录与改期回放，逐一比对五份文件。推理缓存来自 178 次正式模型响应，复算不会再次调用 API。
- [`python -B -X utf8 search_replay.py`](search_replay.py) 从固定种子生成 220 个实例，运行十种策略与四档预算，共 8,800 行。此命令会重建 [实例清单](results/search_instances.json)、[逐项记录](results/search_runs.csv)和[报告](results/search_report.md)。独立 MILP 核对加权逾期损失，三、四目标实例另以全枚举核对完整目标。
- [`python -B -X utf8 probe_bench.py`](probe_bench.py) 只读公开题面，将 507 题作为先验库、493 题作为评测集。按日程指纹分组，输出配对自举区间。它与使用参考答案的模型评测分开计分。
- 需要重新调用 DeepSeek 时，先看[调用参数、缓存与费用](BENCHMARK.md)。仓库不包含密钥。公开数据的改动和许可见[来源声明](benchmark/NOTICE.md)。

## 研究索引

| 阶段 | 关键问题 | 设计和结果 |
| --- | --- | --- |
| 01 | 多保留一个备用方案能否抵抗共同故障？ | [备选、信息价值与最后提醒](experiment_01.md) |
| 02 | 多个目标共用同一人和设备时，单独可行的方案能否组合？ | [资源与联合排程](experiment_02.md) |
| 03 | 搜索被打断时，哪些判断仍然成立？ | [上下界、剪枝与留出集](experiment_03.md) |
| 04 | 新会议、设备变慢、取消或过期确认如何改变可行性？ | [动态观测与重规划](experiment_04.md) |
| 05 | 继续等一条证据是否值得？ | [等待成本、最优停止与共同故障](experiment_05.md) |
| 06 | 改期中断和进程退出如何影响接管？ | [主备登记、改期顺序与故障回放](experiment_06.md) |
| 07 | 用户暂时失联时，哪些准备动作仍在授权范围内？ | [可逆准备、提示与权限撤销](experiment_07.md) |

**进一步阅读**　[共享资源](PHASE1_COMPOSITION_REPLAY.md) · [双任务准入](PHASE1_DUO_ADMISSION.md) · [动态插单](PHASE1_DYNAMIC_ADMISSION.md) · [资源改约](PHASE1_RESOURCE_REVISION.md) · [等待判定](PHASE1_WAIT_GATE.md) · [持久化等待令牌](PHASE1_WAIT_TOKEN.md) · [模拟开工](PHASE1_STAGE_START.md)

## 故障边界

双进程仍共用主机与模拟接收端。接收端能在同一事务内写入回执并去重。外部服务若只返回超时，无法仅凭本地没有回执断定远端没有执行。[回执丢失](handoff_remote_report.md)、[安全重试](handoff_cert_report.md)和[跨层等待](CROSS_LAYER_WAIT.md)分别讨论这些限制。各原型使用独立的合成输入，不能将不同实验的通过数量相加解释为真实用户成功率。
