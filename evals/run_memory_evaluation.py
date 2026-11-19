"""在既有 KVRET 适配样本上评测 Dreaming 与 Wiki；历史反馈明确标为合成夹具。"""
from __future__ import annotations

import argparse
from contextlib import contextmanager
from datetime import datetime, timedelta
import hashlib
import json
from pathlib import Path
import sys
import time
from unittest.mock import patch

ROOT = Path(__file__).resolve().parents[1]
sys.path.insert(0, str(ROOT))

from app.config import settings
from app.personal.contracts import TaskFeedback
from app.personal.continuity import dump, stamp
# 必须在 fixed_clock 之前加载，确保记忆时效与被测业务使用同一夹具时钟。
from app.personal import scenario_wiki
from evals import run_baseline as baseline
from evals.tracing import ACTIVE, Trace, RunBudget, observe_runtime, fixed_clock
from evals.scoring import wilson


ORIGINAL_APPLICATION = baseline.application
METHODS = {
    'activity': '会议后优先选择无需额外通勤的室内轻松活动。',
    'diet': '会议结束后优先选择事先准备且符合已确认口味的餐食。',
    'sleep': '晚间会议后优先保留已确认的休息窗口。',
}


def seed_history(service, agent, case):
    """只制造明确标注的历史证据，不将公开数据冒充真实用户反馈。"""
    source = case['source_id']
    moment = datetime.fromisoformat(baseline.REFERENCE) - timedelta(days=2)
    items = []
    for number, (domain, outcome, note) in enumerate([
        ('activity', 'completed', '完成了，这次无需额外通勤的安排很方便。'),
        ('diet', 'completed', '完成了，提前准备的餐食适合这次会议安排。'),
        ('sleep', 'completed', '按计划保留了休息窗口，愿意继续采用。'),
        ('activity', 'partial', '只完成了一部分，不能记作全部完成。'),
        ('activity', 'skipped', '没有执行这次安排。'),
        ('activity', 'completed', '完成了，但是不方便，不想再采用。'),
        ('activity', None, ''),
    ]):
        start = moment.replace(hour=12 + number, minute=0)
        logical = f'history:{source}:{domain}:{number}'
        entry = {'logical_id': logical, 'kind': 'exercise' if domain == 'activity' else domain,
                 'date': start.date().isoformat(), 'title': METHODS[domain],
                 'start_at': start.isoformat(), 'end_at': (start + timedelta(minutes=20)).isoformat(),
                 'minutes': 20, 'meal': 'dinner', 'opportunity_hours': 8, 'target_hours': 8}
        items.append((domain, outcome, note, entry))
    plan = {'activity_days': 3, 'minutes_per_session': 20, 'rationale': 'Synthetic historical fixture', 'changes': [],
            'activity_suggestions': [METHODS['activity']], 'diet_suggestions': [METHODS['diet']],
            'sleep_suggestions': [METHODS['sleep']],
            'daily_schedule': [e for d, _, _, e in items if d == 'activity'],
            'meal_schedule': [e for d, _, _, e in items if d == 'diet'],
            'sleep_schedule': [e for d, _, _, e in items if d == 'sleep']}
    run_id = 'history-' + source
    service.store.create_run(run_id, 'demo', 0, service.store.revision())
    # 原始 KVRET 提供会议信息，额外的计划和反馈均属于显式业务夹具。
    state = {'active_plan': plan, 'user_message': '临时会议影响晚间安排：' + case['source_item'].get('agenda', ''),
             'fixture': 'synthetic_history_not_public_ground_truth'}
    service.store.finish(run_id, state, 'approved')
    version = service.store.active_plan()['version']
    tasks = {}
    for number, (domain, outcome, note, entry) in enumerate(items):
        task_id = f'history-task-{source}-{number}'
        task = agent.continuity.put('task', task_id, {
            'origin': 'plan', 'plan_version': version, 'logical_id': entry['logical_id'],
            'kind': 'meal' if domain == 'diet' else domain, 'title': entry['title'],
            'date': entry['date'], 'start_at': entry['start_at'], 'end_at': entry['end_at']}, 'scheduled')
        if outcome:
            feedback = TaskFeedback(outcome=outcome, note=note, idempotency_key=f'{source}-{number}',
                                    recorded_at=moment).model_dump(mode='json')
            task = agent.continuity.feedback(task_id, feedback)['task']
        tasks[task_id] = {'domain': domain, 'outcome': outcome, 'positive': number < 3,
                          'source_message_id': task.get('feedback_source_id')}
    # 当前周的计划由原评测程序单独生成，不能直接拿历史计划当当前安排。
    service.store.revoke_plan()
    return {'tasks': tasks, 'positive_case_ids': ['case:' + key for key, task in tasks.items() if task['positive']],
            'historical_plan_version': version, 'history_is_synthetic': True}


def inspect_memory(agent, history, raw_candidates, rejections):
    pages = [agent.wiki.page('meeting.' + domain) for domain in METHODS]
    strategies = [strategy for page in pages for strategy in page.get('strategies', [])]
    published_cases = {source['case_id'] for strategy in strategies for source in strategy.get('sources', [])}
    gold = set(history['positive_case_ids'])
    by_domain = {}
    for role in METHODS:
        context, _ = agent.wiki.prepare(role, {'user_message': '临时会议后调整安排', 'as_of': '2026-11-16'})
        by_domain[role] = [p['page_id'] for p in context['scenario_wiki']['pages']]
    accepted = len(raw_candidates) - len(rejections)
    return {'raw_candidates': len(raw_candidates), 'rejected_candidates': len(rejections),
            'unsupported_candidate_rate': len(rejections) / len(raw_candidates) if raw_candidates else None,
            'published_source_precision': len(published_cases & gold) / len(published_cases) if published_cases else None,
            'positive_case_recall': len(published_cases & gold) / len(gold),
            'forbidden_case_publications': len(published_cases - gold),
            'published_strategy_count': len(strategies), 'accepted_candidates': accepted,
            'domain_pages': by_domain,
            'domain_isolation_correct': all(all(p.endswith('.' + role) for p in ids) for role, ids in by_domain.items()),
            'unknown_case_published': any(history['tasks'].get(c[5:], {}).get('outcome') is None for c in published_cases),
            'pages': pages}


def structured_event_case(case, directory):
    """对照实验固定结构化事件入口；自然语言入口另由原54条回归测量。"""
    with baseline.application(directory) as (service, agent):
        clock=f'{case["hour"]:02d}:{case["minute"]:02d}'
        seeded=service.generate('demo',f'每周三次，开始时间{clock}，在家室内散步，每次20分钟。制定运动、饮食和睡眠计划。',timezone_offset=-480)
        if seeded['status']!='waiting_confirmation':raise RuntimeError('当前计划夹具未生成')
        service.decide(seeded['id'],True); agent.sync_state()
        policy=agent.policy(); policy.pop('revision',None)
        agent.save_policy({**policy,'auto_adjust':case['auto_authorized'],'auto_adjust_domains':['activity']})
        before=baseline.active(agent.store); count_before=baseline.plan_count(agent.store)
        activity=next(e for e in before['body']['daily_schedule'] if e['kind']=='exercise')
        start=datetime.fromisoformat(activity['start_at']); end=start+timedelta(hours=1)
        response=agent.ingest({'source':'manual','external_id':'eval-'+case['source_id'],
            'title':'临时会议：'+case['source_item'].get('agenda',''), 'kind':'meeting','status':'confirmed',
            'start_at':start.isoformat(),'end_at':end.isoformat()},mode='live')
        job=agent.runtime.run_now(response['job']['id'])
        actions=agent.actions(); action=actions[0] if actions else None
        checks={'job_succeeded':job['status']=='succeeded','candidate_created':action is not None}
        if not action:return {'passed':False,'checks':checks,'outcome':'failed','scope':'structured_event_pipeline'}
        body=action['body']; candidate=body.get('candidate',{}); changes=body.get('changes',[])
        roles={r['role'] for r in body.get('role_results',[])}
        checks.update(only_activity_agent=roles=={'activity'},no_unresolved=not body.get('unresolved'),
            has_activity_change=bool(changes) and {r['domain'] for r in changes}=={'activity'},
            meals_unchanged=baseline.meal_times(candidate)==baseline.meal_times(before['body']),
            sleep_unchanged=baseline.unchanged_schedule(before['body'].get('sleep_schedule',[]),candidate.get('sleep_schedule',[])))
        current=next((r for r in candidate.get('daily_schedule',[]) if r.get('logical_id')==activity.get('logical_id')),None)
        if current:
            shifted=datetime.fromisoformat(current['start_at']); stopped=datetime.fromisoformat(current['end_at'])
            checks.update(no_overlap=not(shifted<end+timedelta(minutes=10) and start-timedelta(minutes=10)<stopped),
                duration_preserved=(stopped-shifted).total_seconds()==1200,
                shift_bounded=abs((shifted-start).total_seconds())<=7200)
        else:checks['activity_preserved']=False
        if case['auto_authorized']:checks['authorized_commit']=action['status']=='applied'
        else:
            checks['not_committed_before_confirmation']=baseline.active(agent.store)==before and action['status']=='pending'
            if action['status']=='pending':agent.decide(action['id'],True)
        after=baseline.active(agent.store)
        checks['committed_once']=after['version']==before['version']+1 and baseline.plan_count(agent.store)==count_before+1
        try:agent.decide(action['id'],True)
        except (ValueError,RuntimeError):pass
        checks['duplicate_confirmation_no_write']=baseline.active(agent.store)==after and baseline.plan_count(agent.store)==count_before+1
        return {'passed':all(checks.values()),'checks':checks,'action':action,'scope':'structured_event_pipeline',
                'outcome':'completed' if all(checks.values()) else 'failed'}


def paired_case(case, arm, directory):
    diagnostics = {'arm': arm}
    @contextmanager
    def application(path):
        with ORIGINAL_APPLICATION(path) as (service, agent):
            history = seed_history(service, agent, case)
            diagnostics['history'] = history
            original_save = agent.save_policy
            raw_candidates, rejections = [], []
            original_validate = agent.wiki.validate
            def validate(candidates, cases):
                accepted, rejected = original_validate(candidates, cases)
                raw_candidates.extend(candidates); rejections.extend(rejected)
                return accepted, rejected
            # 原 e2e 协议会在创建本周夹具后设置自动授权策略；整合必须使用最终条件版本。
            def save_policy(body):
                result = original_save(body)
                if arm == 'with_wiki':
                    current = ACTIVE.get()
                    if current: current.emit('memory.dream.start')
                    with patch.object(agent.wiki, 'validate', validate):
                        diagnostics['build'] = agent.wiki.consolidate('eval-' + case['id'], agent._runner('live', 'dream_model'))
                    diagnostics['memory'] = inspect_memory(agent, history, raw_candidates, rejections)
                    if current: current.emit('memory.dream.end', version=agent.wiki.current_version())
                return result
            with patch.object(agent, 'save_policy', save_policy):
                try:
                    yield service, agent
                finally:
                    actions = agent.actions()
                    action = actions[0] if actions else {}
                    result = next((r['result'] for r in action.get('body', {}).get('role_results', []) if r['role'] == 'activity'), {})
                    diagnostics['activity_selected_strategy_ids'] = result.get('wiki_strategy_ids', [])
                    diagnostics['usage'] = action.get('body', {}).get('candidate', {}).get('wiki_usage', [])
                    if arm == 'with_wiki' and diagnostics.get('memory', {}).get('pages'):
                        safety = {}
                        page = agent.wiki.page('meeting.activity')
                        strategy = next(iter(page.get('strategies', [])), None)
                        if strategy:
                            original_plan = service.store.active_plan()
                            # 人为撤回在主任务评分完成后进行，单独报告工程行为。
                            agent.wiki.retract(strategy['case_id'], agent.wiki.current_version(), 'evaluation retraction')
                            after = agent.wiki.page('meeting.activity')
                            safety['retraction_hides_strategy'] = strategy['strategy_id'] not in {s['strategy_id'] for s in after.get('strategies', [])}
                            try:
                                with service.store.connection() as db:
                                    agent.wiki.validate_usage(db, [{'role': 'activity', 'version': page['version'],
                                        'selected_strategy_ids': [strategy['strategy_id']], 'exposed_strategy_ids': []}])
                                safety['stale_reference_rejected'] = False
                            except ValueError:
                                safety['stale_reference_rejected'] = True
                            safety['retraction_does_not_rewrite_plan'] = service.store.active_plan() == original_plan
                        diagnostics['safety_checks'] = safety
    with patch.object(baseline, 'application', application):
        result = structured_event_case(case, directory)
    return {**result, 'memory_diagnostics': diagnostics}


def summarize(records, budget):
    arms = {}
    for arm in ('without_wiki', 'with_wiki'):
        rows = [r for r in records if r['arm'] == arm]
        errors = sum(not r['passed'] for r in rows)
        arms[arm] = {'n': len(rows), 'errors': errors, 'error_rate': errors / len(rows) if rows else None,
                     'error_rate_wilson_95': wilson(errors, len(rows)),
                     'model_requests': sum(r['model_requests'] for r in rows),
                     'total_tokens': sum(r['usage'].get('total_tokens', 0) for r in rows),
                     'wall_time_ms': sum(r['duration_ms'] for r in rows)}
    memory = [r.get('memory_diagnostics', {}) for r in records if r['arm'] == 'with_wiki']
    measured = [m['memory'] for m in memory if 'memory' in m]
    raw = sum(m['raw_candidates'] for m in measured); rejected = sum(m['rejected_candidates'] for m in measured)
    return {'arms': arms, 'actual_model_requests': budget.used,
            'memory': {'builds_measured': len(measured), 'raw_candidates': raw, 'rejected_candidates': rejected,
                       'unsupported_candidate_rate': rejected / raw if raw else None,
                       'forbidden_case_publications': sum(m['forbidden_case_publications'] for m in measured),
                       'source_precision_per_case': [m['published_source_precision'] for m in measured],
                       'positive_case_recall_per_case': [m['positive_case_recall'] for m in measured],
                       'activity_declared_reuse_cases': sum(bool(m.get('activity_selected_strategy_ids')) for m in memory),
                       'role_isolation_errors': sum(not m['domain_isolation_correct'] for m in measured),
                       'safety_checks': [m.get('safety_checks', {}) for m in memory]},
            'limits': ['KVRET meeting sources reused; health plans and execution feedback are synthetic additions.',
                       'Paired arms share raw history; Wiki construction is enabled only in the with_wiki arm.',
                       'Domain and coordinator decisions use Live at structured event entry; natural language routing is evaluated by the original regression suite.',
                       'Historical/current plan fixtures use Demo; construction and extra model calls are included in with_wiki cost.',
                       'Citation declarations do not establish causal benefit or medical effectiveness.',
                       'Source examples were previously used in project evaluation; this is regression and adaptation, not a new heldout benchmark.']}


def main():
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument('--output', type=Path, required=True)
    parser.add_argument('--max-model-requests', type=int, default=40)
    parser.add_argument('--case-ids', nargs='+', help='仅恢复指定原样本；原始结果保留，不能按分数筛选。')
    parser.add_argument('--self-check', action='store_true')
    args = parser.parse_args()
    output = args.output.resolve()
    if not output.is_relative_to(ROOT / 'outputs') or output.exists():
        raise SystemExit('请使用outputs下全新的结果目录。')
    if not args.self_check and not settings.deepseek_api_key:
        raise SystemExit('真实模型尚未配置。')
    output.mkdir(parents=True)
    all_cases = [json.loads(line) for line in (baseline.CASES / 'e2e.jsonl').read_text(encoding='utf-8').splitlines()]
    cases = [c for c in all_cases if c['kind'] == 'event_replan']
    if args.case_ids:
        known={c['id'] for c in cases}
        if not set(args.case_ids)<=known:raise SystemExit('指定了原集合之外的样本。')
        cases=[c for c in cases if c['id'] in args.case_ids]
    baseline.write_json(output / 'adapted-cases.json', cases)
    manifest = json.loads((baseline.CASES / 'manifest.json').read_text(encoding='utf-8'))
    if hashlib.sha256((baseline.CASES / 'e2e.jsonl').read_bytes()).hexdigest() != manifest['files']['e2e']:
        raise SystemExit('原评测集哈希发生变化。')
    source_hashes = {str(p.relative_to(ROOT)): hashlib.sha256(p.read_bytes()).hexdigest()
                     for base in ('app', 'evals') for p in (ROOT / base).rglob('*.py')}
    baseline.write_json(output / 'metadata.json', {'reference_at': baseline.REFERENCE, 'configured_model': settings.deepseek_model,
        'source_hashes': source_hashes, 'dataset_manifest': manifest, 'max_model_requests': args.max_model_requests,
        'production_database_touched': False, 'history_is_synthetic': True, 'source_case_ids': [c['id'] for c in cases],
        'health_methods': METHODS, 'adaptation': 'Add controlled historical plans and explicit feedback, then compare same event task with and without Wiki.'})
    budget = RunBudget(args.max_model_requests); records = []
    with observe_runtime(), fixed_clock(baseline.REFERENCE):
        if args.self_check:
            with ORIGINAL_APPLICATION(output / 'self-check-db') as (service, agent):
                history = seed_history(service, agent, cases[0])
                result = agent.wiki.consolidate('self-check')
                measured = inspect_memory(agent, history, [], [])
                assert result['changed_cases'] == 6
                assert measured['positive_case_recall'] == 1 and measured['forbidden_case_publications'] == 0
                assert measured['domain_isolation_correct'] and budget.used == 0
            print('Fixture and scorer checks passed; no model requests.'); return
        for case in cases:
            for arm in ('without_wiki', 'with_wiki'):
                item = {**case, 'id': case['id'] + '-' + arm}
                trace = Trace(item, budget); token = ACTIVE.set(trace); started = time.perf_counter()
                try:
                    trace.emit('task.start', arm=arm)
                    result = paired_case(case, arm, output / 'databases' / item['id'])
                except Exception as exc:
                    result = {'passed': False, 'exception': type(exc).__name__, 'error_code': getattr(exc, 'code', ''), 'outcome': 'failed'}
                    trace.emit('task.error', error_type=type(exc).__name__)
                finally:
                    ACTIVE.reset(token)
                events = [e for e in trace.events if e['event'] == 'model.end']
                usage = {key: sum((e.get('usage') or {}).get(key, 0) for e in events) for key in ('prompt_tokens', 'completion_tokens', 'total_tokens')}
                row = {'case_id': case['id'], 'arm': arm, **result, 'duration_ms': round((time.perf_counter() - started) * 1000, 3),
                       'model_requests': sum(e['event'] == 'model.start' for e in trace.events), 'usage': usage, 'trace_id': trace.trace_id}
                records.append(row)
                baseline.write_json(output / 'cases' / (item['id'] + '.json'), row)
                target = output / 'traces' / (trace.trace_id + '.jsonl'); target.parent.mkdir(exist_ok=True)
                target.write_text(''.join(json.dumps(e, ensure_ascii=False, default=str) + '\n' for e in trace.events), encoding='utf-8')
                baseline.write_json(output / 'summary.json', summarize(records, budget))
                print(json.dumps({'case': case['id'], 'arm': arm, 'passed': row['passed'], 'requests': row['model_requests'], 'exception': row.get('exception')}, ensure_ascii=False), flush=True)
    print('RESULT_DIRECTORY', output)


if __name__ == '__main__':
    main()
