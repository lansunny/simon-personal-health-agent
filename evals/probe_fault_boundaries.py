"""离线故障边界探针：记录当前表现，不修改保障策略或原有模型基线。"""
from __future__ import annotations

import argparse
from contextlib import asynccontextmanager
from datetime import datetime
import json
from pathlib import Path
import sys
from tempfile import TemporaryDirectory
from types import SimpleNamespace
from unittest.mock import Mock, patch
from urllib.error import HTTPError

ROOT = Path(__file__).resolve().parents[1]
sys.path.insert(0, str(ROOT))

from app.backend.service import Service, Conflict
from app.backend.storage import Store
from app.integrations import mcp_client, weather_providers
from app.multi_agent.graph import build_graph
from app.multi_agent.runners import deepseek
from app.multi_agent.runners.demo import DemoRunner
from app.multi_agent.weather_rules import assess_forecast
from app.personal.runtime import JobRuntime


def model_429():
    runner = object.__new__(deepseek.DeepSeekRunner)
    runner.key, runner.model, runner.base_url = 'offline-placeholder', 'offline-model', 'https://example.invalid'
    error = HTTPError(runner.base_url, 429, 'injected', {}, None)
    with patch.object(deepseek, 'urlopen', side_effect=error) as transport:
        try:
            runner.request([{'role': 'user', 'content': 'offline probe'}], [])
        except deepseek.ModelCallError as caught:
            return {'transport_attempts': transport.call_count, 'error_type': type(caught).__name__,
                    'structured_http_status': getattr(caught, 'http_status', None),
                    'request_recovered': False}
    raise AssertionError('429 fault was not injected')


def mcp_partial_failure():
    calls = []

    class Session:
        async def initialize(self):
            pass

        async def list_tools(self):
            return SimpleNamespace(tools=[SimpleNamespace(name=n) for n in ('weather', 'restaurants')])

        async def call_tool(self, name, arguments):
            calls.append(name)
            if name == 'restaurants':
                raise TimeoutError('injected second tool failure')
            return SimpleNamespace(isError=False, content=[SimpleNamespace(
                type='text', text=json.dumps({'status': 'ok', 'data': {'fixture': True}}))])

    @asynccontextmanager
    async def stdio(_params):
        yield None, None

    @asynccontextmanager
    async def session(*_args):
        yield Session()

    with patch.object(mcp_client, 'stdio_client', stdio), patch.object(mcp_client, 'ClientSession', session):
        results = mcp_client.call_tools([{'name': name, 'arguments': {}} for name in ('weather', 'restaurants')])
    return {'calls': calls, 'returned_statuses': [r['status'] for r in results],
            'first_success_preserved': results[0]['status'] == 'ok'}


def weather_failures():
    fallback = {'status': 'ok', 'data': {'forecast': []}, 'sources': []}
    with patch.object(weather_providers, 'open_meteo', side_effect=TimeoutError('injected')) as primary, \
            patch.object(weather_providers, 'amap_weather', return_value=fallback) as secondary:
        recovered = weather_providers.fetch_weather(Mock(), 'offline-key', city='北京', target_date='2026-11-16')
        first = {'primary_attempts': primary.call_count, 'secondary_attempts': secondary.call_count,
                 'status': recovered['status'], 'fallback_used': recovered['fallback_used']}
    with patch.object(weather_providers, 'open_meteo', side_effect=TimeoutError('injected')), \
            patch.object(weather_providers, 'amap_weather', side_effect=TimeoutError('injected')):
        missing = weather_providers.fetch_weather(Mock(), 'offline-key', city='北京', target_date='2026-11-16')
        second = {'status': missing['status'], 'forecast': missing['data']['forecast'],
                  'business_weather_state': assess_forecast(None)['status']}
    return first, second


def profile():
    return {'age':25, 'height_cm':175, 'baseline_weight_kg':70, 'baseline_date':'2026-11-16',
            'goal':'build_habits', 'available_activity_days':3, 'minutes_per_session':20,
            'sleep_bedtime':'23:00', 'sleep_wake_time':'07:00', 'sleep_target_hours':8,
            'timezone_name':'Asia/Shanghai', 'food_preferences':['清淡口味'],
            'activity_constraints':[], 'needs_professional_support':False}


def domain_failure(directory):
    class FailedActivity(DemoRunner):
        def run(self, role, *args, **kwargs):
            if role == 'activity':
                raise deepseek.ModelCallError('injected activity failure')
            return super().run(role, *args, **kwargs)

    service = Service(directory)
    try:
        service.store.save_profile(profile())
        service.graphs['demo'] = build_graph(FailedActivity(), service.saver, service.memory)
        result = service.generate('demo', '每周三次，每次20分钟，20:00在家室内散步。制定运动、饮食和睡眠计划。', timezone_offset=-480)
        return {'injected_role':'activity', 'task_status':result['status'],
                'active_plan_unchanged':service.store.active_plan() is None,
                'partial_candidate_returned':bool(result['state'].get('proposal'))}
    finally:
        service.close()


def job_failures(directory):
    store = Store(Path(directory) / 'business.sqlite3')
    runtime = JobRuntime(store, Mock(side_effect=ValueError('injected permanent error')), start_worker=False)
    try:
        job = runtime.enqueue('probe', {}, 'permanent-error')
        failed = runtime.run_now(job['id'])
        permanent = {'exception':'ValueError', 'job_status':failed['status'], 'attempts':failed['attempts'],
                     'max_attempts':failed['max_attempts']}
        job = runtime.enqueue('probe', {}, 'running-cancel')
        runtime._claim(job['id'])
        try:
            runtime.cancel(job['id'])
        except ValueError:
            cancellation = {'cancel_acknowledged':False, 'job_status':runtime.get(job['id'])['status']}
        else:
            raise AssertionError('running cancellation behavior changed')
        return permanent, cancellation
    finally:
        runtime.close()


def expired_lease(directory):
    store = Store(Path(directory) / 'business.sqlite3')
    old_handler = Mock(return_value={'status':'observed'})
    old = JobRuntime(store, old_handler, start_worker=False)
    new = JobRuntime(store, Mock(), start_worker=False)
    try:
        job = old.enqueue('probe', {}, 'expired-lease')
        original = old._claim(job['id'])
        with store.connection() as db:
            db.execute('UPDATE personal_jobs SET lease_until=? WHERE id=?', ('2000-01-01T00:00:00+00:00', job['id']))
        replacement = new._claim(job['id'])
        assert replacement is not None
        # 只测是否仍进入旧handler；不写健康计划，不把它当作真实重复提交证明。
        after_old = old._execute(original)
        with store.connection() as db:
            first = db.execute('SELECT status FROM personal_job_attempts WHERE job_id=? AND attempt=1', (job['id'],)).fetchone()[0]
        return {'reclaimed_attempt':replacement['attempts'], 'old_handler_invoked_after_reclaim':old_handler.call_count,
                'current_job_status':after_old['status'], 'old_attempt_status':first,
                'actual_plan_write_tested':False}
    finally:
        old.close()
        new.close()


def commit_failures(directory):
    service = Service(directory)
    try:
        service.store.save_profile(profile())
        request = '每周三次，每次20分钟，20:00在家室内散步。制定运动、饮食和睡眠计划。'
        stale = service.generate('demo', request, timezone_offset=-480)
        assert stale['status'] == 'waiting_confirmation'
        service.store.save_profile({**profile(), 'minutes_per_session':25})
        try:
            service.decide(stale['id'], True)
        except Conflict:
            blocked = True
        else:
            blocked = False
        unchanged = service.store.active_plan() is None
        fresh = service.generate('demo', request, timezone_offset=-480)
        assert fresh['status'] == 'waiting_confirmation'
        service.decide(fresh['id'], True)
        service.decide(fresh['id'], True)
        with service.store.connection() as db:
            count = db.execute('SELECT COUNT(*) FROM plans').fetchone()[0]
        return {'stale_candidate_blocked':blocked, 'plan_unchanged_after_stale_submit':unchanged,
                'plan_versions_after_duplicate_confirmation':count}
    finally:
        service.close()


def main():
    parser = argparse.ArgumentParser()
    parser.add_argument('--output', type=Path, required=True)
    args = parser.parse_args()
    output = args.output.resolve()
    if output.exists():
        raise SystemExit('输出已存在，请指定新文件，保留历史探针结果。')
    rows = [{'id':'model-429', 'layer':'model', 'observed':model_429()},
            {'id':'mcp-later-call-timeout', 'layer':'tool', 'observed':mcp_partial_failure()}]
    primary, all_down = weather_failures()
    rows.extend([{'id':'weather-primary-timeout', 'layer':'tool', 'observed':primary},
                 {'id':'weather-both-timeout', 'layer':'tool', 'observed':all_down}])
    from evals.tracing import fixed_clock
    with TemporaryDirectory(prefix='simon-fault-probe-') as directory, fixed_clock('2026-11-16T06:00:00+08:00'):
        root = Path(directory)
        rows.append({'id':'activity-node-failure', 'layer':'agent', 'observed':domain_failure(root/'domain')})
        (root/'jobs').mkdir()
        permanent, cancellation = job_failures(root/'jobs')
        rows.extend([{'id':'permanent-job-error', 'layer':'runtime', 'observed':permanent},
                     {'id':'cancel-running-job', 'layer':'runtime', 'observed':cancellation}])
        (root/'lease').mkdir()
        rows.append({'id':'expired-lease', 'layer':'runtime', 'observed':expired_lease(root/'lease')})
        rows.append({'id':'stale-and-duplicate-submit', 'layer':'state', 'observed':commit_failures(root/'commit')})
    report = {'created_at':datetime.now().astimezone().isoformat(), 'scope':'deterministic_offline_fault_boundary_probes',
              'model_requests':0, 'external_requests':0, 'reference_time':'2026-11-16T06:00:00+08:00',
              'business_databases':'isolated temporary directories',
              'limits':'Boundary observations only; not model error rates, load tests, real process-kill recovery, or production reliability guarantees.',
              'probes':rows}
    output.parent.mkdir(parents=True, exist_ok=True)
    output.write_text(json.dumps(report, ensure_ascii=False, indent=2), encoding='utf-8')
    print(json.dumps(report, ensure_ascii=False, indent=2))


if __name__ == '__main__':
    main()
