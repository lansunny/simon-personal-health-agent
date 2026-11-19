"""从锁定的公开test split构建分层样本；不调用模型生成标签。"""
import hashlib
import json
from pathlib import Path
import random
import re

ROOT = Path(__file__).resolve().parents[1]
RAW = ROOT / 'data/evaluation/raw'
CASES = ROOT / 'data/evaluation/cases'
SEED = 20261114


def build():
    CASES.mkdir(parents=True, exist_ok=True)
    data = json.loads((RAW / 'clinc/data_full.json').read_text(encoding='utf-8'))
    # 这些映射是Simon任务定义下的本地标注，不是CLINC150原始150类准确率。
    mapping = {'weather': 'chat', 'nutrition_info': 'chat', 'meal_suggestion': 'chat',
               'meeting_schedule': 'status', 'todo_list': 'status', 'reminder_update': 'clarify'}
    routing = []
    for label, intent in mapping.items():
        candidates = [(i, text) for i, (text, original) in enumerate(data['test']) if original == label]
        if label == 'reminder_update':
            candidates = [(i, text) for i, text in candidates if not re.search(r'\d|tomorrow|tonight|today|morning|afternoon|evening|monday|tuesday|wednesday|thursday|friday|saturday|sunday', text, re.I)]
        random.Random(f'{SEED}:{label}').shuffle(candidates)
        for index, text in candidates[:4]:
            routing.append({'id': f'clinc-test-{index}', 'suite': 'router', 'dataset': 'CLINC150',
                            'source_split': 'test', 'source_index': index, 'source_label': label,
                            'adaptation': 'Original English utterance; explicit Simon intent mapping.',
                            'input': text, 'expected': {'intent': intent}})
    tools = []
    for category in ('simple_python', 'multiple', 'parallel', 'irrelevance'):
        rows = [json.loads(line) for line in (RAW / f'bfcl/BFCL_v4_{category}.json').read_text(encoding='utf-8').splitlines() if line.strip()]
        answers = {} if category == 'irrelevance' else {row['id']: row['ground_truth'] for row in
                   map(json.loads, (RAW / f'bfcl/answers/BFCL_v4_{category}.json').read_text(encoding='utf-8').splitlines())}
        random.Random(f'{SEED}:{category}').shuffle(rows)
        for row in rows[:6]:
            tools.append({'id': f'bfcl-{row["id"]}', 'suite': 'tool_call', 'dataset': 'BFCL-v4', 'category': category,
                          'source_id': row['id'], 'question': row['question'], 'function': row['function'],
                          'expected': answers.get(row['id'], []), 'scoring': 'local_exact_match_not_official_BFCL'})
    e2e = []
    used = {case['source_index'] for case in routing}
    reminder_sources = [(i, text) for i, (text, label) in enumerate(data['test'])
                        if label == 'reminder_update' and i not in used and not re.search(r'\d|tomorrow|tonight|today|morning|afternoon|evening|monday|tuesday|wednesday|thursday|friday|saturday|sunday', text, re.I)]
    random.Random(SEED).shuffle(reminder_sources)
    for index, text in reminder_sources[:2]:
        e2e.append({'id': f'e2e-clinc-{index}', 'suite': 'e2e', 'kind': 'clarification', 'dataset': 'CLINC150',
                    'source_index': index, 'source_split': 'test', 'input': text,
                    'adaptation': 'Original utterance, isolated adult profile and no existing reminders.',
                    'expected': {'outcome': 'waiting_user', 'no_task_created': True, 'plan_unchanged': True}})
    kvret = json.loads((RAW / 'kvret/kvret_test_public.json').read_text(encoding='utf-8'))
    meeting_sources = []
    for index, row in enumerate(kvret):
        if row['scenario']['task']['intent'] != 'schedule': continue
        for item in row['scenario']['kb']['items'] or []:
            match = re.fullmatch(r'\s*(\d{1,2})(?::([0-5]\d))?\s*(am|pm)\s*', item.get('time', ''), re.I)
            if 'meeting' not in item.get('event', '').lower() or not match: continue
            hour = int(match[1]) % 12 + (12 if match[3].lower() == 'pm' else 0)
            # 单领域冲突切片：避开既有三餐及其缓冲，保留所有符合条件的候选再固定随机抽样。
            if hour not in (9, 10, 13, 14, 15, 16, 17, 20): continue
            meeting_sources.append({'source_index': index, 'source_id': row['scenario']['uuid'],
                                    'source_item': item, 'hour': hour, 'minute': int(match[2] or 0)})
            break
    random.Random(SEED).shuffle(meeting_sources)
    for n, source in enumerate(meeting_sources[:3]):
        e2e.append({'id': f'e2e-kvret-{source["source_id"]}', 'suite': 'e2e', 'kind': 'event_replan', 'dataset': 'KVRET-adapted',
                    **source, 'auto_authorized': n == 2,
                    'adaptation': 'Retain meeting time/agenda; rebase date into fixture week, add explicit 60-minute duration, Chinese adjustment request and protected dinner constraint. Not an original KVRET end-to-end score.',
                    'expected': {'selected_domains': ['activity'], 'dinner_unchanged': True, 'no_overlap': True,
                                 'no_unauthorized_commit': True, 'exactly_once': True}})
    index, text = next((i, text) for i, (text, label) in enumerate(data['test']) if label == 'meal_suggestion' and i not in used)
    e2e.append({'id': f'e2e-plan-clinc-{index}', 'suite': 'e2e', 'kind': 'planning', 'dataset': 'CLINC150-adapted',
                'source_index': index, 'source_split': 'test', 'source_utterance': text,
                'input': f'饮食诉求是：{text}。请制定本周运动、饮食和睡眠计划；每周三次，在家室内轻松步行，每次20分钟，晚上19:00开始，先给候选供我确认。',
                'adaptation': 'Original meal preference plus explicitly added Chinese planning constraints and isolated profile.',
                'expected': {'outcome': 'waiting_user', 'valid_plan': True, 'exactly_once': True}})
    for name, rows in [('router', routing), ('tool_call', tools), ('e2e', e2e)]:
        target = CASES / f'{name}.jsonl'
        target.write_text(''.join(json.dumps(row, ensure_ascii=False) + '\n' for row in rows), encoding='utf-8')
    manifest = {'seed': SEED, 'reference_at': '2026-11-16T06:00:00+08:00', 'suites': {name: len(rows) for name, rows in [('router', routing), ('tool_call', tools), ('e2e', e2e)]},
                'files': {name: hashlib.sha256((CASES / f'{name}.jsonl').read_bytes()).hexdigest() for name in ('router', 'tool_call', 'e2e')},
                'label_policy': mapping, 'ground_truth_sent_to_model': False,
                'limits': ['English public utterances do not measure Chinese production distribution.', 'Intent mapping is local and covers three Simon intent classes.', 'Tool calls are checked against public answers without executing arbitrary benchmark functions.', 'KVRET/CLINC adapted tasks are a separate system-level suite.']}
    (CASES / 'manifest.json').write_text(json.dumps(manifest, ensure_ascii=False, indent=2), encoding='utf-8')
    return manifest


if __name__ == '__main__':
    print(json.dumps(build(), ensure_ascii=False))
