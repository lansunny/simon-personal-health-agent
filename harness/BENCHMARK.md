# Simon Harness · 从模型提议到可恢复执行

[公开基准结果](results/calendar_report.md) · [逐题记录](results/calendar_scores.csv) · [集成轨迹](results/agent_flow.csv) · [独立执行实验](experiment_06.md) · [数据来源](benchmark/NOTICE.md)

2026-12-17 的模型实验。本目录是独立研究原型。[原 Simon 应用](../app/README.md) 实现健康规划、LangGraph 与场景 Wiki。此处复用其 DeepSeek 模型配置，未修改原应用。当前复现入口见[核验指南](REVIEW.md)。

## 快速复现

在仓库的 `harness/` 目录使用 Python 3.12。demo 仅需标准库。下列评测读已有推理缓存，无需密钥。后两个 benchmark 分别完成评分和本地模拟派发。

```powershell
python -B -X utf8 demo.py
python -B -X utf8 demo.py --budget 0
python -m pip install -r requirements.txt
python -B -X utf8 calendar_bench.py
python -B -X utf8 agent_bench.py
python -B -X utf8 -m unittest -q
```

## 公开基准

从 [Natural Plan](https://github.com/google-deepmind/natural-plan) Calendar Scheduling 的 1,000 道题按发布顺序、Python Random(20261217) 无放回抽取 100 道。题面和标准答案分文件。推理仅使用 prompt_0shot，加统一的时段输出指令。使用 Simon 的 deepseek-flash，temperature=0，关闭思考，生成上限 512 Token。单题连通测试因 48 Token 截断，调整格式指令和上限后重跑，首题仍在正式集合内。非盲测、单轮采样，没有与论文模型排行榜直接比较。

[适配器](calendar_tool.py) 从固定英文模板解析工作日、时长、忙碌区间与偏好，将回避时段按不可用处理。按半小时格枚举可行时段，规则基线优先最早。接受模型给出的可行时段，仅题面要求最早时检查顺序。适配器仅支持该模板。模型输出在使用前由代码解析，绝不作为命令运行。[评分](calendar_bench.py) 在生成全部预测后才读标准答案，并调用官方 compute_solve_rate。该指标要求命中参考时段。规则未命中的 66 题中，适配器自身也认为参考时段可行，存在偏好理解或多解差异，仍全计错误。

- 首轮 100 个响应，校验拒绝 39 个。两组各对这 39 题追加一次模型调用，普通反馈和具体冲突反馈分别总计命中 71 和 73。具体反馈相对普通反馈改对 8、改错 6，双侧配对精确检验 p≈0.79，不能声称显著优势。
- verify_repair 复用首轮 61 个候选，其余 39 个由规则重算，命中 96。full 先让模型按冲突反馈重试，剩余 23 个由规则重算，总命中 95。同题纯规则命中 97，全部 1,000 题命中 934。只在 100 题上调用了模型。没有证据显示这一模板必须使用大模型。
- 正式实验共有 178 个成功响应，另有一次连通测试和一次 TLS 失败后的补跑。成功响应的用量见缓存，表中方法复用同一首轮，不能相加当成实际费用。未查询账单。

### 从四个失分样例看评分局限

在 verify_repair 组中，首轮保留的 61 题命中 58 题，规则重算的 39 题命中 38 题。与纯规则逐题比较，0 题改对、1 题改错，双侧精确检验 p = 1。不能据此推断两种方法等价。

按 [逐题记录](results/calendar_scores.csv) 的 key 后缀检索。保留模型答案的 36、507、576 和重算的 733 均未命中参考答案。例如 36 的模型答案是星期一 11:00 至 12:00，参考是 10:30 至 11:30。两个时段都通过模板检查，官方脚本仍将前者计为错误。这暴露了参考匹配和约束可行两个指标的差异。模板检查有可能遗漏语义，不能自行改判得分。

交给适配器时只接受单个完整时段。含否定、说明、多候选或非字符串的回答均无法直接通过。开启回退时求解器可依据原题另提方案，来源单独记录，不能据此推定用户授权。官方评分脚本保持原样。

重新付费推理需在副本中将 results 下的 calendar_deepseek、calendar_generic、calendar_conflict 三个 jsonl 缓存另行保存，配置环境变量 DEEPSEEK_API_KEY，然后依次执行 `python -B -X utf8 deepseek_calendar.py --run --limit 100` 及追加 `--retry generic`、`--retry conflict` 的同一命令。已有记录自动跳过。默认不发起 API 调用。模型服务更新可能改变结果。

## 集成实验

[harness.py](harness.py) 实现提议、校验、一次可选的模型重试、规则修复或拒答，再用独立调度器验证等待上限、登记双路计时器和核对故障范围。[agent_bench.py](agent_bench.py) 使用首轮模型缓存和规则修复，无人工替换答案。将每条计划假设为已获用户接受的忙碌时段，叠加同一份合成周一三任务日程。非周一的会议不改变该日。以 09:00 为起点，虚拟分钟计时。主备分别登记，允许单进程或单计时器库故障，未假设能承受接收端失联。

100 个输入共用一次主进程退出与恢复，22 个提醒提前，99 个仍有全保方案，1 个需立即提示冲突。100 个提醒时刻都与事后枚举一致，备用进程各写一条模拟记录，恢复后旧版本生效 0 次。这是同一故障下的批量回放，不能解释为 100 次独立故障或真实任务完成率。未向实际日历或消息系统写入数据。授权失联与撤销另见[实验 07](experiment_07.md)。
