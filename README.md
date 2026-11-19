<div align="center">

<img src="docs/assets/simon-cover.svg" alt="Simon — Event-driven Health Personal Agent" width="100%" />

**懂日程、记得偏好、会和你商量的健康 Personal Agent。**

An event-driven health personal agent with multi-agent orchestration, long-term memory and a bounded, recoverable runtime.

<img alt="Python 3.13" src="https://img.shields.io/badge/Python-3.13-3776AB?logo=python&logoColor=white" />
<img alt="LangGraph" src="https://img.shields.io/badge/LangGraph-Orchestration-171719" />
<img alt="MCP tools" src="https://img.shields.io/badge/MCP-Read--only%20Tools-FDA7CE?labelColor=171719" />
<img alt="Personal Agent" src="https://img.shields.io/badge/Personal%20Agent-Persistent%20State-DFFF74?labelColor=171719" />
<img alt="Dreaming memory" src="https://img.shields.io/badge/Memory-Scenario%20Wiki-FDA7CE?labelColor=171719" />
<img alt="126 regression checks" src="https://img.shields.io/badge/Regression-126%20passing-DFFF74?labelColor=171719" />

</div>

<p align="center">
  <a href="#preview">界面预览</a> ·
  <a href="#architecture">多智能体架构</a> ·
  <a href="#memory">记忆管理</a> ·
  <a href="#runtime">运行时保障</a> ·
  <a href="#evaluation">评测证据</a> ·
  <a href="#quickstart">快速开始</a> ·
  <a href="#scope">功能支持</a>
</p>

<a id="preview"></a>
## 界面预览

临时会议撞上了原定散步。Simon 保留 20 分钟活动，提出新的时段，等你确认后更新计划。下图为当前移动端使用合成数据运行的离线演示。

<table>
  <tr>
    <th align="center">今天</th>
    <th align="center">聊聊</th>
    <th align="center">节奏</th>
  </tr>
  <tr>
    <td align="center" width="33%"><a href="docs/assets/today-demo.jpg"><img src="docs/assets/today-demo.jpg" alt="Simon 今天：查看临时会议后的日程变更候选" width="276" /></a><br />查看日程变更，确认后生效</td>
    <td align="center" width="33%"><a href="docs/assets/chat-demo.jpg"><img src="docs/assets/chat-demo.jpg" alt="Simon 聊聊：在对话中调整原定散步" width="276" /></a><br />在聊天里调整运动、饮食与作息</td>
    <td align="center" width="33%"><a href="docs/assets/week-demo.jpg"><img src="docs/assets/week-demo.jpg" alt="Simon 节奏：查看近期活动与睡眠记录" width="276" /></a><br />查看实际记录与计划执行反馈</td>
  </tr>
</table>

[本地运行演示](docs/quickstart.md#隔离演示数据) · [查看 Vue 界面源码](frontend/mobile/vivid/live.html)

用户对话或日程变化触发规划。Simon 按影响领域调度 Agent，结合已确认偏好和环境证据生成候选。候选通过规则校验与授权检查后更新计划，执行反馈再进入下一次规划。

## 工程重点

| 架构能力 | 实现机制 |
| --- | --- |
| **Multi-Agent Orchestration** | 双 LangGraph 编排完整规划与事件增量调整；领域条件路由、并行分支、reducer 汇合、有限协调返工。 |
| **Persistent Personal State** | Session / Goal / Task 持续状态，将对话、日程事件、候选行动、执行反馈与复盘关联。 |
| **Dreaming & Scenario Wiki** | 从已提交计划和执行反馈提炼带出处的场景经验，按日期和角色加载。Agent 可补读页面，也能从原始历史按需查证。 |
| **Grounded Planning** | MCP 获取天气、POI、餐馆与双向步行路线；程序校验候选 ID、证据时效、行程预算与量化口径。 |
| **Controlled Actions** | Pydantic 契约、工具白名单、程序校验、interrupt / resume、分项自动授权和事务版本检查。 |
| **Recoverable Execution** | 持久 Job、租约与执行代次、取消、幂等回执；模型与网络调用在业务锁外运行。 |
| **Runtime Resilience** | 分层 Deadline、有限重试、备用源、领域失败隔离、依赖熔断与并发控制；迟到结果不能绕过提交检查。 |

<a id="architecture"></a>
## 多智能体架构

### 两张图，分别处理完整规划与事件调整

```mermaid
flowchart TB
    U[用户对话] --> S[会话控制与意图识别]
    E[日历 / 授权通知 / 环境变化] --> P[持久事件任务]
    S -->|规划与局部修改| H[健康任务图<br/>路由澄清 · 角色并行 · 协调返工]
    S -->|日程变化| P
    P --> F[事件调整图<br/>影响分析 · 按需协作 · 时间约束求解]
    H --> I[程序校验<br/>interrupt / resume 等待确认]
    F --> AC[持久候选行动<br/>授权或确认 · 依赖版本检查]
    I & AC --> B[正式计划 · 事项 · 提醒]
    B --> FB[实际反馈与复盘]
    FB --> M[(个人状态与可追溯记忆)]
    M -.-> H
    M -.-> F
```

> 上图聚焦规划与变更路径，完整节点图见[架构设计](docs/architecture.md)。只读问答可直接使用工具与 Advisor。`Review` 负责观测与复盘，程序规则负责校验；事件候选在图外行动层确认，健康任务图使用 `interrupt / resume`。

| 角色 | 主要职责 | 关键约束 |
| --- | --- | --- |
| **Router / Supervisor** | 识别请求、澄清缺项、选择领域与查询范围 | 已授权位置无需重复索要；只读查询不强行创建健康计划 |
| **Activity** | 比较场地与路线，提出运动选择 | 候选 ID 来自地图，往返时间不能挤占全部运动预算 |
| **Diet** | 结合偏好、预算、记录与餐馆证据提供饮食建议 | 菜品与营养建议以可核实证据为依据 |
| **Sleep** | 结合既有作息与反馈提供休息安排 | 卧床机会与实际睡眠分开 |
| **Review** | 根据实际样本生成观测与调整建议 | 区分实际反馈、缺失记录与已确认偏好 |
| **Coordinator** | 整合角色草稿并根据校验结果返工 | 未请求领域保留旧计划，最多有限次数协调 |

每次角色执行创建独立 `messages`。跨角色通过 State 交换结构化结果和证据，而非共享对话列表；并行字段使用 reducer 聚合。日期、路线分段、冲突处理和量化由程序完成。

实现入口：[健康任务图](app/multi_agent/graph.py) · [事件协作图](app/personal/planning.py) · [角色工具循环](app/multi_agent/runners/deepseek.py) · [约束求解](app/personal/schedule_engine.py)

## Personal Agent 的持续闭环

**持续状态。** Session 保存对话关联，Goal 描述长期方向，Task 承载可执行事项。新事件只触发相关领域处理，已反馈完成的事项不会被新事件再次重排。

**真实信息入口。** 支持手动事件、ICS 日历与安卓通知桥。事件归档后交给持久任务执行，明确取消才释放时段；外部消息不能替用户开启自动授权。

**受控行动。** 候选与正式计划分开保存。提交时重新核对计划、事件、业务记录、反馈和策略依赖；确认、自动执行和撤回均受既有约束控制。

**反馈驱动。** 真实执行反馈进入记录投影和复盘；提醒入队、设备接受、用户已读与用户完成是不同状态。

实现入口：[Personal Agent](app/personal/agent.py) · [持久任务](app/personal/runtime.py) · [会话与事项](app/personal/continuity.py)

<a id="memory"></a>
## 可追溯的记忆与按需补查

| 层次 | 保存什么 | 如何使用 |
| --- | --- | --- |
| 工作上下文 | 当前需求、有效档案、相关事项、近期记录 | ContextBuilder 按角色选取并检查输入预算 |
| 跨任务偏好 | 用户明确表达并确认的偏好、临时条件及来源 | 支持确认、替代、过期与撤回；临时条件不覆盖长期档案 |
| 原始存档与修订 | 对话原文、记录修订、计划版本、来源日志 | Agent 可按日期、主题、关键词、版本和游标补查 |
| 场景经验 Wiki | 已提交规划与明确反馈支持的方法、反例和关联页面 | Dreaming 增量整理；按角色加载、补读和引用，提交前复核来源 |

角色在内部工具循环中可调用 `query_history`、`read_memories`、`read_history_message`，将补查结果加入当前推理，再决定是否继续检索。每轮检查消息预算，裁剪时保留工具请求/返回配对；原始数据保留在数据库中。

使用 **SQLite 结构化记忆与参数化检索**；输入预算按 UTF-8 字节保守估算。

实现入口：[记忆生命周期](app/backend/memory.py) · [历史访问器](app/backend/agent_history.py) · [角色上下文](app/multi_agent/context_builder.py)

**Dreaming** 使用独立 LangGraph 执行 `collect → extract → verify → publish`，将历史规划经历组织为场景与领域页面。角色按当前场景选择经验，同时重新查询环境并计算方案；模型的泛化解释保留为待验证草稿。版本发布、来源撤回、有限预算及失败回执见 [场景 Wiki 设计](docs/dreaming.md)。

## 工具证据与可解释量化

- **地理环境：** 已授权坐标 → 高德坐标转换、POI 与双向步行路线 → Agent 比较候选 → 程序校验与日程分段。
- **地区天气：** Open-Meteo 为主，高德天气回退；保留真实覆盖日期、单位、来源和报告时间。普通规划与事件调整共用天气分流规则。
- **餐馆推荐：** 结合位置、偏好与参考价格选择真实候选；未知菜单与营养不填成确定事实。
- **量化输出：** MET 情景估算区分总量/相对静息额外量和未估算部分；餐食按用户提供的分量与标签计算；计划量与实际记录分开。
- **资源控制：** 模型轮数、工具次数、历史补查次数、输入大小和每日调用量均有上限，达到本地额度时返回明确原因。

实现入口：[MCP 服务](app/integrations/mcp_server.py) · [天气适配](app/integrations/weather_providers.py) · [天气规则](app/multi_agent/weather_rules.py) · [量化](app/multi_agent/quantification.py)

<a id="runtime"></a>
## 有执行边界的 Agent Runtime

模型负责理解、选择与解释；运行时负责时间、权限、恢复和提交。重试、工具补查与备用源共享父级剩余预算，不能通过重新调用延长整次任务。

| 执行边界 | 默认预算 | 失败处理 |
| --- | ---: | --- |
| 整体任务 | 240 s | 停止后续调度与提交，保存终态或核对持久回执 |
| 领域 / 角色节点 | 80 s | 必需领域失败阻断候选；辅助复盘可明确降级 |
| 单工具 | 40 s | 保留已完成证据，反馈缺项，其他工具按剩余预算继续 |
| 单依赖，含重试与退避 | 35 s | 瞬时错误有限重试，父级允许时才切备用源 |
| 单次模型 / 外部 HTTP | 20 / 10 s | 每次尝试独立计量，仍受全部父级期限约束 |

- **依赖隔离：** 模型、天气与地图分别管理健康状态。持续依赖故障触发熔断，冷却后有限探测；429按 `Retry-After` 暂停，不计为业务或模型参数错误。
- **部分成功：** MCP 后续工具失败不覆盖已有结果。缺少天气时生成带说明的室内候选；必需领域未完成时保留有效草稿，停止不完整候选的提交。
- **取消与恢复：** 业务事务提交前核对期限、取消标记、owner 与 attempt。旧执行迟到、重复确认和进程退出后的重放均受版本与幂等约束。
- **未知结果核对：** 已完成的合法提交通过持久 action 回执恢复；超时不等于撤回此前已经生效的动作。

实现入口：[执行 Scope](app/execution.py) · [依赖控制器](app/resilience.py) · [运行时设计](docs/reliability.md)

<a id="evaluation"></a>
## 故障注入与可复现验证

**126 项离线回归通过。** 历史故障实验覆盖 51 个场景，每个场景重复三轮，共 153 次工程断言检查。

### 长历史中的场景 Wiki

两位合成用户，每人 200 条历史，六个新任务使用同一 DeepSeek 模型对照。Wiki 与全文直读严格完成相同的四题，计入构建后，Wiki 的模型输入量减少 **65.5%**。

| 长档读法 | 严格完成 | 最终选择匹配 | 输入 Tokens（含构建） |
| --- | ---: | ---: | ---: |
| 动态补查 | 4/6 | 4/6 | 387,838 |
| 线性摘录 | 4/6 | 4/6 | 391,163 |
| **生产 Wiki** | **4/6** | **5/6** | **446,638** |
| 全文直读 | 4/6 | 5/6 | 1,294,851 |

全文直读的单次输入最高 55,294 Tokens。Wiki 与全文直读在共同完成题上的平均耗时为 24.26 秒与 24.35 秒。两种轻量基线都达到相同严格完成数，输入量更小。小样本结果主要体现 Wiki 对长历史的压缩价值。 [完整报告](evals/results/long-memory-20261118/report.md) · [合成评测集](data/evaluation/long_memory_v2/README.md)

### 分层故障注入

| 评测层 | 场景数 | 检查次数 | 未通过 |
| --- | ---: | ---: | ---: |
| 错误分类、请求重试与额度计量 | 8 | 24 | 0 |
| 分层期限、取消、租约与恢复 | 21 | 63 | 0 |
| 部分成功、业务降级与提交安全 | 14 | 42 | 0 |
| 依赖熔断、限流与并发隔离 | 8 | 24 | 0 |

覆盖 HTTP 429 / 503、慢响应、工具部分失败、必需领域失败、任务取消、旧执行回流、SQLite 锁竞争、重复提交与实际子进程退出恢复。依赖响应使用脚本注入，时间控制结合虚拟时钟与真实短时等待，业务数据写入隔离 SQLite。

这些故障注入结果验证指定故障下的恢复行为和状态不变量，不代表生产任务成功率或真实模型准确率；故障注入不调用付费模型与外部 API。

```powershell
.\.venv\Scripts\python.exe -X utf8 -B -m unittest discover -s tests -v
.\.venv\Scripts\python.exe -X utf8 -B evals/run_fault_evaluation.py --repetitions 3 --output outputs/evaluation/my-fault-run
```

公开证据：[评测说明](docs/evaluation.md) · [机器可读汇总](evals/results/resilience-20261114/summary.json) · [逐例观察](evals/results/resilience-20261114/cases.json) · [故障场景源码](tests/test_resilience.py)

<a id="quickstart"></a>
## 快速开始

建议使用 **Python 3.13**。以下为 Windows PowerShell：

```powershell
python -m venv .venv
.\.venv\Scripts\python.exe -m pip install -r requirements.txt
Copy-Item .env.example .env
.\.venv\Scripts\python.exe run.py
```

打开终端打印的地址，默认 `http://127.0.0.1:8000/`。API 文档位于 `/docs`。

| 模式 | 配置与行为 |
| --- | --- |
| **Demo** | 内置示例与离线角色，无需模型 Key 即可体验规划流程。 |
| **Live** | 在 `.env` 填写 DeepSeek Key，并按需配置高德/Tavily；使用模型和环境服务前选择相应授权。 |

希望直接查看示例交互，可使用[隔离演示数据](docs/quickstart.md#隔离演示数据)。模型名以账户可用模型为准；真实密钥仅保存在本机 `.env`。

详细配置：[快速开始](docs/quickstart.md) · [安卓适配](android/README.md)

## 源码导航

```text
app/
├── execution.py     # 继承期限、取消、执行范围与迟到结果隔离
├── resilience.py    # 依赖分类、有限重试、熔断与并发控制
├── personal/        # 持续会话、目标、事项、事件图、任务与反馈
├── multi_agent/     # 健康图、State、角色、上下文、规则与工具循环
├── integrations/    # 本地 stdio MCP 与地图/天气/搜索适配
├── backend/         # HTTP 服务、业务版本、历史与长期记忆
└── mobile/          # 配对、分项数据范围与设备桥接接口
frontend/mobile/vivid/   # 对话式界面、毛绒伙伴与动态玻璃
android/                 # Android WebView 与设备能力适配
scripts/                 # 示例数据初始化
tests/                   # 输入契约、工具权限与分层故障场景
evals/                   # 故障注入执行器与公开评测记录
docs/                    # 架构、记忆、上手及实现范围
```

进一步阅读：[架构设计](docs/architecture.md) · [记忆机制](docs/memory.md) · [功能支持](docs/capabilities.md)

<a id="scope"></a>
## 功能支持

| 范围 | 当前状态 |
| --- | --- |
| 健康规划 | 多角色协作、澄清、局部更新、检查点与人工确认 |
| 日程变化 | 事件解析、冲突分析、候选调整、分项授权与执行反馈 |
| 地图与天气 | 高德 POI / 餐馆 / 步行路线；Open-Meteo 主天气源与高德回退 |
| 个人记忆 | 偏好生命周期、原文存档、按需补查、Dreaming 与按角色加载的场景 Wiki |
| 运行时保障 | 分层期限、有限重试、备用源、熔断、领域隔离、取消与执行代次保护 |
| 工程验证 | 126 项离线回归、153 次历史故障断言、48 项长历史配对案例 |
| Web | 对话、日程、记录、权限和提醒收件箱 |
| Android（实验性） | WebView、单次定位、日历、筛选通知与计步适配；真机兼容性待验证 |
| 提醒 | 持久收件箱、前台接收与回执；后台推送和精确闹钟待接入 |
| 运行环境 | 本地单用户、单进程，Python 3.13 |

适用于一般成年人的日常健康管理。能量消耗为 MET 情景估算；支持范围见[功能文档](docs/capabilities.md)。

## 致谢与授权

依赖 LangGraph、FastAPI、SQLite、Vue 与 MCP SDK；动态玻璃使用 [ashi-liquid-glass](https://github.com/the-Ashkanian/ashi-liquid-glass)。界面设计参考 [Taste Skill](https://github.com/Leonxlnx/taste-skill) 与 [Interface Design](https://github.com/Dammyjay93/interface-design)。

项目代码许可证见 [LICENSE](LICENSE)；第三方资源保留原有授权，详见 [THIRD_PARTY_NOTICES.md](THIRD_PARTY_NOTICES.md)。
