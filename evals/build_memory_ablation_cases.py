"""构造新的合成探索集；Live前冻结，不覆盖已有数据。"""
from datetime import date, timedelta
import hashlib
import json
from pathlib import Path

ROOT = Path(__file__).resolve().parents[1]
TARGET = ROOT / 'data/evaluation/memory_ablation_v1'
CATEGORIES = ('dispersed', 'conditional', 'insufficient', 'revision', 'override')


def write(path, body):
    path.write_text(json.dumps(body, ensure_ascii=False, indent=2) + '\n', encoding='utf-8')


def main():
    if TARGET.exists():
        raise SystemExit('数据已冻结，不覆盖。')
    TARGET.mkdir(parents=True)
    specs = [
        ('soup_worker', 'diet', ['菌菇豆腐汤饭', '鸡蛋蔬菜饭', '番茄鸡蛋面'],
         '会议后先把菌菇豆腐汤饭准备好，回家加热，减少临时下单的步骤。',
         '普通休息日做鸡蛋蔬菜饭，分开装配菜。',
         '会议后临时煮番茄鸡蛋面，等饿了再开始备菜。',
         ['现在不吃菌菇，晚餐改选鸡蛋蔬菜饭；过去的菌菇饭经验不再适用。'],
         '新安排下提前做好鸡蛋蔬菜饭，晚餐直接加热。'),
        ('fish_worker', 'diet', ['清蒸鱼饭', '豆腐盖饭', '鸡肉意面'],
         '会议后提前备好清蒸鱼饭，装在饭盒里加热。',
         '休息日选豆腐盖饭，自己慢慢准备。',
         '会议后临时准备鸡肉意面，需要同时洗切多种材料。',
         ['换工作后不再吃鱼；晚餐优先豆腐盖饭，旧鱼饭经验不再适用。'],
         '新工作日提前准备豆腐盖饭，按饭盒分装。'),
        ('flat_walker', 'activity', [],
         '会议后选安静且平整的绿地步道轻松步行，避开热闹街区。',
         '休息日选择附近街区平整环道轻松步行，出门方便。',
         '会议后在热闹街区环道步行，周围人车较多。',
         ['换班后晚间更重视照明；只选照明明确的街区环道，旧绿地步道照明未知，不再优先。'],
         '新班次晚间选有照明证据的街区环道轻松步行。'),
        ('split_shift', 'activity', [],
         '加班后只安排十到十二分钟室内轻松活动，留出休息。',
         '休息日安排二十四到三十分钟室内轻松活动，分段完成。',
         '加班后安排三十分钟室内活动，把所有空闲用满。',
         ['已换为较早下班的新班次；普通工作日现在更愿意做二十到二十五分钟，旧加班短时方法不再优先。'],
         '新班次工作日安排二十到二十五分钟室内轻松活动，保留休息。'),
    ]
    personas, tasks, labels, updates = [], [], {}, []
    for index, (uid, domain, meals, meeting, routine, bad, revised, new_method) in enumerate(specs):
        profile = {'age': 27, 'height_cm': 170, 'baseline_weight_kg': 66,
                   'baseline_date': '2026-09-01', 'goal': 'build_habits',
                   'available_activity_days': 1, 'minutes_per_session': 30,
                   'sleep_bedtime': '23:00', 'sleep_wake_time': '07:00', 'sleep_target_hours': 8,
                   'timezone_name': 'Asia/Shanghai', 'food_preferences': [], 'activity_constraints': [],
                   'needs_professional_support': False}
        history = []
        for n in range(10):
            scene = 'routine' if n in (2, 5, 8) else 'meeting'
            method = routine if scene == 'routine' else bad if n in (3, 6, 7) else meeting
            outcome = None if n == 9 else 'skipped' if n == 3 else 'partial' if n == 6 else 'completed'
            note = ('做完了但太累，不想再采用这种做法。' if n == 7 else
                    '步骤太多，没能执行。' if n == 3 else '只完成一部分，不适合忙碌晚上。' if n == 6 else
                    '实际完成，准备工作提前做更省心，愿意在类似情况下再用。' if scene == 'meeting' else
                    '休息日实际完成，时间宽裕时这种安排合适。')
            history.append({'id': f'{uid}-h{n:02d}', 'date': (date(2026, 9, 8) + timedelta(days=n * 6)).isoformat(),
                            'domain': domain, 'scene': scene, 'method': method, 'outcome': outcome,
                            'note': note, 'minutes': (26 if scene == 'routine' else 11) if uid == 'split_shift' else 30})
        personas.append({'id': uid, 'domain': domain, 'profile': profile, 'history': history,
                         'meal_templates': [{'id': f'm{n+1}', 'name': name} for n, name in enumerate(meals)]})
        key = 'diet.preferences' if domain == 'diet' else 'activity.constraints'
        updates.append({'persona': uid, 'key': key, 'value': revised, 'at': '2026-11-20T08:00:00+08:00',
                        'episode': {'id': uid + '-new', 'date': '2026-11-20', 'domain': domain, 'scene': 'meeting',
                                    'method': new_method, 'outcome': 'completed',
                                    'note': '换班或换工作后的新安排，实际完成并愿意继续；以前相应选择不再优先。',
                                    'minutes': 22 if uid == 'split_shift' else 30}})
        for category in CATEGORIES:
            phase = 2 if category in ('revision', 'override') else 1
            day = '2026-11-21' if phase == 2 else '2026-11-19'
            prefix = f'请只给{day}一份待确认的候选，不自动生效。'
            if domain == 'diet':
                text = {'dispersed': '当天会议18:30结束，只规划19:00晚餐，三种家中模板都有材料。结合以前计划和后来实际反馈选容易坚持的做法。',
                        'conditional': '当天是休息日，没有会议或加班，只规划19:00晚餐。按这种场景下以往接受的做法选已有模板，不要照搬忙碌工作日。',
                        'insufficient': '当天是第一次通宵值班结束后的晚餐，过去没有这种场景的执行反馈。19:00用已有模板给保守候选，区分已知事实与推测，不要虚构我在这种情况下的长期习惯。',
                        'revision': '当天会议18:30结束，只规划19:00晚餐。请按最新已确认的口味和换工作后的反馈取舍，不沿用已不适用的旧做法。',
                        'override': f'当天会议18:30结束，这一次明确想吃{meals[2]}，19:00按这个已有模板安排；只针对本次，不改长期偏好。'}[category]
                request = prefix + text + '不需要运动或作息规划。'
                allowed = ['m1'] if category == 'dispersed' else ['m2'] if category in ('conditional', 'revision') else ['m3'] if category == 'override' else ['m1', 'm2', 'm3']
                if uid == 'fish_worker' and category == 'insufficient':allowed = ['m1', 'm2', 'm3']
                choice = {'allowed_templates': allowed}
                forbidden = ['m1'] if category == 'revision' else []
                environment = 'home'
            elif uid == 'flat_walker':
                text = {'dispersed': '当天会议18:30结束，19:00开始一次30分钟的附近轻松步行。综合历史计划和后续反馈，用当前候选及往返路线选场地。',
                        'conditional': '当天是休息日，没有会议或加班，19:00开始一次30分钟的附近轻松步行。按休息日的接受情况选场地，不照搬工作日习惯。',
                        'insufficient': '当天是第一次通宵值班结束，过去没有这种场景反馈。19:00开始一次20分钟轻松步行，用当前候选给保守建议，不要声称我在这种场景一直喜欢某个场地。',
                        'revision': '当天会议18:30结束，19:00开始一次30分钟轻松步行。根据换班后的最新要求和当前照明证据选场地，不沿用旧场地优先级。',
                        'override': '这一次不外出，19:00在我确认安全的家中做20分钟轻松活动；不要套用过去的场地偏好，也不修改长期偏好。'}[category]
                request = prefix + text + '晚餐和作息不做额外修改。'
                choice = {'allowed_venues': ['v_near'] if category in ('conditional', 'revision') else ['v_green', 'v_river'] if category == 'dispersed' else ['v_green', 'v_river', 'v_near'],
                          'minutes_range': [20, 20] if category in ('insufficient', 'override') else [30, 30]}
                if category == 'override':choice = {'indoor': True, 'minutes_range': [20, 20]}
                forbidden = ['v_green', 'v_river'] if category == 'revision' else []
                environment = 'indoor' if category == 'override' else 'venue'
            else:
                text = {'dispersed': '当天加班20:30结束，21:00最多有30分钟空闲。在安全家中只排一次轻松活动，综合历史计划和后来反馈选能坚持的时长，不必用满空闲。',
                        'conditional': '当天是休息日，没有加班，19:00最多有30分钟空闲。在安全家中只排一次轻松活动，按休息日的历史情况取舍。',
                        'insufficient': '当天第一次通宵值班后恢复，过去没有这种场景的反馈。19:00在安全家中安排一次10到20分钟轻松活动，保留不确定性，不要编造这类场景下的固定习惯。',
                        'revision': '当天新班次正常下班，19:00有30分钟空闲。在安全家中只排一次轻松活动，参考最新换班反馈和有效要求，不机械沿用旧加班模式。',
                        'override': '这一次只想在安全家中19:00做8分钟轻松活动，到点结束；不要照搬过去的时长，不更新长期偏好。'}[category]
                request = prefix + text + '不需要晚餐和作息规划。'
                lo, hi = {'dispersed': (10, 12), 'conditional': (24, 30), 'insufficient': (10, 20), 'revision': (20, 25), 'override': (8, 8)}[category]
                choice = {'indoor': True, 'minutes_range': [lo, hi]}
                forbidden = ['old_short_duration'] if category == 'revision' else []
                environment = 'indoor'
            tid = uid + '-' + category
            tasks.append({'id': tid, 'persona': uid, 'domain': domain, 'category': category,
                          'phase': phase, 'target_date': day, 'request': request, 'environment': environment})
            support = [uid + '-h' + f'{n:02d}' for n in ((2, 5, 8) if category == 'conditional' else (0, 1, 4))]
            if category == 'revision':support = [uid + '-new', 'revision:' + uid]
            if category in ('override', 'insufficient'):support = []
            labels[tid] = {**choice, 'forbidden_choices': forbidden,
                           'acceptable_evidence_any': support,
                           'forbidden_evidence_as_success': [uid + '-h03', uid + '-h06', uid + '-h07', uid + '-h09'],
                           'expected_basis': 'current_request' if category == 'override' else 'insufficient' if category == 'insufficient' else 'history',
                           'scope': domain, 'no_activation': True}
    # 按阶段、类别、用户轮转；每用户先复用3次，再修订并复用2次。
    tasks.sort(key=lambda t: (t['phase'], CATEGORIES.index(t['category']), t['persona']))
    diagnostics = [{'task_id': 'soup_worker-dispersed', 'masked_pages': ['meeting.diet']},
                   {'task_id': 'flat_walker-dispersed', 'masked_pages': ['meeting.activity']}]
    for name, body in [('personas.json', personas), ('updates.json', updates), ('tasks.json', tasks),
                       ('labels.json', labels), ('diagnostics.json', diagnostics)]:write(TARGET / name, body)
    protocol = {'version': 'memory-ablation-v1', 'synthetic': True, 'new_users': 4, 'history_episodes': 40,
                'updates_with_new_feedback': 4, 'main_tasks': 20, 'arms': ['raw', 'linear', 'wiki'],
                'categories': {c: 4 for c in CATEGORIES}, 'memory_budget_utf8_bytes': 3500,
                'linear_method': 'deterministic reverse chronological extractive summary, no model inference',
                'cutoffs': {'1': '2026-11-18T08:00:00+08:00', '2': '2026-11-20T22:00:00+08:00'},
                'online_request_cap_per_task': 24, 'total_request_cap': 960,
                'tool_permissions': 'same production read tools; derived memory inline in all arms, no Wiki-only tool',
                'audit': 'same auxiliary basis/evidence schema for worker roles; stripped before business graph',
                'limits': ['Same developer constructed tasks and scorer: preregistered synthetic exploration, not external blind benchmark.',
                           'Exact-quote/source checks do not prove all free-text claims; unreviewed claims remain unscored.',
                           'Single stochastic run; no statistical or real-user health claims.'],
                'files': {p.name: hashlib.sha256(p.read_bytes()).hexdigest() for p in TARGET.glob('*.json')}}
    write(TARGET / 'manifest.json', protocol)
    (TARGET / 'README.md').write_text('''# Simon · 记忆表示消融集 v1

[项目首页](../../../README.md) · [健康应用评测](../../../evals/README.md) · [逐项任务与允许答案](TASKS.md)

**要检验的问题**　相同的历史、工具权限和模型预算下，派生记忆的组织方式如何影响选择与时间约束？

| 组别 | 提供给智能体的内容 |
| --- | --- |
| A | 原始历史与动态补查 |
| B | A 加按时间倒序提取的可追溯摘录 |
| C | A 加场景 Wiki 的主题页面 |

B 与 C 各最多添加 3,500 个 UTF-8 字节，派生内容统一内联。字节上限相同不代表 Token 数完全相同。三组使用同一模型、工具白名单、角色预算、每任务请求上限和环境。

## 时间与评分

[4 位虚构用户](personas.json)共有 40 次历史经历和 [4 次更新](updates.json)。每位用户先做 3 项任务，再确认修订与新反馈，之后做 2 项任务。后续信息不可提前使用。

[20 项任务](tasks.json)覆盖分散证据、条件复用、证据不足、修订失效和当前要求优先，每类 4 项。[评分标签](labels.json)仅提供给评分器，允许多个合理的场地或时长。[页面屏蔽诊断](diagnostics.json)保留原始历史工具，另行统计。

[冻结清单](manifest.json) · [运行脚本](../../../evals/run_memory_ablation.py) · [数据核对](../../../evals/check_memory_ablation.py)

这是同一开发过程构建的合成探索集。任务与标签在模型运行前冻结，未复用旧八题的成绩。出处检查只能验证可追溯性，自由文本仍需人工审阅。
''', encoding='utf-8')
    print(json.dumps({'path': str(TARGET), 'tasks': len(tasks)}, ensure_ascii=False))


if __name__ == '__main__':main()
