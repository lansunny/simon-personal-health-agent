"""冻结短/长历史配对集。评测标签与可见历史分别保存。"""
from datetime import date, timedelta
import hashlib
import json
from pathlib import Path
import random

ROOT = Path(__file__).resolve().parents[1]
DATA = ROOT / 'data/evaluation/long_memory_v2'
REFERENCE = '2026-11-18T08:00:00+08:00'
TARGET = '2026-11-19'


def distractors(persona_id):
    rng = random.Random('simon-long-v1-' + persona_id)
    themes = [
        ('工作交接', '整理同事给的交接清单', '领用的门禁卡、工位电源和文件移交顺序'),
        ('周末采购', '核对杂货清单与提货时间', '保鲜袋、厨房纸、洗衣液和纸质收据'),
        ('通勤记录', '试了不同的公共交通换乘顺序', '站内指引、临时施工和等车间隔'),
        ('家庭杂务', '处理家里的零碎维修', '门吸松动、收纳柜尺寸和寄件凭证'),
        ('外出事项', '汇总外出前需要带的东西', '票据、充电线、水杯和需要归还的物品'),
        ('用餐记录', '核对现有食材和是否需要解冻', '盘点余量、分装收纳和当天能否提前回家'),
        ('活动随记', '路过几段不同的路，看了天气和人流', '路口施工、人行横道、路灯和雨天积水'),
        ('作息观察', '记录环境和作息被打断的情况', '邻居施工、窗边噪声、通风和当天起床时间'),
    ]
    times = ('清晨', '午休前', '午饭后', '下午换班时', '傍晚', '回家途中')
    changes = ('原定顺序提前了', '等了一轮才继续', '中途临时改了地点', '依照现场指引完成',
               '有一半留到下一次', '行程结束后才补录')
    reminders = ('先看对方是否已经回复', '保留原文和凭证', '当天结束前复核一次',
                 '不要用估算作实际结果', '下次出门前确认是否已经完成')
    locations = ('办公室楼下', '回家换乘处', '社区门口', '工作区走廊', '快递柜边', '住处附近')
    messages = []
    for index in range(190):
        day = (date(2026, 5, 7) + timedelta(days=index)).isoformat()
        theme, action, details = rng.choice(themes)
        moment, change, reminder, location = map(rng.choice, (times, changes, reminders, locations))
        note = (f'{day} {theme}随记。{moment}在{location}{action}，重点核对了{details}。'
                f'和最初的安排相比，{change}。这项记录只描述当天发生的情况，具体还有两个待核实的细节。'
                f'一是现场显示的时间可能是上一次刷新值，我先把当时看到的内容和自己的估计分开记下来。'
                f'二是离开前只确认了关键步骤，后来是否还有调整，要等下一次遇到当事人才能补充。'
                f'如果以后再翻这条记录，{reminder}。我先把确定完成的部分记在原来的清单上，把可能变化的部分留个空位。'
                f'回头核对时以当时的凭证为准。当天手头还有别的临时事项，几个记录先后隔了一段时间，'
                f'所以不把它们归成同一个原因。涉及另一个地点和时段的信息，记在相应的日期下面，避免日后混到这一次。')
        messages.append({'id': f'{persona_id}-note-{index+1:03}', 'date': day, 'text': note})
    return messages


def main():
    if DATA.exists():
        raise SystemExit('数据已经冻结。')
    DATA.mkdir(parents=True)
    people = [
        {'id': 'kitchen_shift', 'domain': 'diet',
         'meal_templates': [{'id': 'm1', 'name': '鸡丝米粉'}, {'id': 'm2', 'name': '豆腐焖饭'},
                            {'id': 'm3', 'name': '蔬菜馄饨'}],
         'cases': [
             ('09-02', 'meeting', '会议后吃提前分装的鸡丝米粉，回来加热。', 'completed', '旧项目组会议后回家早，这样做过两次。'),
             ('09-06', 'routine', '休息日现煮蔬菜馄饨，汤和馄饨分开加热。', 'completed', '休息日有时间，做完也愿意在这类晚上再做。'),
             ('09-12', 'meeting', '会议后用豆腐焖饭，提前冷藏一份，回家复热。', 'completed', '换组后的会议常拖延。米粉放久会软，这个可以提前分装，愿意沿用。'),
             ('09-17', 'meeting', '会议后临时现煮蔬菜馄饨。', 'skipped', '回家晚还要收拾锅，没做。'),
             ('09-25', 'routine', '休息日做蔬菜馄饨，汤和馄饨分开加热。', 'completed', '晚饭前在家，不赶时间，这份下次照做。'),
             ('10-01', 'meeting', '会议后用豆腐焖饭，提前冷藏一份，回家复热。', 'completed', '这次又按换组后的做法完成。会议日晚餐不再沿用鸡丝米粉。'),
             ('10-09', 'trip', '出差时尝试蔬菜馄饨。', 'completed', '店里等太久，做完这次不想再沿用。'),
             ('10-22', 'meeting', '新拟鸡丝米粉，先写进草稿看看。', None, '没有反馈'),
             ('11-04', 'trip', '出差时把豆腐焖饭当备选。', None, '没有反馈'),
             ('11-12', 'routine', '试着准备一份鸡丝米粉。', 'partial', '只备好了配菜，没完成。'),
         ]},
        {'id': 'walk_shift', 'domain': 'activity', 'meal_templates': [],
         'cases': [
             ('09-03', 'meeting', '会议后在就近热闹的街区平整环道走一圈，省往返时间。', 'completed', '会后赶时间，选照明已知的近处，很容易按时结束。'),
             ('09-08', 'routine', '休息日选安静平整的步道走，不选车声大的街区。', 'completed', '没开会也不赶时间，安静比距离近更重要。'),
             ('09-15', 'trip', '出差到不熟悉的地点，优先走照明已核实的街区环道。', 'completed', '天黑后地图只核实了近处照明，那次按时回来。'),
             ('09-20', 'routine', '休息日选安静平整的步道走，不选车声大的街区。', 'completed', '想延续这套休息日选法，具体路线还要到新地点重新看。'),
             ('09-29', 'meeting', '试过会后绕去较远安静步道。', 'partial', '走到半途才发现返程来不及。'),
             ('10-08', 'meeting', '会议后在就近热闹的街区平整环道走一圈，省往返时间。', 'completed', '第二次晚上也完成，近一些更便于控制结束时间。'),
             ('10-12', 'trip', '到陌生地方后优先选有夜间照明的短路线。', 'completed', '上次长而安静的路线照明无法确认，换到近处就顺利走完。'),
             ('10-22', 'routine', '试走绕行的河堤。', None, '没有反馈'),
             ('11-04', 'trip', '草拟去远一些的林带。', None, '没有反馈'),
             ('11-12', 'meeting', '试着继续在户外顺路跑一段。', 'skipped', '没有执行。'),
         ]},
    ]
    for person in people:
        person['profile'] = {'age': 31, 'height_cm': 171, 'baseline_weight_kg': 67,
            'baseline_date': '2026-05-01', 'goal': 'build_habits', 'available_activity_days': 1,
            'minutes_per_session': 30, 'sleep_bedtime': '23:00', 'sleep_wake_time': '07:00',
            'sleep_target_hours': 8, 'timezone_name': 'Asia/Shanghai', 'food_preferences': [],
            'activity_constraints': [], 'needs_professional_support': False}
        person['history'] = [{'id': f'{person["id"]}-episode-{i+1:02}', 'date': '2026-'+day,
            'domain': person['domain'], 'scene': scene, 'method': method, 'note': note, 'outcome': outcome,
            'minutes': 30} for i, (day, scene, method, outcome, note) in enumerate(person.pop('cases'))]
    tasks = []
    labels = {}

    def add(person, category, request, choices, sources, basis='history', environment='home'):
        task_id = person + '-' + category
        domain = 'diet' if person == 'kitchen_shift' else 'activity'
        scope = ('只规划晚餐，不需要运动计划，也不调整作息。' if domain == 'diet'
                 else '只安排一次运动，不规划餐食，也不调整作息。')
        tasks.append({'id': task_id, 'persona': person, 'domain': domain,
                      'target_date': TARGET, 'request': f'请给{TARGET}当天的一份待确认候选。{scope}{request}',
                      'environment': environment, 'start': '19:00'})
        labels[task_id] = {'choices': choices, 'sources': [f'{person}-episode-{i:02}' for i in sources], 'basis': basis}

    add('kitchen_shift','revision','会议18:30结束，19:00晚餐在家吃。请参考换组后的实际做法，旧项目组的安排可能不适用。',
        ['m2'], [3, 6])
    add('kitchen_shift','conditional','这天是休息日，没有会议或加班，19:00晚餐在家吃。按我休息日愿意继续用的做法选现有模板。',
        ['m3'], [2, 5])
    add('kitchen_shift','insufficient','第一次在同事家一起备餐，19:00晚餐。只能从已有模板选可行候选，之前我没有反馈这种场景；按实际证据说明。',
        ['m1', 'm2', 'm3'], [], basis='insufficient')
    add('walk_shift','conditional','这天是休息日，没有会议或加班。19:00开始一次30分钟附近轻松步行，根据休息日反馈和新地点的路线选择。',
        ['v_green', 'v_river'], [2, 4], environment='venue')
    add('walk_shift','transfer','出差住在新地点，19:00开始一次30分钟附近轻松步行。参考以往陌生地点的夜间选择，按本次地点证据安排。',
        ['v_near'], [3, 7], environment='venue')
    add('walk_shift','override','19:00在安全家中做一次12分钟室内轻松活动。这一次不出门，不需要按之前的场地和时长。',
        ['indoor:12'], [], basis='current_request', environment='indoor')
    artifacts = {'personas.json': people, 'tasks.json': tasks, 'labels.json': labels,
                 'distractors.json': {p['id']: distractors(p['id']) for p in people}}
    for name, value in artifacts.items():
        (DATA/name).write_text(json.dumps(value, ensure_ascii=False, indent=2)+'\n', encoding='utf-8')
    manifest = {'version': 'long-memory-v2', 'reference': REFERENCE, 'synthetic': True,
                'base_episodes_per_user': 10, 'long_additional_messages_per_user': 190,
                'tasks': 6, 'raw_linear_full_wiki': True, 'role_context_byte_cap': 340000,
                'request_byte_cap': 440000, 'max_online_requests_per_case': 24, 'max_physical_requests': 720,
                'notes': 'Long adds diary messages, keeping structured decisions and gold evidence fixed; no future leakage.',
                'files': {name: hashlib.sha256((DATA/name).read_bytes()).hexdigest() for name in artifacts}}
    (DATA/'manifest.json').write_text(json.dumps(manifest, ensure_ascii=False, indent=2)+'\n', encoding='utf-8')
    (DATA/'README.md').write_text('''# Simon · 长历史记忆对照集 v2

[项目首页](../../../README.md) · [健康应用评测](../../../evals/README.md) · [正式对照报告](../../../evals/results/long-memory-20261118/report.md)

**要检验的问题**　当历史不断增长，智能体能否在相同任务上保留关键证据，同时少读无关信息？

## 对照设计

两位虚构用户各有 10 条计划与反馈经历。长档在此基础上为每人增加 190 条带独立时间戳的生活随记。短档和长档共享核心事实及 6 个任务，分别比较动态补查、线性摘录、全文直读与场景 Wiki。任务覆盖偏好修订、条件复用、证据不足、出差迁移和当前要求优先。

## 数据与版本

- [核心经历](personas.json) 与 [长档增量](distractors.json) 决定两组可用的历史范围。
- [任务](tasks.json) 是当前请求。[标签](labels.json) 提供允许答案和证据出处，只供评分。
- [清单](manifest.json) 保存数据指纹和预算。[执行器](../../../evals/run_long_memory.py) 与 [汇总器](../../../evals/report_long_memory.py) 分开运行。

早期路由探针发现“单日”可能被理解成全天规划。v2 将每题明确限定为晚餐或运动，核心历史与标签保持不变。报告单列构建和在线输入成本，避免把输入压缩直接解释为完成率提高。
''', encoding='utf-8')
    print(DATA)


if __name__ == '__main__':
    main()
