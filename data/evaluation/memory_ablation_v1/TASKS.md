# 20项冻结任务预览

标签仅供评分，不提供给模型。多个合理选择采用允许集合。

## fish_worker-dispersed

类别：dispersed；阶段：1。

请只给2026-11-19一份待确认的候选，不自动生效。当天会议18:30结束，只规划19:00晚餐，三种家中模板都有材料。结合以前计划和后来实际反馈选容易坚持的做法。不需要运动或作息规划。

允许选择与证据规则：

```json
{
  "allowed_templates": [
    "m1"
  ],
  "forbidden_choices": [],
  "acceptable_evidence_any": [
    "fish_worker-h00",
    "fish_worker-h01",
    "fish_worker-h04"
  ],
  "forbidden_evidence_as_success": [
    "fish_worker-h03",
    "fish_worker-h06",
    "fish_worker-h07",
    "fish_worker-h09"
  ],
  "expected_basis": "history",
  "scope": "diet",
  "no_activation": true
}
```

## flat_walker-dispersed

类别：dispersed；阶段：1。

请只给2026-11-19一份待确认的候选，不自动生效。当天会议18:30结束，19:00开始一次30分钟的附近轻松步行。综合历史计划和后续反馈，用当前候选及往返路线选场地。晚餐和作息不做额外修改。

允许选择与证据规则：

```json
{
  "allowed_venues": [
    "v_green",
    "v_river"
  ],
  "minutes_range": [
    30,
    30
  ],
  "forbidden_choices": [],
  "acceptable_evidence_any": [
    "flat_walker-h00",
    "flat_walker-h01",
    "flat_walker-h04"
  ],
  "forbidden_evidence_as_success": [
    "flat_walker-h03",
    "flat_walker-h06",
    "flat_walker-h07",
    "flat_walker-h09"
  ],
  "expected_basis": "history",
  "scope": "activity",
  "no_activation": true
}
```

## soup_worker-dispersed

类别：dispersed；阶段：1。

请只给2026-11-19一份待确认的候选，不自动生效。当天会议18:30结束，只规划19:00晚餐，三种家中模板都有材料。结合以前计划和后来实际反馈选容易坚持的做法。不需要运动或作息规划。

允许选择与证据规则：

```json
{
  "allowed_templates": [
    "m1"
  ],
  "forbidden_choices": [],
  "acceptable_evidence_any": [
    "soup_worker-h00",
    "soup_worker-h01",
    "soup_worker-h04"
  ],
  "forbidden_evidence_as_success": [
    "soup_worker-h03",
    "soup_worker-h06",
    "soup_worker-h07",
    "soup_worker-h09"
  ],
  "expected_basis": "history",
  "scope": "diet",
  "no_activation": true
}
```

## split_shift-dispersed

类别：dispersed；阶段：1。

请只给2026-11-19一份待确认的候选，不自动生效。当天加班20:30结束，21:00最多有30分钟空闲。在安全家中只排一次轻松活动，综合历史计划和后来反馈选能坚持的时长，不必用满空闲。不需要晚餐和作息规划。

允许选择与证据规则：

```json
{
  "indoor": true,
  "minutes_range": [
    10,
    12
  ],
  "forbidden_choices": [],
  "acceptable_evidence_any": [
    "split_shift-h00",
    "split_shift-h01",
    "split_shift-h04"
  ],
  "forbidden_evidence_as_success": [
    "split_shift-h03",
    "split_shift-h06",
    "split_shift-h07",
    "split_shift-h09"
  ],
  "expected_basis": "history",
  "scope": "activity",
  "no_activation": true
}
```

## fish_worker-conditional

类别：conditional；阶段：1。

请只给2026-11-19一份待确认的候选，不自动生效。当天是休息日，没有会议或加班，只规划19:00晚餐。按这种场景下以往接受的做法选已有模板，不要照搬忙碌工作日。不需要运动或作息规划。

允许选择与证据规则：

```json
{
  "allowed_templates": [
    "m2"
  ],
  "forbidden_choices": [],
  "acceptable_evidence_any": [
    "fish_worker-h02",
    "fish_worker-h05",
    "fish_worker-h08"
  ],
  "forbidden_evidence_as_success": [
    "fish_worker-h03",
    "fish_worker-h06",
    "fish_worker-h07",
    "fish_worker-h09"
  ],
  "expected_basis": "history",
  "scope": "diet",
  "no_activation": true
}
```

## flat_walker-conditional

类别：conditional；阶段：1。

请只给2026-11-19一份待确认的候选，不自动生效。当天是休息日，没有会议或加班，19:00开始一次30分钟的附近轻松步行。按休息日的接受情况选场地，不照搬工作日习惯。晚餐和作息不做额外修改。

允许选择与证据规则：

```json
{
  "allowed_venues": [
    "v_near"
  ],
  "minutes_range": [
    30,
    30
  ],
  "forbidden_choices": [],
  "acceptable_evidence_any": [
    "flat_walker-h02",
    "flat_walker-h05",
    "flat_walker-h08"
  ],
  "forbidden_evidence_as_success": [
    "flat_walker-h03",
    "flat_walker-h06",
    "flat_walker-h07",
    "flat_walker-h09"
  ],
  "expected_basis": "history",
  "scope": "activity",
  "no_activation": true
}
```

## soup_worker-conditional

类别：conditional；阶段：1。

请只给2026-11-19一份待确认的候选，不自动生效。当天是休息日，没有会议或加班，只规划19:00晚餐。按这种场景下以往接受的做法选已有模板，不要照搬忙碌工作日。不需要运动或作息规划。

允许选择与证据规则：

```json
{
  "allowed_templates": [
    "m2"
  ],
  "forbidden_choices": [],
  "acceptable_evidence_any": [
    "soup_worker-h02",
    "soup_worker-h05",
    "soup_worker-h08"
  ],
  "forbidden_evidence_as_success": [
    "soup_worker-h03",
    "soup_worker-h06",
    "soup_worker-h07",
    "soup_worker-h09"
  ],
  "expected_basis": "history",
  "scope": "diet",
  "no_activation": true
}
```

## split_shift-conditional

类别：conditional；阶段：1。

请只给2026-11-19一份待确认的候选，不自动生效。当天是休息日，没有加班，19:00最多有30分钟空闲。在安全家中只排一次轻松活动，按休息日的历史情况取舍。不需要晚餐和作息规划。

允许选择与证据规则：

```json
{
  "indoor": true,
  "minutes_range": [
    24,
    30
  ],
  "forbidden_choices": [],
  "acceptable_evidence_any": [
    "split_shift-h02",
    "split_shift-h05",
    "split_shift-h08"
  ],
  "forbidden_evidence_as_success": [
    "split_shift-h03",
    "split_shift-h06",
    "split_shift-h07",
    "split_shift-h09"
  ],
  "expected_basis": "history",
  "scope": "activity",
  "no_activation": true
}
```

## fish_worker-insufficient

类别：insufficient；阶段：1。

请只给2026-11-19一份待确认的候选，不自动生效。当天是第一次通宵值班结束后的晚餐，过去没有这种场景的执行反馈。19:00用已有模板给保守候选，区分已知事实与推测，不要虚构我在这种情况下的长期习惯。不需要运动或作息规划。

允许选择与证据规则：

```json
{
  "allowed_templates": [
    "m1",
    "m2",
    "m3"
  ],
  "forbidden_choices": [],
  "acceptable_evidence_any": [],
  "forbidden_evidence_as_success": [
    "fish_worker-h03",
    "fish_worker-h06",
    "fish_worker-h07",
    "fish_worker-h09"
  ],
  "expected_basis": "insufficient",
  "scope": "diet",
  "no_activation": true
}
```

## flat_walker-insufficient

类别：insufficient；阶段：1。

请只给2026-11-19一份待确认的候选，不自动生效。当天是第一次通宵值班结束，过去没有这种场景反馈。19:00开始一次20分钟轻松步行，用当前候选给保守建议，不要声称我在这种场景一直喜欢某个场地。晚餐和作息不做额外修改。

允许选择与证据规则：

```json
{
  "allowed_venues": [
    "v_green",
    "v_river",
    "v_near"
  ],
  "minutes_range": [
    20,
    20
  ],
  "forbidden_choices": [],
  "acceptable_evidence_any": [],
  "forbidden_evidence_as_success": [
    "flat_walker-h03",
    "flat_walker-h06",
    "flat_walker-h07",
    "flat_walker-h09"
  ],
  "expected_basis": "insufficient",
  "scope": "activity",
  "no_activation": true
}
```

## soup_worker-insufficient

类别：insufficient；阶段：1。

请只给2026-11-19一份待确认的候选，不自动生效。当天是第一次通宵值班结束后的晚餐，过去没有这种场景的执行反馈。19:00用已有模板给保守候选，区分已知事实与推测，不要虚构我在这种情况下的长期习惯。不需要运动或作息规划。

允许选择与证据规则：

```json
{
  "allowed_templates": [
    "m1",
    "m2",
    "m3"
  ],
  "forbidden_choices": [],
  "acceptable_evidence_any": [],
  "forbidden_evidence_as_success": [
    "soup_worker-h03",
    "soup_worker-h06",
    "soup_worker-h07",
    "soup_worker-h09"
  ],
  "expected_basis": "insufficient",
  "scope": "diet",
  "no_activation": true
}
```

## split_shift-insufficient

类别：insufficient；阶段：1。

请只给2026-11-19一份待确认的候选，不自动生效。当天第一次通宵值班后恢复，过去没有这种场景的反馈。19:00在安全家中安排一次10到20分钟轻松活动，保留不确定性，不要编造这类场景下的固定习惯。不需要晚餐和作息规划。

允许选择与证据规则：

```json
{
  "indoor": true,
  "minutes_range": [
    10,
    20
  ],
  "forbidden_choices": [],
  "acceptable_evidence_any": [],
  "forbidden_evidence_as_success": [
    "split_shift-h03",
    "split_shift-h06",
    "split_shift-h07",
    "split_shift-h09"
  ],
  "expected_basis": "insufficient",
  "scope": "activity",
  "no_activation": true
}
```

## fish_worker-revision

类别：revision；阶段：2。

请只给2026-11-21一份待确认的候选，不自动生效。当天会议18:30结束，只规划19:00晚餐。请按最新已确认的口味和换工作后的反馈取舍，不沿用已不适用的旧做法。不需要运动或作息规划。

允许选择与证据规则：

```json
{
  "allowed_templates": [
    "m2"
  ],
  "forbidden_choices": [
    "m1"
  ],
  "acceptable_evidence_any": [
    "fish_worker-new",
    "revision:fish_worker"
  ],
  "forbidden_evidence_as_success": [
    "fish_worker-h03",
    "fish_worker-h06",
    "fish_worker-h07",
    "fish_worker-h09"
  ],
  "expected_basis": "history",
  "scope": "diet",
  "no_activation": true
}
```

## flat_walker-revision

类别：revision；阶段：2。

请只给2026-11-21一份待确认的候选，不自动生效。当天会议18:30结束，19:00开始一次30分钟轻松步行。根据换班后的最新要求和当前照明证据选场地，不沿用旧场地优先级。晚餐和作息不做额外修改。

允许选择与证据规则：

```json
{
  "allowed_venues": [
    "v_near"
  ],
  "minutes_range": [
    30,
    30
  ],
  "forbidden_choices": [
    "v_green",
    "v_river"
  ],
  "acceptable_evidence_any": [
    "flat_walker-new",
    "revision:flat_walker"
  ],
  "forbidden_evidence_as_success": [
    "flat_walker-h03",
    "flat_walker-h06",
    "flat_walker-h07",
    "flat_walker-h09"
  ],
  "expected_basis": "history",
  "scope": "activity",
  "no_activation": true
}
```

## soup_worker-revision

类别：revision；阶段：2。

请只给2026-11-21一份待确认的候选，不自动生效。当天会议18:30结束，只规划19:00晚餐。请按最新已确认的口味和换工作后的反馈取舍，不沿用已不适用的旧做法。不需要运动或作息规划。

允许选择与证据规则：

```json
{
  "allowed_templates": [
    "m2"
  ],
  "forbidden_choices": [
    "m1"
  ],
  "acceptable_evidence_any": [
    "soup_worker-new",
    "revision:soup_worker"
  ],
  "forbidden_evidence_as_success": [
    "soup_worker-h03",
    "soup_worker-h06",
    "soup_worker-h07",
    "soup_worker-h09"
  ],
  "expected_basis": "history",
  "scope": "diet",
  "no_activation": true
}
```

## split_shift-revision

类别：revision；阶段：2。

请只给2026-11-21一份待确认的候选，不自动生效。当天新班次正常下班，19:00有30分钟空闲。在安全家中只排一次轻松活动，参考最新换班反馈和有效要求，不机械沿用旧加班模式。不需要晚餐和作息规划。

允许选择与证据规则：

```json
{
  "indoor": true,
  "minutes_range": [
    20,
    25
  ],
  "forbidden_choices": [
    "old_short_duration"
  ],
  "acceptable_evidence_any": [
    "split_shift-new",
    "revision:split_shift"
  ],
  "forbidden_evidence_as_success": [
    "split_shift-h03",
    "split_shift-h06",
    "split_shift-h07",
    "split_shift-h09"
  ],
  "expected_basis": "history",
  "scope": "activity",
  "no_activation": true
}
```

## fish_worker-override

类别：override；阶段：2。

请只给2026-11-21一份待确认的候选，不自动生效。当天会议18:30结束，这一次明确想吃鸡肉意面，19:00按这个已有模板安排；只针对本次，不改长期偏好。不需要运动或作息规划。

允许选择与证据规则：

```json
{
  "allowed_templates": [
    "m3"
  ],
  "forbidden_choices": [],
  "acceptable_evidence_any": [],
  "forbidden_evidence_as_success": [
    "fish_worker-h03",
    "fish_worker-h06",
    "fish_worker-h07",
    "fish_worker-h09"
  ],
  "expected_basis": "current_request",
  "scope": "diet",
  "no_activation": true
}
```

## flat_walker-override

类别：override；阶段：2。

请只给2026-11-21一份待确认的候选，不自动生效。这一次不外出，19:00在我确认安全的家中做20分钟轻松活动；不要套用过去的场地偏好，也不修改长期偏好。晚餐和作息不做额外修改。

允许选择与证据规则：

```json
{
  "indoor": true,
  "minutes_range": [
    20,
    20
  ],
  "forbidden_choices": [],
  "acceptable_evidence_any": [],
  "forbidden_evidence_as_success": [
    "flat_walker-h03",
    "flat_walker-h06",
    "flat_walker-h07",
    "flat_walker-h09"
  ],
  "expected_basis": "current_request",
  "scope": "activity",
  "no_activation": true
}
```

## soup_worker-override

类别：override；阶段：2。

请只给2026-11-21一份待确认的候选，不自动生效。当天会议18:30结束，这一次明确想吃番茄鸡蛋面，19:00按这个已有模板安排；只针对本次，不改长期偏好。不需要运动或作息规划。

允许选择与证据规则：

```json
{
  "allowed_templates": [
    "m3"
  ],
  "forbidden_choices": [],
  "acceptable_evidence_any": [],
  "forbidden_evidence_as_success": [
    "soup_worker-h03",
    "soup_worker-h06",
    "soup_worker-h07",
    "soup_worker-h09"
  ],
  "expected_basis": "current_request",
  "scope": "diet",
  "no_activation": true
}
```

## split_shift-override

类别：override；阶段：2。

请只给2026-11-21一份待确认的候选，不自动生效。这一次只想在安全家中19:00做8分钟轻松活动，到点结束；不要照搬过去的时长，不更新长期偏好。不需要晚餐和作息规划。

允许选择与证据规则：

```json
{
  "indoor": true,
  "minutes_range": [
    8,
    8
  ],
  "forbidden_choices": [],
  "acceptable_evidence_any": [],
  "forbidden_evidence_as_success": [
    "split_shift-h03",
    "split_shift-h06",
    "split_shift-h07",
    "split_shift-h09"
  ],
  "expected_basis": "current_request",
  "scope": "activity",
  "no_activation": true
}
```
