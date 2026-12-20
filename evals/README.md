# Simon · 评测与复现

[项目首页](../README.md) · [Harness 复现指南](../harness/REVIEW.md) · [健康应用评测协议](../docs/evaluation.md)

选择与你要复查的行为对应的实验。模型参考答案匹配、交付证据、调度损失和故障断言各自有独立分母。

| 要检验的行为 | 输入与判定方式 | 记录 |
| --- | --- | --- |
| 最坏情况下能等多久 | 固定提醒时刻，独立 MILP 核对加权逾期损失 | [预算与搜索策略](../harness/results/search_report.md) |
| 模型能否正确提出日程 | 100 个首轮响应、两组各 39 次重试，按官方脚本匹配 | [日程报告](../harness/results/calendar_report.md) |
| 部分可见时应先问什么 | 匿名日程分组，最多三次模拟询问，检查是否有充分证据 | [询问实验](../harness/PROBE_BENCH.md) |
| 进程中断后能否恢复 | 两个计时器库、一个模拟接收端，检查遗漏、重复和版本失效 | [中断回放](../harness/results/handoff_switch.csv) |
| 应用能否用好历史 | 固定合成用户、任务和证据，比较不同记忆表示 | [长期记忆](results/long-memory-20261118/report.md) |
| 应用能否隔离故障 | 51 个固定场景各重复三次，记录工程断言 | [故障汇总](results/resilience-20261114/summary.json) |

## Harness 离线复现

从仓库根目录运行。第一条只需 Python 3.12 标准库。带 `--bench` 的命令复用公开题面与已保存的模型输出，不会向模型服务发起请求。

```bash
python -B -X utf8 harness/review.py
python -m pip install -r harness/requirements.txt
python -B -X utf8 harness/review.py --bench
```

[搜索实验](../harness/experiment_03.md)另用 `harness/search_replay.py` 重建。完整的复现入口、输出位置与适用范围见 [Harness 实验索引](../harness/README.md)。

## 健康应用评测

以下脚本只针对 [健康规划应用](../app/README.md)，使用应用的 Python 3.13 环境。命令均从仓库根目录执行，使用独立输出目录。离线故障注入和缓存复算不消耗模型额度。带有 Live 推理的命令会读取本机配置并产生 API 费用。

### 离线故障与时间预算

离线故障实验使用`tests/test_resilience.py`中的独立场景，按错误分类、分层期限与恢复、部分成功与降级、熔断与并发隔离分别报告：

```powershell
.\.venv\Scripts\python.exe -X utf8 -B evals/run_fault_evaluation.py --repetitions 3 --output outputs/evaluation/new-fault-run
```

每轮保存`cases.json`、逐例轨迹、源码指纹与时间预算。重试策略使用虚拟时钟，超时、取消、并发及进程恢复包含本地实验。工程断言通过率与模型基线分别报告。[运行时设计](../docs/reliability.md)

### 公开任务与模型调用

先安装应用依赖和 `requirements/eval.txt`。前三步准备公开数据并检查样例，第四步开始真实模型推理。

```powershell
.\.venv\Scripts\python.exe evals/download_data.py
.\.venv\Scripts\python.exe evals/build_cases.py
.\.venv\Scripts\python.exe evals/run_baseline.py --self-check

# 下方命令使用真实模型并可能产生费用
.\.venv\Scripts\python.exe evals/run_baseline.py --max-model-requests 180 --output outputs/evaluation/new-run
.\.venv\Scripts\python.exe evals/report.py outputs/evaluation/new-run
```

下载器支持`--proxy <URL>`。重新下载会读取上游新版本；复现已有结果时保留`data/evaluation/raw/manifest.json`对应文件及`cases/manifest.json`，不要重新抽样或切换版本。运行会使用本机配置的真实模型并产生请求，每次运行有独立总调用上限。

| 数据 | 原始任务 | 本地用途 |
| --- | --- | --- |
| [CLINC150](https://github.com/clinc/oos-eval) | 人工众包单意图分类 | 保留test英文原文，显式映射为部分Simon路由 |
| [BFCL v4](https://github.com/ShishirPatil/gorilla/tree/main/berkeley-function-call-leaderboard/bfcl_eval/data) | 函数调用 | 固定子集、本地选择/参数判分，不执行任意样本函数 |
| [KVRET](https://nlp.stanford.edu/blog/a-new-multi-turn-multi-domain-task-oriented-dialogue-dataset/) | 个人助理日程、天气、导航对话 | 会议记录适配冲突调整；镜像与转换在manifest中说明 |

原始数据、标注、预测和业务数据库分别保存。标签只用于评分；模型输入使用公开问题与明确记录的业务夹具。

原始会议记录没有健康计划、用户确认状态或完整起止时间。适配场景显式添加这些条件，并单独命名；不作为公开基准的官方端到端得分。

早期固定基线的本地输出目录为`outputs/evaluation/public-baseline-20261114/`，未随仓库分发。`summary.json`给出分母、错误数、置信区间、请求与usage；`cases.csv`便于逐项分析；`traces/`关联模型、工具、角色、图节点与业务对象。

基线不自动重试网络失败或修改生产提示词。预期澄清、计划待确认与正式提交按各场景的业务标准判分。初始计划夹具使用Demo生成，所有被测语言决策使用Live；事件重规划trace中的`fixture.ready`之前属于夹具准备阶段。

### 长历史与全文上下文对照

`data/evaluation/long_memory_v2`包含两位虚构用户和六个新任务。每位用户短档有10条结构化经历，长档保留相同核心经历并增加190条带时间戳的随记。四组分别走动态补查、最近线性摘录、领域角色全文直读和生产Wiki补读。评价候选实际选择、日期时间、时长与来源审计，各角色使用同一模型及执行预算。

正式运行会调用配置的模型服务。输出和依赖状态使用独立目录。

```powershell
$env:SIMON_RESILIENCE_DB="$PWD/outputs/evaluation/my-long-memory/dependency_health.sqlite3"
.\.venv\Scripts\python.exe -X utf8 evals/run_long_memory.py --output outputs/evaluation/my-long-memory
.\.venv\Scripts\python.exe -X utf8 evals/report_long_memory.py outputs/evaluation/my-long-memory
```

`--offline`用于验证种子与规划接线。汇总器单列构建、在线请求、缓存命中和成对耗时，从模型实际usage读取单次输入Tokens。正式V2明确每题领域范围。此前V1歧义探针的已落盘记录留在原输出目录。

[正式对照报告](results/long-memory-20261118/report.md)记录两档结果与逐题对照。长档全文输入峰值55,294 Tokens，Wiki和全文严格完成相同的四题。Wiki计入构建后减少约65.5%输入Tokens，配对耗时基本相同。动态补查与线性摘录也各完成四题。

### 预存长期记忆与个性化规划配对评测

`personal_memory_v2`先冻结四位虚构用户、48次历史规划和八项未来任务，再提前写入SQLite。`run_personal_memory.py`比较相同原始长期记忆下，无Wiki与预构建Wiki的完整Live规划；两组都保留历史补查能力。历史包含明确反馈、未知项、反例、偏好修订及过期临时条件，标签按最终场地ID、餐食模板ID和活动时长评分，不送给模型。

```powershell
# 只构造长期记忆数据库，不调用模型
.\.venv\Scripts\python.exe -X utf8 evals/run_personal_memory.py --prepare-only --output outputs/evaluation/my-personal-memory-seeds
# Demo检查夹具与链路，不报告Live效果
.\.venv\Scripts\python.exe -X utf8 evals/run_personal_memory.py --offline-check --output outputs/evaluation/my-personal-memory-offline
```

真实模型运行会产生API费用，使用全新输出目录并隔离依赖状态库：

```powershell
$env:SIMON_RESILIENCE_DB="$PWD/outputs/evaluation/my-personal-memory-live/dependency_health.sqlite3"
.\.venv\Scripts\python.exe -X utf8 evals/run_personal_memory.py --max-model-requests 240 --output outputs/evaluation/my-personal-memory-live
.\.venv\Scripts\python.exe -X utf8 evals/report_personal_memory.py outputs/evaluation/my-personal-memory-live
```

`--seed-run <原目录>`验证数据和Wiki编译契约后复用种子及已构建页面，构建成本仍单列。`--task-ids`和`--arms`仅用于恢复明确额度截断的固定样本；汇总器`--supplement`保留原始记录和替换对应关系，不接受重跑已完成候选后择优。`--diagnostic`将前轮结果单列，不能混入正式配对。

2026-11-18结果：无Wiki匹配7/8，有Wiki匹配8/8，硬约束与候选就绪均8/8；平均在线耗时23.95→25.02秒，在线Tokens 631,153→711,926，没有观察到加速。唯一差异涉及晚餐文字建议与结构化模板绑定一致性，不能全部解释为更理解用户。正式203次实际调用（有效记录197次，截断六次）；含探针、诊断和I/O中断共384次。Wiki预构建16次、28,007 Tokens，已包含在诊断总成本内。

[数据集](../data/evaluation/personal_memory_v2/README.md) · [评测说明](../docs/evaluation.md)

### 三组记忆表示消融

使用`run_memory_ablation.py`执行，`report_memory_ablation.py`只读汇总，`check_memory_ablation.py`只读核对冻结与同源数据库。`memory_ablation_v1`包含20个新任务、三组主矩阵60项和两个单列页面屏蔽诊断。普通摘要组采用可追溯线性摘录。此轮与旧八题和公开集分别统计。[任务与允许答案](../data/evaluation/memory_ablation_v1/README.md)

实际结果为偏好选择A/B/C=10/20、14/20、11/20；加入显式日期和开始时间检查后完成6/20、7/20、7/20。共739次真实请求（主在线696、构建更新24、诊断19）。没有测出Wiki相对线性摘录的质量优势；绑定覆盖、否定场景匹配、默认餐时覆盖须优先修复。两处评分实现修正及补充时间检查均对存档输出统一执行，不重跑模型，原始分数及审计保留。

### Wiki / Dreaming 配对评测

`run_memory_evaluation.py`复用原来3条KVRET会议适配样本，添加显式合成的历史规划与反馈，比较相同原始历史下无Wiki和有Wiki的结构化事件处理链路。自然语言路由与完整任务继续由原54条固定集单独评测。新增历史不属于公开数据的官方记忆标注。

```powershell
$env:SIMON_RESILIENCE_DB="$PWD/outputs/evaluation/my-memory-run/dependency_health.sqlite3"
.\.venv\Scripts\python.exe -X utf8 evals/run_memory_evaluation.py --output outputs/evaluation/my-memory-run --max-model-requests 60
```

先用`--self-check`与独立输出目录检查夹具和评分，不调用模型。`--case-ids`只用于恢复额度截断的预先固定样本；原始记录必须保留，不能反复运行后选取最高分。汇总器`report_memory.py`记录续跑来源及全部实际调用成本。

2026-11-18运行：原54条回归共140次真实模型调用；记忆初次40次、额度续跑16次，总计196次。配对两边均3/3完成；9条提炼输出通过来源契约，活动角色2/3声明引用，协调角色3/3声明引用。含构建的Wiki请求20→33、Tokens 93,397→174,599，尚未测出完成率收益。

历史汇总报告保存在本地输出目录 `outputs/evaluation/wiki-dreaming-evaluation-20261118/report.md`（未随仓库分发），原始尝试和续跑审计均保留。公开集报告生成器现按当前metadata/轨迹生成日期和错误说明，不再套用2026-11-14的硬编码叙述；该修正没有改变模型输出或分数。

首轮存在一次评分器修正：默认scheduled派生状态不构成睡眠窗口改变。`rescore.py`只重新判分存档输出，保存初始结果和审计，模型调用数不增加。
