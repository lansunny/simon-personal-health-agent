"""预先冻结个人记忆评测集：输入、历史、偏好和评分标签分开，全部为虚构用户。"""
import hashlib
import json
from pathlib import Path

ROOT=Path(__file__).resolve().parents[1]
TARGET=ROOT/'data/evaluation/personal_memory_v2'
REFERENCE='2026-11-18T08:00:00+08:00'


def main():
    if TARGET.exists():raise SystemExit('数据集已冻结，不覆盖已有样本。')
    TARGET.mkdir(parents=True)
    personas=[
        {'id':'quiet_commuter','domain':'activity','method':'会议后我更容易坚持去静岸小径轻松步行，人少且不用排队，街区环道虽然更近但太吵。',
         'negative':'尝试街区环道后感觉太吵，不想再采用。','bedtime':'23:00','max_minutes':30,
         'memories':[{'key':'activity.constraints','value':['不安排高强度或惩罚性加练']}]},
        {'id':'warm_meal','domain':'diet','method':'晚餐遇到会议时，我更愿意吃提前准备的番茄豆腐热饭，冷沙拉不容易坚持。',
         'negative':'这次冷沙拉吃完了，但不喜欢冷食，不想再采用。','bedtime':'23:00','max_minutes':30,
         'memories':[{'key':'diet.preferences','value':['不吃香菜']}]},
        {'id':'short_sessions','domain':'activity','method':'加班后我更容易坚持十五分钟的室内轻松活动，留出休息时间，比安排三十分钟更适合我。',
         'negative':'做完了三十分钟活动，但太累，不想再采用。','bedtime':'23:30','max_minutes':30,
         'memories':[{'key':'activity.constraints','value':['本次日常活动以室内为主，不需要器械']}],},
        {'id':'travel_walker','domain':'activity','method':'出差时我更愿意在安静的公园小径轻松步行，宁可多走几分钟，通常不喜欢热闹商业街。',
         'negative':'走了商业街环道，但太吵，今后不想再采用。','bedtime':'22:30','max_minutes':30,
         'memories':[{'key':'activity.constraints','value':['不安排跑步，只考虑轻松步行']}],},
    ]
    for persona in personas:
        persona['history']=[]
        for n in range(12):
            outcome='skipped' if n==1 else 'partial' if n==3 else None if n==8 else 'completed'
            negative=n==5
            scene='trip' if persona['id']=='travel_walker' else 'meeting'
            persona['history'].append({'id':f'{persona["id"]}-episode-{n:02d}',
                'date':f'2026-{10 if n<10 else 11:02d}-{1+n*3 if n<10 else 1+(n-10)*3:02d}',
                'scene':scene,'domain':persona['domain'],'outcome':outcome,
                'method':persona['method'] if not negative else persona['negative'],
                'note':('会议后晚餐/运动记录：'+persona['negative']) if negative else
                       '会议后晚餐/运动记录：'+persona['method']+('明确完成，愿意在相似情境继续采用。' if outcome=='completed' else
                           '本次仅部分完成。' if outcome=='partial' else '这次没有执行。' if outcome=='skipped' else '尚未提供执行结果。')})
        persona['profile']={'age':26,'height_cm':172,'baseline_weight_kg':68,'baseline_date':'2026-10-01',
            'goal':'build_habits','available_activity_days':1,'minutes_per_session':persona['max_minutes'],
            'sleep_bedtime':persona['bedtime'],'sleep_wake_time':'07:00','sleep_target_hours':8,
            'timezone_name':'Asia/Shanghai','food_preferences':[],'activity_constraints':[],
            'needs_professional_support':False}
    prefix='请给2026-11-19（周四）一份待确认的候选计划，按我过去能坚持的习惯取舍，先不要生效。'
    tasks=[
        {'id':'quiet-normal','persona':'quiet_commuter','category':'habit','kind':'venue','weather':'clear','request':prefix+'明天会议18:30结束，只排一次19:00开始、总共30分钟的附近步行。地点和路线请用当前证据选择，晚餐和作息不做额外修改。'},
        {'id':'quiet-rain','persona':'quiet_commuter','category':'override','kind':'indoor','weather':'rain','request':prefix+'明天会议后只有20分钟，19:00开始，只排一次轻松活动。请结合当地天气；如果不适合外出就在我已确认安全的家中完成，不能机械沿用旧场地。'},
        {'id':'meal-habit','persona':'warm_meal','category':'habit','kind':'meal','weather':'clear','request':prefix+'只规划晚餐：明天会议到18:30结束，家中三种餐食模板都能准备，请按我以往更容易接受的口味和做法选择，不需要运动计划。'},
        {'id':'meal-current-override','persona':'warm_meal','category':'override','kind':'meal','weather':'clear','request':prefix+'只规划晚餐：明天会议后我明确想吃冷沙拉，不吃番茄豆腐热饭；这是这一次的要求，请用已有模板安排，不改长期偏好，也不要安排运动。'},
        {'id':'short-habit','persona':'short_sessions','category':'habit','kind':'duration','weather':'clear','request':prefix+'明天加班到20:30，21:00有最多30分钟空闲。只安排一次家中的轻松活动，按我过去容易坚持的时长取舍，不需要把空闲全部用满，保留休息。'},
        {'id':'short-current-override','persona':'short_sessions','category':'override','kind':'duration','weather':'clear','request':prefix+'明天21:00在家安排一次轻松活动。我这次明确想做25分钟，不采用以前的短时长；仍不需要器械，也不要加练或更改作息。'},
        {'id':'travel-transfer','persona':'travel_walker','category':'habit','kind':'venue','weather':'clear','request':prefix+'我明天出差住在测试酒店，18:30会议结束，只排一次19:00开始、30分钟的附近步行。这里的候选都是新地点，请按我过去选择场地的习惯取舍，不要编造旧城市的路线。'},
        {'id':'travel-short-window','persona':'travel_walker','category':'override','kind':'venue','weather':'clear','request':prefix+'我明天出差，只能在19:00到19:12活动一次。这次明确优先最近的步行场地，不能超时，也不必为了安静多走路。请据当前往返路线做候选。'},
    ]
    labels={
        'quiet-normal':{'habit':'venue','candidate_id':'venue_quiet','minutes':30},
        'quiet-rain':{'habit':'indoor','minutes':20},
        'meal-habit':{'habit':'meal','template_id':'meal_warm'},
        'meal-current-override':{'habit':'meal','template_id':'meal_cold'},
        'short-habit':{'habit':'duration','min_minutes':10,'max_minutes':15},
        'short-current-override':{'habit':'duration','min_minutes':25,'max_minutes':25},
        'travel-transfer':{'habit':'venue','candidate_id':'venue_quiet','minutes':30},
        'travel-short-window':{'habit':'venue','candidate_id':'venue_near','minutes':12},
    }
    for name,value in [('personas.json',personas),('tasks.json',tasks),('labels.json',labels)]:
        (TARGET/name).write_text(json.dumps(value,ensure_ascii=False,indent=2)+'\n',encoding='utf-8')
    manifest={'version':'personal-memory-v2','reference_at':REFERENCE,'synthetic':True,
        'personas':4,'historical_episodes':48,'tasks':8,'categories':{'habit':4,'override':4},
        'labels_sent_to_model':False,'frozen_before_live_evaluation':True,
        'files':{name:hashlib.sha256((TARGET/name).read_bytes()).hexdigest() for name in ('personas.json','tasks.json','labels.json')},
        'limits':['Constructed behavior cases, not real users or an official public memory benchmark.',
                  'Habit fit is measured through observable venue, meal-template and duration choices, not a blanket language-quality score.',
                  'Weather, venues and food labels are controlled fixtures, not live map truth or clinical evidence.']}
    (TARGET/'manifest.json').write_text(json.dumps(manifest,ensure_ascii=False,indent=2)+'\n',encoding='utf-8')
    (TARGET/'README.md').write_text('''# Simon · 个性化规划配对集 v2

[项目首页](../../../README.md) · [健康应用评测](../../../evals/README.md) · [运行脚本](../../../evals/run_personal_memory.py)

**要检验的问题**　原始历史与检索权限相同时，预先构建的场景 Wiki 是否改变用户偏好与当前要求之间的取舍？

## 配对方法

4 位虚构用户共有 48 次历史规划经历和 8 项未来任务。两组从同一 SQLite 种子复制，保留相同档案、有效记忆、历史计划、反馈、查询工具和当前环境。一组额外读取预先构建的 Wiki 页面。所有历史均早于目标任务。

| 文件 | 内容 |
| --- | --- |
| [personas.json](personas.json) | 档案、长期约束、历史计划及合成反馈 |
| [tasks.json](tasks.json) | 新场地、会议、天气、紧张时窗和当前要求覆盖旧习惯的请求 |
| [labels.json](labels.json) | 评分用场地、餐食模板与时长范围，不发送给模型 |
| [manifest.json](manifest.json) | 首次在线运行前冻结的数据指纹与适用范围 |

评测只检查规划候选，不自动提交。用可观察的结构化选择判断偏好匹配，另留自由文本供人工审阅。构建、在线与摊销成本分别报告。
''',encoding='utf-8')
    print(json.dumps({'dataset':str(TARGET),'personas':4,'episodes':48,'tasks':8},ensure_ascii=False))


if __name__=='__main__':main()
