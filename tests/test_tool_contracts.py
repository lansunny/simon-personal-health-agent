"""独立离线回归：契约、最小权限、分阶段错误及有限恢复，不消耗模型额度。"""
import copy
import json
import unittest
from dataclasses import replace
from datetime import datetime, timedelta
from pathlib import Path
from tempfile import TemporaryDirectory
from unittest.mock import AsyncMock, Mock, patch
from urllib.error import HTTPError, URLError

from app.errors import BudgetExceeded, ToolArgumentError, ToolCallError, ToolConfigurationError
from app.integrations import mcp_client
from app.multi_agent.runners import deepseek
from app.multi_agent.runners.deepseek import DeepSeekRunner, ModelCallError, execute_tool
from app.multi_agent.tools import (
    ENVIRONMENT_PURPOSES_BY_ROLE, ROLE_TOOL_ALLOWLIST, NoArguments, ToolBinding,
    assemble_role_tools,
)
from app.personal.capabilities import PersonalReadAccess, SkillCatalog, SkillRead
from app.personal.environment import EnvironmentAccess
from app.schemas import InputModel


class Answer(InputModel):
    answer: str


def tool_call(name, arguments, call_id):
    return {'id': call_id, 'type': 'function', 'function': {'name': name, 'arguments': arguments}}


def batch(*calls):
    return {'content': None, 'tool_calls': list(calls)}


def working_context():
    return {'goals': [], 'tasks': [{'id': 'a1', 'kind': 'activity'}, {'id': 'm1', 'kind': 'meal'}],
            'next_steps': [{'task_id': 'a1'}, {'task_id': 'm1'}],
            'recent_decisions': [], 'recent_feedback': [], 'observations': []}


def personal_access(role='personal_supervisor'):
    continuity = Mock()
    continuity.working_context.side_effect = lambda *_: working_context()
    continuity.list.return_value = working_context()['tasks']
    continuity.get.side_effect = lambda _kind, task_id: next(
        item for item in working_context()['tasks'] if item['id'] == task_id)
    return PersonalReadAccess(continuity, role=role)


class ScriptedRunner(DeepSeekRunner):
    def __init__(self, responses):
        self.responses = iter(responses)
        self.requests = []

    def request(self, messages, tools):
        self.requests.append(copy.deepcopy({'messages': messages, 'tools': tools}))
        return next(self.responses)


def tool_results(runner):
    # 各轮输入有历史副本，按tool_call_id去重。
    return {message['tool_call_id']: json.loads(message['content'])
            for request in runner.requests for message in request['messages'] if message['role'] == 'tool'}


class SkillContractTests(unittest.TestCase):
    def test_catalog_matches_enum_and_schema_has_only_name(self):
        catalog = SkillCatalog()
        schema = SkillRead.model_json_schema()
        self.assertEqual(set(schema['properties']), {'name'})
        self.assertEqual(set(schema['properties']['name']['enum']), set(catalog.catalog))
        self.assertFalse(schema['additionalProperties'])
        self.assertEqual(schema['required'], ['name'])
        self.assertTrue(schema['properties']['name']['description'])
        access = personal_access()
        binding = access.bindings()['load_skill']
        self.assertIn('{"name":"health-plan"}', binding.spec('load_skill')['function']['description'])
        for name in catalog.catalog:
            self.assertEqual(binding.call({'name': name})['name'], name)

    def test_bad_reference_rejected_before_reading_file(self):
        access = personal_access()
        binding = access.bindings()['load_skill']
        with patch.object(access.catalog, 'read') as read:
            with self.assertRaises(ToolArgumentError) as caught:
                binding.call({'name': 'health-plan', 'reference': 'event adjustment activity only'})
            self.assertEqual(caught.exception.result['code'], 'UNSUPPORTED_ARGUMENT')
            self.assertEqual(caught.exception.result['field'], 'reference')
            self.assertEqual(caught.exception.result['stage'], 'schema')
            read.assert_not_called()
        self.assertEqual(access.loaded, [])

    def test_unknown_names_and_paths_never_touch_disk(self):
        binding = personal_access().bindings()['load_skill']
        with patch.object(Path, 'read_text') as read:
            for name in ('../.env', 'E:/hengban/.env', 'https://example.invalid/x', 'admin'):
                with self.subTest(name=name), self.assertRaises(ToolArgumentError):
                    binding.call({'name': name})
            read.assert_not_called()


class RolePolicyTests(unittest.TestCase):
    def test_all_roles_assemble_with_required_tools(self):
        for role in ROLE_TOOL_ALLOWLIST:
            with self.subTest(role=role):
                bindings = assemble_role_tools(role, {}, retrieval=Mock(),
                                               extra_bindings=personal_access(role).bindings())
                self.assertLessEqual(set(bindings), ROLE_TOOL_ALLOWLIST[role])

    def test_invalid_registration_is_stopped_before_model_request(self):
        binding = ToolBinding(NoArguments, Mock(return_value={}))
        for role, extras in (
            ('analysis', {'read_profile': binding}),
            ('analysis', {'run_shell': binding}),
            ('analysis', {'submit_result': binding}),
            ('analysis', {'query_environment': binding}),
            ('personal_supervisor', {}),
            ('unknown', {}),
            ('personal_supervisor', {'read_working_context': object()}),
        ):
            with self.subTest(role=role, tools=list(extras)):
                runner = ScriptedRunner([])
                with self.assertRaises(ToolConfigurationError):
                    runner.run(role, {}, Answer, extra_bindings=extras)
                self.assertEqual(runner.requests, [])

    def test_personal_access_requires_explicit_role(self):
        with self.assertRaises(ToolConfigurationError):
            PersonalReadAccess(Mock()).bindings()

    def test_skill_requests_do_not_grant_tools(self):
        access = personal_access()
        tools = assemble_role_tools('personal_supervisor', {}, extra_bindings=access.bindings())
        names = set(tools)
        loaded = tools['load_skill'].call({'name': 'health-plan'})
        self.assertIn('query_environment', loaded['requested_tools'])
        self.assertNotIn('query_environment', tools)
        self.assertEqual(names, set(tools))

    def test_domain_task_queries_and_working_context_are_filtered(self):
        access = personal_access('activity')
        tools = access.bindings()
        self.assertEqual([t['id'] for t in tools['read_personal_tasks'].call({})], ['a1'])
        with self.assertRaises(ToolArgumentError):tools['read_personal_tasks'].call({'kind':'meal'})
        self.assertEqual(tools['read_personal_tasks'].call({'task_id':'m1'})['status'],'denied')
        context = tools['read_working_context'].call({})
        self.assertEqual([t['id'] for t in context['tasks']], ['a1'])
        self.assertEqual(context['next_steps'], [{'task_id': 'a1'}])
        self.assertNotIn('recent_decisions', context)

    def test_environment_schema_and_execution_enforce_role_purposes(self):
        env = EnvironmentAccess(Mock(), Mock(), {'allow_environment_queries': True}, [])
        env.query = Mock(return_value={'status': 'ok'})
        for role, allowed in ENVIRONMENT_PURPOSES_BY_ROLE.items():
            with self.subTest(role=role):
                binding = env.bindings(role)['query_environment']
                spec = binding.spec('query_environment')['function']['parameters']['properties']['purpose']
                self.assertEqual(set(spec.get('enum', [spec.get('const')])), allowed)
                for purpose in {'weather', 'outing', 'restaurants'}:
                    env.query.reset_mock()
                    if purpose in allowed:
                        self.assertEqual(binding.call({'purpose': purpose})['status'], 'ok')
                        env.query.assert_called_once()
                    else:
                        with self.assertRaises(ToolArgumentError):
                            binding.call({'purpose': purpose})
                        env.query.assert_not_called()
                        self.assertEqual(binding.invoke(purpose=purpose)['status'], 'denied')

    def test_revoked_environment_authorization_is_checked_at_execution(self):
        policy = {'allow_environment_queries': True}
        env = EnvironmentAccess(Mock(), Mock(), policy, [])
        binding = env.bindings('activity')['query_environment']
        policy['allow_environment_queries'] = False
        self.assertNotIn('query_environment', env.bindings('activity'))
        self.assertEqual(binding.call({'purpose': 'weather'})['status'], 'disabled')
        self.assertEqual(env.bindings('review'), {})
        self.assertEqual(env.bindings('unknown'), {})


class RunnerContractTests(unittest.TestCase):
    def run_supervisor(self, runner, trace=None, access=None):
        return runner.run('personal_supervisor', {}, Answer, trace=trace,
                          extra_bindings=(access or personal_access()).bindings())

    def test_independent_bad_calls_have_precise_feedback_and_recover(self):
        cases = json.loads((Path(__file__).parent / 'fixtures' / 'tool_contract_cases.json').read_text('utf-8'))
        for case in cases:
            with self.subTest(case=case['id']):
                access = personal_access()
                read = Mock(wraps=access.catalog.read)
                access.catalog.read = read
                runner = ScriptedRunner([
                    batch(tool_call('read_working_context', '{}', 'evidence'),
                          tool_call(case['tool'], case['arguments'], 'bad')),
                    batch(tool_call('load_skill', '{"name":"health-plan"}', 'fixed')),
                    batch(tool_call('submit_result', '{"answer":"ok"}', 'done')),
                ])
                trace = []
                self.assertEqual(self.run_supervisor(runner, trace, access), {'answer': 'ok'})
                error = tool_results(runner)['bad']
                self.assertEqual(error['code'], case['code'])
                self.assertEqual(error['stage'], case['stage'])
                if case.get('field'):
                    self.assertEqual(error['field'], case['field'])
                read.assert_called_once_with('health-plan')
                self.assertEqual(len(access.loaded), 1)
                self.assertEqual(len(runner.requests), 3)
                if case['tool'] == 'load_skill':
                    self.assertTrue(any('tool_recovered=load_skill' in item and 'extra_model_requests=1' in item for item in trace))
                else:
                    self.assertTrue(any('tool=unknown_tool' in item for item in trace))
                    self.assertNotIn('run_shell', '\n'.join(trace))

    def test_business_rejection_is_not_reported_as_invalid_json(self):
        access = personal_access()
        access.catalog.read = Mock(side_effect=[ValueError('private-path-and-secret'), {'name': 'health-plan', 'version': 'v1'}])
        runner = ScriptedRunner([
            batch(tool_call('read_working_context', '{}', 'read'), tool_call('load_skill', '{"name":"health-plan"}', 'bad')),
            batch(tool_call('load_skill', '{"name":"health-plan"}', 'fixed')),
            batch(tool_call('submit_result', '{"answer":"ok"}', 'done')),
        ])
        self.run_supervisor(runner, access=access)
        result = tool_results(runner)['bad']
        self.assertEqual(result['code'], 'TOOL_EXECUTION_REJECTED')
        self.assertEqual(result['stage'], 'execution')
        self.assertNotIn('private-path-and-secret', json.dumps(result))

    def test_failed_required_tool_cannot_satisfy_evidence(self):
        access = personal_access()
        access.continuity.working_context.side_effect = [ValueError('rejected'), working_context()]
        runner = ScriptedRunner([
            batch(tool_call('read_working_context', '{}', 'bad')),
            batch(tool_call('submit_result', '{"answer":"ok"}', 'early')),
            batch(tool_call('read_working_context', '{}', 'fixed')),
            batch(tool_call('submit_result', '{"answer":"ok"}', 'done')),
        ])
        self.run_supervisor(runner, access=access)
        self.assertEqual(tool_results(runner)['early']['code'], 'REQUIRED_EVIDENCE_MISSING')

    def test_same_round_or_denied_call_cannot_be_skipped_by_submit(self):
        for name, args in (('read_working_context', '{}'), ('unknown_tool', '{')):
            with self.subTest(tool=name):
                runner = ScriptedRunner([
                    batch(tool_call('read_working_context', '{}', 'evidence')),
                    batch(tool_call(name, args, 'query'), tool_call('submit_result', '{"answer":"ok"}', 'early')),
                    batch(tool_call('submit_result', '{"answer":"ok"}', 'done')),
                ])
                self.run_supervisor(runner)
                self.assertEqual(tool_results(runner)['early']['code'], 'EVIDENCE_FEEDBACK_PENDING')

    def test_first_round_read_and_submit_requires_another_round(self):
        runner = ScriptedRunner([
            batch(tool_call('read_working_context', '{}', 'read'), tool_call('submit_result', '{"answer":"ok"}', 'early')),
            batch(tool_call('submit_result', '{"answer":"ok"}', 'done')),
        ])
        self.run_supervisor(runner)
        self.assertEqual(tool_results(runner)['early']['code'], 'REQUIRED_EVIDENCE_MISSING')

    def test_output_validation_is_separate_and_recoverable(self):
        runner = ScriptedRunner([
            batch(tool_call('read_profile', '{}', 'read')),
            batch(tool_call('submit_result', '{"answer":"ok","unexpected":"sensitive"}', 'bad')),
            batch(tool_call('submit_result', '{"answer":"ok"}', 'done')),
        ])
        trace = []
        runner.run('analysis', {'profile': {}}, Answer, trace=trace)
        error = tool_results(runner)['bad']
        self.assertEqual(error['code'], 'OUTPUT_SCHEMA_INVALID')
        self.assertEqual(error['stage'], 'output')
        self.assertNotIn('sensitive', json.dumps(error))
        self.assertIn('analysis: output_schema_error', trace)

    def test_malformed_envelopes_execute_nothing(self):
        good = tool_call('load_skill', '{"name":"health-plan"}', 'good')
        invalid = [None, {}, {'id': 'bad', 'function': {}},
                   tool_call('load_skill', {}, 'bad'), tool_call('load_skill', '{}', ''),
                   good]  # 最后一项与第一项ID重复。
        for item in invalid:
            with self.subTest(item=item):
                access = personal_access()
                access.catalog.read = Mock()
                runner = ScriptedRunner([batch(good, item)])
                with self.assertRaises(ModelCallError):
                    self.run_supervisor(runner, access=access)
                access.catalog.read.assert_not_called()
                access.continuity.working_context.assert_not_called()

    def test_reused_call_id_in_later_round_is_rejected(self):
        runner = ScriptedRunner([
            batch(tool_call('read_profile', '{}', 'reused')),
            batch(tool_call('submit_result', '{"answer":"ok"}', 'reused')),
        ])
        with self.assertRaises(ModelCallError):
            runner.run('analysis', {'profile': {}}, Answer)

    def test_tool_call_ids_are_paired_before_next_model_request(self):
        runner = ScriptedRunner([
            batch(tool_call('read_working_context', '{}', 'a'), tool_call('load_skill', '{"reference":"bad"}', 'b')),
            batch(tool_call('load_skill', '{"name":"health-plan"}', 'c')),
            batch(tool_call('submit_result', '{"answer":"ok"}', 'done')),
        ])
        self.run_supervisor(runner)
        pending = []
        for message in runner.requests[-1]['messages']:
            if message['role'] == 'assistant':
                self.assertEqual(pending, [])
                pending = [call['id'] for call in message.get('tool_calls', [])]
            elif message['role'] == 'tool':
                self.assertIn(message['tool_call_id'], pending)
                pending.remove(message['tool_call_id'])
        self.assertEqual(pending, [])

    def test_whole_batch_stops_before_exceeding_tool_budget(self):
        access = personal_access()
        runner = ScriptedRunner([batch(tool_call('read_working_context', '{}', 'a'),
                                       tool_call('load_skill', '{"name":"health-plan"}', 'b'))])
        with patch.object(deepseek, 'settings', replace(deepseek.settings, agent_max_tool_calls=1)):
            with self.assertRaises(ModelCallError):
                self.run_supervisor(runner, access=access)
        access.continuity.working_context.assert_not_called()

    def test_loop_limit_stops_repeated_failures(self):
        runner = ScriptedRunner([batch(tool_call('load_skill', '{}', str(i))) for i in range(2)])
        with patch.object(deepseek, 'settings', replace(deepseek.settings, agent_max_turns=2)):
            with self.assertRaises(ModelCallError):
                self.run_supervisor(runner)
        self.assertEqual(len(runner.requests), 2)

    def test_unavailable_evidence_is_not_mistaken_for_protocol_failure(self):
        runner = ScriptedRunner([
            batch(tool_call('read_external_evidence', '{}', 'read')),
            batch(tool_call('submit_result', '{"answer":"evidence unavailable"}', 'done')),
        ])
        result = runner.run('advisor', {'external_evidence': [{'status': 'unavailable'}]}, Answer)
        self.assertEqual(result['answer'], 'evidence unavailable')

    def test_nonfinite_json_is_rejected(self):
        with self.assertRaises(ToolCallError) as caught:
            deepseek.parse_arguments('{"value":NaN}')
        self.assertEqual(caught.exception.result['code'], 'INVALID_JSON')


class ExecutionErrorTests(unittest.TestCase):
    def test_dependency_and_business_errors_are_safe_and_classified(self):
        secret = 'https://private.invalid/?key=DO_NOT_ECHO'
        cases = [
            (HTTPError(secret, 429, secret, {}, None), 'DEPENDENCY_RATE_LIMITED', 'dependency', True),
            (HTTPError(secret, 403, secret, {}, None), 'DEPENDENCY_HTTP_ERROR', 'dependency', False),
            (HTTPError(secret, 503, secret, {}, None), 'DEPENDENCY_HTTP_ERROR', 'dependency', True),
            (URLError(secret), 'DEPENDENCY_UNAVAILABLE', 'dependency', True),
            (TimeoutError(secret), 'DEPENDENCY_UNAVAILABLE', 'dependency', True),
            (PermissionError(secret), 'TOOL_PERMISSION_DENIED', 'authorization', False),
            (KeyError(secret), 'RESOURCE_NOT_FOUND', 'execution', False),
            (ValueError(secret), 'TOOL_EXECUTION_REJECTED', 'execution', False),
            (TypeError(secret), 'TOOL_EXECUTION_FAILED', 'execution', False),
        ]
        for error, code, stage, retryable in cases:
            with self.subTest(code=code, error=type(error).__name__):
                result = execute_tool(ToolBinding(NoArguments, Mock(side_effect=error)), {})
                self.assertEqual((result['code'], result['stage'], result['retryable']), (code, stage, retryable))
                self.assertNotIn('DO_NOT_ECHO', json.dumps(result))

    def test_daily_budget_exception_is_not_swallowed(self):
        error = BudgetExceeded('model', 200, 200, '2026-11-14', 'Asia/Shanghai')
        with self.assertRaises(BudgetExceeded):
            execute_tool(ToolBinding(NoArguments, Mock(side_effect=error)), {})


class MCPWhitelistTests(unittest.TestCase):
    def test_all_denied_or_invalid_calls_never_start_session(self):
        for requests in ([], [{'name': 'run_shell', 'arguments': {}}],
                         [{'name': 'weather', 'arguments': 'not an object'}], [None], {}):
            with self.subTest(requests=requests), patch.object(mcp_client, '_batch', new_callable=AsyncMock) as network:
                results = mcp_client.call_tools(requests)
                network.assert_not_called()
                self.assertTrue(all(result['status'] in ('denied', 'invalid_arguments') for result in results))

    def test_mixed_batch_keeps_order_and_reports_overflow(self):
        requests = [{'name': name, 'arguments': {}} for name in ('weather', 'run_shell', 'restaurants', 'outing', 'search')]
        with patch.object(mcp_client, '_batch', new_callable=AsyncMock) as network:
            network.return_value = [{'tool': name, 'status': 'ok'} for name in ('weather', 'restaurants', 'outing')]
            results = mcp_client.call_tools(requests)
            self.assertEqual(len(results), 5)
            self.assertEqual([r['status'] for r in results], ['ok', 'denied', 'ok', 'ok', 'limit_reached'])
            self.assertEqual([r['name'] for r in network.call_args.args[0]], ['weather', 'restaurants', 'outing'])
            self.assertEqual(results[4]['code'], 'BATCH_LIMIT_REACHED')

    def test_failed_session_does_not_leak_exception_or_lose_rejected_items(self):
        requests = [{'name': 'run_shell', 'arguments': {}}, {'name': 'weather', 'arguments': {}}]
        with patch.object(mcp_client, '_batch', new_callable=AsyncMock) as network:
            network.side_effect = RuntimeError('DO_NOT_ECHO')
            results = mcp_client.call_tools(requests)
        self.assertEqual([r['status'] for r in results], ['denied', 'unavailable'])
        self.assertNotIn('DO_NOT_ECHO', json.dumps(results))


class CapabilityFlowTests(unittest.TestCase):
    def test_planning_and_event_graphs_accept_real_capability_assembly(self):
        from zoneinfo import ZoneInfo
        from app.backend.service import Service
        from app.personal.agent import HealthPersonalAgent
        from app.personal.contracts import PersonalChatInput
        from app.personal.conversation import chat
        from app.multi_agent.runners.demo import DemoRunner

        seen = []

        class CheckedDemo(DemoRunner):
            def run(self, role, context, output_type, trace=None, retrieval=None, extra_bindings=None):
                assemble_role_tools(role, context, retrieval, extra_bindings)
                seen.append(role)
                return super().run(role, context, output_type, trace, retrieval, extra_bindings)

        with TemporaryDirectory(prefix='simon-tool-contract-') as directory:
            service = Service(directory)
            network = Mock(side_effect=AssertionError('offline flow attempted network'))
            agent = HealthPersonalAgent(service, start_worker=False, environment_caller=network)
            service.personal = agent
            agent._runner = lambda _mode: CheckedDemo()
            try:
                today = datetime.now(ZoneInfo('Asia/Shanghai')).date().isoformat()
                service.store.save_profile({'age':25,'height_cm':175,'baseline_weight_kg':70,'baseline_date':today,
                    'goal':'build_habits','available_activity_days':3,'minutes_per_session':20,
                    'sleep_bedtime':'23:00','sleep_wake_time':'07:00','sleep_target_hours':8,
                    'timezone_name':'Asia/Shanghai','food_preferences':['清淡口味'],'activity_constraints':[],
                    'needs_professional_support':False})
                result = chat(agent, PersonalChatInput(
                    message='每周三次，开始时间20:00，在家室内散步，每次20分钟。制定运动、饮食和睡眠计划。',
                    mode='demo', timezone_name='Asia/Shanghai'))
                run = result['run']
                self.assertEqual(run['status'], 'waiting_confirmation')
                self.assertIsNone(service.store.active_plan())
                self.assertEqual(service.decide(run['id'], True)['status'], 'approved')
                agent.sync_state()
                before = service.store.active_plan()
                exercise = next(row for row in before['body']['daily_schedule'] if row.get('kind') == 'exercise')
                start = datetime.fromisoformat(exercise['start_at'])
                event = {'source':'manual','external_id':'tool-policy-smoke','title':'临时会议','kind':'meeting',
                         'start_at':start.isoformat(),'end_at':(start+timedelta(hours=1)).isoformat(),
                         'source_text':'临时会议与室内散步时间冲突','timezone_name':'Asia/Shanghai'}
                job = agent.ingest(event, mode='demo')['job']
                self.assertEqual(agent.runtime.run_now(job['id'])['status'], 'succeeded')
                action = agent.actions()[0]
                self.assertEqual(action['status'], 'pending')
                candidate = action['body']['candidate']
                for field in ('meal_schedule', 'sleep_schedule'):
                    expected = copy.deepcopy(before['body'][field])
                    # 事项投影会补默认scheduled；已有状态及其余字段必须原样保留。
                    for item in expected:
                        item.setdefault('execution_status', 'scheduled')
                    self.assertEqual(len(candidate[field]), len(expected))
                    self.assertEqual({item['logical_id']: item for item in candidate[field]},
                                     {item['logical_id']: item for item in expected})
                self.assertEqual(service.store.active_plan()['version'], before['version'])
                self.assertEqual({row['role'] for row in action['body']['role_results']}, {'activity'})
                self.assertFalse(action['body']['unresolved'])
                self.assertTrue({'router', 'analysis', 'activity', 'diet', 'sleep', 'coordinator'} <= set(seen))
                network.assert_not_called()
            finally:
                agent.close()
                service.close()


if __name__ == '__main__':
    unittest.main()
