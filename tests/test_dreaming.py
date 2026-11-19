"""隔离临时库的记忆闭环与故障注入；全部为合成案例，不使用真实个人记录或付费模型。"""
import copy
import json
import unittest
from datetime import datetime, timedelta, timezone
from pathlib import Path
from tempfile import TemporaryDirectory
from unittest.mock import patch

from app.backend.service import Service
from app.execution import ExecutionStopped, scope
from app.personal.agent import HealthPersonalAgent
from app.personal.continuity import dump, stamp
from app.personal.contracts import TaskFeedback
from app.personal.scenario_wiki import usage
from app.personal.wiki_contracts import DreamResult
from app.multi_agent.context_builder import ContextBuilder
from app.multi_agent.runners.deepseek import DeepSeekRunner
from app.multi_agent.runners.demo import DemoRunner
from app.multi_agent.state import ActivityAdvice
from app.multi_agent.tools import assemble_role_tools
from app.multi_agent.graph import build_graph
from app.personal.planning import build_event_graph
from app.personal.contracts import AutomationPolicy


def call(name, args, number):
    return {'id': str(number), 'type': 'function', 'function': {'name': name, 'arguments': json.dumps(args)}}


class ScriptedRunner(DeepSeekRunner):
    def __init__(self, responses):
        self.responses = iter(responses)
        self.requests = []

    def request(self, messages, tools):
        self.requests.append(copy.deepcopy({'messages': messages, 'tools': tools}))
        return {'content': None, 'tool_calls': next(self.responses)}


class CaptureDemo(DemoRunner):
    """只验证输入、引用和提交链路，不代表真实模型决策质量。"""
    def __init__(self): self.seen = {}

    def run(self, role, context, output_type, **kwargs):
        self.seen[role] = copy.deepcopy(context)
        result = super().run(role, context, output_type, **kwargs)
        if 'wiki_strategy_ids' in output_type.model_fields:
            result['wiki_strategy_ids'] = context.get('wiki_allowed_strategy_ids', [])[:1]
        return result


class DreamingTests(unittest.TestCase):
    def setUp(self):
        self.temp = TemporaryDirectory(prefix='simon-wiki-test-')
        self.service = Service(Path(self.temp.name))
        self.agent = HealthPersonalAgent(self.service, start_worker=False)
        self.service.personal = self.agent
        self.wiki = self.agent.wiki
        self.n = 0
        self.profile = {'age': 25, 'height_cm': 175, 'baseline_weight_kg': 70,
            'baseline_date': datetime.now().date().isoformat(), 'goal': 'build_habits',
            'available_activity_days': 3, 'minutes_per_session': 20,
            'sleep_bedtime': '23:00', 'sleep_wake_time': '07:00', 'sleep_target_hours': 8,
            'timezone_name': 'Asia/Shanghai', 'food_preferences': ['清淡口味'],
            'activity_constraints': [], 'needs_professional_support': False}
        self.service.store.save_profile(self.profile)

    def tearDown(self):
        self.agent.close()
        self.service.close()
        self.temp.cleanup()

    def case(self, outcome='completed', domain='activity', note='完成了，安排方便', feedback=True):
        self.n += 1
        n = self.n
        kind = 'meal' if domain == 'diet' else domain
        start = (datetime.now(timezone.utc) - timedelta(days=n)).replace(hour=10, minute=0, second=0, microsecond=0)
        logical = f'{domain}:synthetic:{n}'
        item = {'logical_id': logical, 'date': start.date().isoformat(), 'kind': 'exercise',
                'title': '附近散步', 'start_at': start.isoformat(), 'end_at': (start + timedelta(minutes=20)).isoformat(),
                'minutes': 20, 'meal': 'dinner'}
        plan = {'daily_schedule': [item] if domain == 'activity' else [],
                'meal_schedule': [item] if domain == 'diet' else [], 'sleep_schedule': [],
                'activity_days': 3, 'minutes_per_session': 20,
                'activity_suggestions': ['优先选择减少额外通勤的活动'],
                'diet_suggestions': ['按已确认的口味选择餐食'], 'sleep_suggestions': [],
                'rationale': '合成测试计划', 'changes': []}
        with self.service.store.connection() as db:
            db.execute('UPDATE plans SET active=0')
            db.execute('INSERT INTO plans VALUES (?,?,?,?,?)', (n, f'seed-{n}', dump(plan), 1, stamp()))
            db.execute('INSERT INTO runs VALUES (?,?,?,?,?,?,?,?)',
                       (f'seed-{n}', 'demo', 'approved', n-1, self.service.store.revision(), stamp(),
                        dump({'user_message': '临时加班影响了晚间安排'}), None))
        task = self.agent.continuity.put('task', f'test-task-{n}', {'origin': 'plan', 'plan_version': n,
            'logical_id': logical, 'kind': kind, 'title': item['title'], 'start_at': item['start_at'],
            'end_at': item['end_at'], 'date': item['date']}, 'scheduled')
        if feedback:
            body = TaskFeedback(outcome=outcome, note=note, idempotency_key=f'test-feedback-{n}').model_dump(mode='json')
            result = self.agent.continuity.feedback(task['id'], body)
            return result['task']
        return task

    def build(self, key='test-build'):
        return self.wiki.consolidate(key)

    def test_full_experience_loop_and_role_isolation(self):
        task = self.case()
        result = self.build()
        self.assertEqual(result['accepted'], 1)
        page = self.wiki.page('meeting.activity')
        self.assertEqual(page['counts']['completed'], 1)
        self.assertEqual(page['strategies'][0]['source_message_id'], task['feedback_source_id'])
        context, bindings = self.wiki.prepare('activity', {'user_message': '今晚又加班了'})
        self.assertTrue(context['scenario_wiki']['pages'])
        self.assertIn('read_scenario_wiki', assemble_role_tools('activity', context, extra_bindings=bindings))
        from app.errors import ToolArgumentError
        with self.assertRaises(ToolArgumentError):bindings['read_scenario_wiki'].call({'page_id': 'meeting.diet'})
        diet, _ = self.wiki.prepare('diet', {'user_message': '今晚加班'})
        self.assertEqual(diet['scenario_wiki']['pages'], [])

    def test_unknown_feedback_is_not_success_and_counterexamples_retained(self):
        self.case(feedback=False); self.case('partial'); self.case('skipped'); self.case()
        self.build()
        page = self.wiki.page('meeting.activity')
        self.assertEqual(page['counts'], {'completed': 1, 'partial': 1, 'skipped': 1})
        self.assertEqual(len(page['counterexamples']), 2)
        self.assertEqual(len(page['strategies']), 1)

    def test_completed_but_negative_feedback_is_not_reusable_success(self):
        self.case(note='完成了，但是不方便，不想再采用')
        result=self.build()
        self.assertEqual(result['accepted'],0)
        context,_=self.wiki.prepare('activity',{'user_message':'临时加班'})
        page=context['scenario_wiki']['pages'][0]
        self.assertEqual(page['strategies'],[])
        self.assertTrue(page['counterexamples'])

    def test_hallucinated_case_scene_quote_and_interpretation(self):
        self.case()
        snapshot = self.wiki.collect('forged')
        case = snapshot['cases'][0]
        valid = {'case_id': case['case_id'], 'scene': 'meeting', 'method_quote': case['method_options'][0],
                 'interpretation': '保证每周减重十公斤'}
        candidates = [valid, {**valid, 'case_id': 'fake'}, {**valid, 'scene': 'trip'},
                      {**valid, 'method_quote': '随意编造的处理方法'}]
        accepted, rejected = self.wiki.validate(candidates, snapshot['cases'])
        self.assertEqual(len(accepted), 1)
        self.assertEqual({r['code'] for r in rejected}, {'UNKNOWN_CASE', 'UNSUPPORTED_SCENE', 'UNSUPPORTED_QUOTE'})
        self.wiki.publish({'snapshot': snapshot, 'accepted': accepted, 'rejected': rejected, 'trace': ['scripted']})
        self.assertNotIn('减重', dump(self.wiki.page('meeting.activity')))

    def test_real_runner_contract_and_no_write_tools(self):
        self.case(); case = self.wiki.collect('live-test')['cases'][0]
        runner = ScriptedRunner([[call('read_memory_cases', {}, 1)],
            [call('submit_result', {'lessons': [{'case_id': case['case_id'], 'scene': 'meeting',
                                              'method_quote': case['method_options'][0]}]}, 2)]])
        result = self.wiki.consolidate('scripted-model', runner)
        self.assertEqual(result['accepted'], 1)
        names = {s['function']['name'] for s in runner.requests[0]['tools']}
        self.assertEqual(names, {'read_memory_cases', 'submit_result'})

    def test_atomic_publish_rejects_concurrent_change(self):
        task = self.case(); self.build('old'); version = self.wiki.current_version()
        snapshot = self.wiki.collect('racing')
        self.agent.continuity.feedback(task['id'], TaskFeedback(outcome='skipped', note='更正为未执行', idempotency_key='correction').model_dump(mode='json'))
        with self.assertRaises(ValueError):
            self.wiki.publish({'snapshot': snapshot, 'accepted': [], 'rejected': [], 'trace': ['scripted']})
        self.assertEqual(self.wiki.current_version(), version)
        self.assertNotEqual(self.wiki.page('meeting.activity')['status'], 'ok')

    def test_retraction_invalidates_already_generated_candidate(self):
        task = self.case(); self.build()
        context, _ = self.wiki.prepare('activity', {'user_message': '临时加班'})
        use = usage('activity', context, {'wiki_strategy_ids': context['wiki_allowed_strategy_ids']})
        with self.service.store.connection() as db:
            self.wiki.validate_usage(db, [use])
        self.wiki.retract('case:'+task['id'], self.wiki.current_version(), '用户撤回该经验')
        with self.service.store.connection() as db:
            with self.assertRaises(ValueError): self.wiki.validate_usage(db, [use])
        self.build('after-retract')
        self.assertNotEqual(self.wiki.page('meeting.activity')['status'], 'ok')

    def test_idempotent_build_and_feedback(self):
        task = self.case(); first = self.build(); second = self.build()
        self.assertEqual(first['version'], second['version']); self.assertTrue(second['replayed'])
        duplicate = self.agent.continuity.feedback(task['id'], task['last_feedback'])
        self.assertTrue(duplicate['duplicate'])
        self.assertEqual(self.wiki.page('meeting.activity')['counts']['completed'], 1)

    def test_model_failure_keeps_published_version(self):
        self.case(); self.build('before-failure'); previous = self.wiki.current_version(); self.case()
        class Broken:
            def run(self, *args, **kwargs): raise TimeoutError('sensitive external response')
        with self.assertRaises(TimeoutError): self.wiki.consolidate('broken', Broken())
        self.assertEqual(previous, self.wiki.current_version())
        self.assertNotIn('sensitive external response', dump(self.wiki.builds()))
        self.assertEqual(self.wiki.builds()[0]['status'], 'failed')

    def test_cancelled_publication_does_not_commit(self):
        self.case(); self.build('previous'); previous = self.wiki.current_version()
        snapshot = self.wiki.collect('cancelled')
        with self.assertRaises(ExecutionStopped):
            with scope('task', 0):
                self.wiki.publish({'snapshot': snapshot, 'accepted': [], 'rejected': [], 'trace': ['scripted']})
        self.assertEqual(previous, self.wiki.current_version())

    def test_cancellation_after_partial_transaction_rolls_back(self):
        self.case(); self.build('before-cancel'); previous=self.wiki.current_version(); self.case()
        original=self.wiki._pages
        with self.assertRaises(ExecutionStopped):
            with scope('task',30) as execution:
                def cancel_after_build(db):
                    pages=original(db); execution.cancelled.set(); return pages
                with patch.object(self.wiki,'_pages',side_effect=cancel_after_build):
                    self.wiki.consolidate('mid-publication')
        self.assertEqual(self.wiki.current_version(),previous)
        with self.service.store.connection() as db:
            self.assertEqual(db.execute('SELECT COUNT(*) FROM wiki_cases').fetchone()[0],1)

    def test_expired_version_and_wiki_tool_quota(self):
        self.case(); self.build()
        _,bindings=self.wiki.prepare('activity',{'user_message':'临时加班'})
        for _ in range(3):self.assertEqual(bindings['read_scenario_wiki'].call({'page_id':'meeting.activity'})['status'],'ok')
        self.assertEqual(bindings['read_scenario_wiki'].call({'page_id':'meeting.activity'})['status'],'context_limit')
        with self.service.store.connection() as db:
            db.execute('UPDATE wiki_builds SET created_at=?',((datetime.now(timezone.utc)-timedelta(days=31)).isoformat(),))
        self.assertEqual(self.wiki.page('meeting.activity')['status'],'stale')

    def test_http_wiki_routes_with_isolated_empty_data(self):
        from fastapi.testclient import TestClient
        from app.backend.api import create_app
        app=create_app(Path(self.temp.name)/'http-only')
        with patch('app.backend.api.HealthPersonalAgent',side_effect=lambda s:HealthPersonalAgent(s,start_worker=False)):
            with TestClient(app) as client:
                queued=client.post('/api/personal/wiki/dream',json={'mode':'demo','idempotency_key':'http-build'})
                self.assertEqual(queued.status_code,200)
                run=client.post('/api/personal/jobs/'+queued.json()['id']+'/run')
                self.assertEqual(run.json()['status'],'succeeded')
                self.assertEqual(client.get('/api/personal/wiki/builds').status_code,200)
                self.assertEqual(client.get('/api/personal/wiki/pages/meeting.activity?markdown=true').status_code,200)
                self.assertEqual(client.get('/api/personal/wiki?scene=meeting&role=activity').status_code,200)

    def test_profile_changes_make_old_wiki_stale(self):
        self.case(); self.build(); self.service.store.save_profile({**self.profile, 'minutes_per_session': 10})
        self.assertEqual(self.wiki.page('meeting.activity')['status'], 'stale')
        self.build('recompile')
        self.assertEqual(self.wiki.page('meeting.activity')['status'], 'ok')

    def test_context_budget_drops_optional_wiki_before_constraints(self):
        self.case(); self.build(); context, _ = self.wiki.prepare('activity', {'user_message': '临时加班', 'hard_constraint': '晚餐不改'})
        small, _ = ContextBuilder(1000).build('activity', context)
        self.assertEqual(small['hard_constraint'], '晚餐不改')
        self.assertEqual(small['scenario_wiki']['pages'], [])

    def test_batch_catches_up_and_no_self_reinforcement(self):
        for _ in range(10): self.case()
        a = self.build('batch-a'); b = self.build('batch-b')
        self.assertTrue(a['more_pending'])
        self.assertEqual(a['changed_cases'] + b['changed_cases'], 10)
        self.build('no-new-feedback')
        self.assertEqual(self.wiki.page('meeting.activity')['counts']['completed'], 10)

    def test_future_evidence_not_exposed(self):
        task=self.case(note='明确完成。'+'补充说明。'*100); self.build()
        self.assertTrue(self.wiki.source('case:'+task['id'])['case']['feedback_truncated'])
        self.assertNotEqual(self.wiki.page('meeting.activity', as_of='2000-01-01')['status'], 'ok')

    def test_model_unknown_wiki_reference_requires_repair(self):
        self.case(); self.build()
        context, extras = self.wiki.prepare('activity', {'user_message': '临时加班', 'profile': self.profile})
        answer = {'days': 3, 'minutes': 20, 'suggestions': ['就近活动'], 'wiki_strategy_ids': ['invented']}
        runner = ScriptedRunner([[call('read_profile', {}, 1), call('read_external_evidence', {}, 2)],
                                 [call('submit_result', answer, 3)],
                                 [call('submit_result', {**answer, 'wiki_strategy_ids': context['wiki_allowed_strategy_ids']}, 4)]])
        result = runner.run('activity', context, ActivityAdvice, extra_bindings=extras)
        self.assertEqual(result['wiki_strategy_ids'], context['wiki_allowed_strategy_ids'])
        self.assertEqual(len(runner.requests), 3)

    def test_background_job_and_feedback_snapshot(self):
        task = self.case(feedback=False)
        feedback = self.agent.feedback(task['id'], TaskFeedback(outcome='completed', note='明确完成', idempotency_key='job-source').model_dump(mode='json'))
        job = self.agent.runtime.run_now(feedback['dream_job']['id'])
        self.assertEqual(job['status'], 'succeeded')
        self.assertEqual(job['result']['status'], 'published')
        source = self.wiki.source('case:'+task['id'])
        self.assertEqual(source['case']['snapshot_origin'], 'feedback_transaction')

    def prepare_diet_run(self):
        task = self.case(domain='diet'); self.build()
        runner = CaptureDemo()
        self.service.graphs['demo'] = build_graph(runner, self.service.saver, self.service.memory,
                                                capability_factory=self.agent.capability_bindings)
        run = self.service.generate('demo', '临时加班，调整饮食计划')
        self.assertEqual(run['status'], 'waiting_confirmation', run.get('error'))
        self.assertTrue(runner.seen['diet']['scenario_wiki']['pages'])
        uses = run['state']['proposal']['wiki_usage']
        self.assertTrue(any(u['role'] == 'diet' and u['selected_strategy_ids'] for u in uses))
        return task, run

    def test_weekly_graph_injects_wiki_and_persists_usage_on_confirmation(self):
        task, run = self.prepare_diet_run()
        old = self.service.store.active_plan()['version']
        self.service.decide(run['id'], True)
        active = self.service.store.active_plan()
        self.assertGreater(active['version'], old)
        self.assertTrue(active['body']['wiki_usage'])

    def test_retraction_blocks_formal_commit(self):
        task, run = self.prepare_diet_run()
        previous = self.service.store.active_plan()['version']
        self.wiki.retract('case:'+task['id'], self.wiki.current_version(), '不再使用')
        result = self.service.decide(run['id'], True)
        self.assertEqual(result['status'], 'stale')
        self.assertEqual(self.service.store.active_plan()['version'], previous)

    def test_event_graph_injects_same_snapshot_for_domains(self):
        self.case(); self.build()
        runner = CaptureDemo()
        base = self.service.store.active_plan()['body']
        now = datetime.now(timezone(timedelta(hours=8)))
        start = (now + timedelta(days=1)).replace(hour=18, minute=0, second=0, microsecond=0)
        item = base['daily_schedule'][0]
        item.update(logical_id='future-activity', date=start.date().isoformat(), start_at=start.isoformat(),
                    end_at=(start+timedelta(minutes=20)).isoformat(), origin_date=start.date().isoformat())
        event = {'id':'synthetic-event','revision':1,'kind':'meeting','title':'临时会议','status':'confirmed',
                 'start_at':start.isoformat(),'end_at':(start+timedelta(minutes=60)).isoformat(),
                 'occupies_time':True,'all_day':False,'location':'','location_confirmed':False,'trigger':''}
        result = build_event_graph(runner, self.service.memory).invoke({'event':event,'events':[event],
            'base_plan':base,'profile':self.profile,'records':[],'policy':AutomationPolicy().model_dump(),
            'now':now.isoformat(),'role_results':[],'traces':[],'external_evidence':[]})
        self.assertTrue(runner.seen['activity']['scenario_wiki']['pages'])
        self.assertEqual(runner.seen['activity']['scenario_wiki']['version'], runner.seen['coordinator']['scenario_wiki']['version'])
        self.assertTrue(result['candidate']['wiki_usage'])


if __name__ == '__main__':
    unittest.main()
