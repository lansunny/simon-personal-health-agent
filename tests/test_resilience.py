"""四批故障实验；模拟依赖、隔离SQLite、真实短时等待，不调用外网模型。"""
from contextlib import asynccontextmanager
from dataclasses import replace
from datetime import datetime,timedelta,timezone
import io
import json
from pathlib import Path
import sqlite3
import subprocess
import sys
from tempfile import TemporaryDirectory
import threading
import time
from types import SimpleNamespace
import unittest
from unittest.mock import Mock,patch
from urllib.error import HTTPError

from app import execution,resilience
from app.backend.storage import Store
from app.backend.service import Service,Conflict
from app.errors import BudgetExceeded
from app.execution import ExecutionStopped,scope,bounded_call
from app.resilience import CircuitStore,Controller,DependencyFailure
from app.multi_agent.runners import deepseek
from app.multi_agent.runners.demo import DemoRunner
from app.multi_agent.graph import build_graph
from app.integrations import mcp_client,weather_providers
from app.multi_agent.weather_rules import assess_forecast
from app.personal.runtime import JobRuntime


class Clock:
    def __init__(self):self.value=1000.0
    def __call__(self):return self.value
    def advance(self,seconds):self.value+=seconds


class FaultCase(unittest.TestCase):
    def setUp(self):
        self.temp=TemporaryDirectory(prefix='simon-resilience-')
        self.root=Path(self.temp.name)
        self.clock=Clock()
        self.events=[];self.observations={}
        self.store=CircuitStore(self.root/'health.sqlite3')
        self.control=Controller(self.store,clock=self.clock,sleep=self.clock.advance,jitter=lambda:0)
        self.token=resilience.CONTROLLER.set(self.control)
        self.event_token=execution.EVENT_SINK.set(self.events)

    def tearDown(self):
        execution.EVENT_SINK.reset(self.event_token)
        resilience.CONTROLLER.reset(self.token)
        self.temp.cleanup()

    def runner(self):
        value=object.__new__(deepseek.DeepSeekRunner)
        value.key='offline-key';value.model='offline-model';value.base_url='https://example.invalid'
        return value

    def health(self,key):
        with self.store.connection() as db:
            return db.execute('SELECT failures,open_until,probe_until,throttle_until FROM circuits WHERE key=?',(key,)).fetchone()

    def profile(self):
        return {'age':25,'height_cm':175,'baseline_weight_kg':70,'baseline_date':'2026-11-16',
                'goal':'build_habits','available_activity_days':3,'minutes_per_session':20,
                'sleep_bedtime':'23:00','sleep_wake_time':'07:00','sleep_target_hours':8,
                'timezone_name':'Asia/Shanghai','food_preferences':['清淡口味'],
                'activity_constraints':[],'needs_professional_support':False}

    def service(self,runner=None):
        service=Service(self.root/'business')
        service.store.save_profile(self.profile())
        if runner:
            service.graphs['demo']=build_graph(runner,service.saver,service.memory)
        return service

    request='每周三次，每次20分钟，20:00在家室内散步。制定运动、饮食和睡眠计划。'


class Phase1ClassificationTests(FaultCase):
    def test_real_agent_usage_counts_each_transport_attempt(self):
        from app.personal.agent import HealthPersonalAgent
        service=self.service();agent=HealthPersonalAgent(service,start_worker=False);service.personal=agent
        config=replace(deepseek.settings,deepseek_api_key='offline-key',deepseek_model='offline-model',deepseek_base_url='https://example.invalid')
        try:
            response={'choices':[{'message':{'content':'ok'}}]}
            with patch.object(deepseek,'settings',config),patch.object(deepseek,'urlopen',side_effect=[
                    HTTPError('https://example.invalid',503,'injected',{},None),io.BytesIO(json.dumps(response).encode())]):
                agent._runner('live').request([{'role':'user','content':'probe'}],[])
            rows=agent.runtime.usage();used=sum(r['used'] for r in rows if r['kind']=='model')
            self.assertEqual(used,2)
            self.observations={'persisted_model_usage':used,'physical_attempts':2}
        finally:agent.close();service.close()
    def test_model_transient_retry_and_physical_meter(self):
        meter=Mock()
        response={'choices':[{'message':{'content':'ok'}}]}
        with scope('task',10,clock=self.clock),resilience.model_meter(meter), \
                patch.object(deepseek,'urlopen',side_effect=[HTTPError('https://example.invalid',503,'injected',{},None),
                                                           io.BytesIO(json.dumps(response).encode())]) as transport:
            result=self.runner().request([{'role':'user','content':'probe'}],[])
        self.assertEqual(result,{'content':'ok'})
        self.assertEqual(transport.call_count,2);self.assertEqual(meter.call_count,2)
        self.observations={'physical_requests':transport.call_count,'metered_requests':meter.call_count,'recovered':True}

    def test_auth_error_is_permanent_and_does_not_trip_circuit(self):
        call=Mock(side_effect=HTTPError('https://example.invalid',401,'DO_NOT_ECHO',{},None))
        with self.assertRaises(DependencyFailure) as caught:
            self.control.call('auth',call,isolate=False)
        self.assertEqual(caught.exception.code,'AUTH_CONFIGURATION')
        self.assertEqual(call.call_count,1);self.assertEqual(self.health('auth')[0],0)
        self.assertNotIn('DO_NOT_ECHO',str(caught.exception))
        self.observations={'attempts':1,'circuit_failures':0,'retryable':False}

    def test_retry_after_respected_without_exceeding_parent_budget(self):
        call=Mock(side_effect=[HTTPError('https://example.invalid',429,'injected',{'Retry-After':'2'},None),{'ok':True}])
        with scope('task',5,clock=self.clock):
            self.assertEqual(self.control.call('rate',call,isolate=False),{'ok':True})
        self.assertGreaterEqual(self.clock.value,1002)
        self.assertEqual(call.call_count,2)
        second=Mock(side_effect=HTTPError('https://example.invalid',429,'injected',{'Retry-After':'20'},None))
        start=self.clock()
        with scope('task',1,clock=self.clock),self.assertRaises(DependencyFailure):
            self.control.call('rate-long',second,isolate=False)
        self.assertEqual(second.call_count,1);self.assertEqual(self.clock(),start)
        self.observations={'short_retry_after_recovered':True,'long_retry_after_attempts':1,'oversleep_seconds':0}

    def test_backup_model_is_explicit_and_each_attempt_is_metered(self):
        meter=Mock();models=[]
        def transport(request,**_kwargs):
            model=json.loads(request.data)['model'];models.append(model)
            if model=='offline-model':raise TimeoutError('injected')
            return io.BytesIO(json.dumps({'choices':[{'message':{'content':'backup'}}]}).encode())
        config=replace(deepseek.settings,backup_model='offline-backup',backup_base_url='https://backup.invalid',backup_api_key='offline-backup-key')
        with scope('task',10,clock=self.clock),resilience.model_meter(meter), \
                patch.object(deepseek,'settings',config),patch.object(deepseek,'urlopen',side_effect=transport):
            self.assertEqual(self.runner().request([{'role':'user','content':'probe'}],[])['content'],'backup')
        self.assertEqual(models,['offline-model']*3+['offline-backup'])
        self.assertEqual(meter.call_count,4)
        self.observations={'primary_attempts':3,'backup_attempts':1,'metered_requests':4}

    def test_daily_budget_does_not_retry_or_make_network_request(self):
        error=BudgetExceeded('model',200,200,'2026-11-16','Asia/Shanghai')
        with resilience.model_meter(Mock(side_effect=error)),patch.object(deepseek,'urlopen') as transport:
            with self.assertRaises(BudgetExceeded):self.runner().request([{'role':'user','content':'probe'}],[])
        transport.assert_not_called()
        self.observations={'physical_requests':0,'budget_error_propagated':True}

    def test_permanent_job_error_is_not_retried(self):
        store=Store(self.root/'jobs.sqlite3');handler=Mock(side_effect=ValueError('injected'))
        runtime=JobRuntime(store,handler,start_worker=False)
        try:
            job=runtime.enqueue('probe',{},'permanent')
            first=runtime.run_now(job['id']);runtime.run_now(job['id'])
            self.assertEqual(first['status'],'failed');self.assertEqual(handler.call_count,1)
            self.observations={'job_status':first['status'],'handler_calls':handler.call_count}
        finally:runtime.close()

    def test_transient_job_retries_preserve_deadline_and_stop_at_limit(self):
        store=Store(self.root/'jobs.sqlite3')
        handler=Mock(side_effect=DependencyFailure('DEPENDENCY_CONNECTION',retryable=True))
        runtime=JobRuntime(store,handler,start_worker=False)
        try:
            job=runtime.enqueue('probe',{},'transient');deadline=job['deadline_at']
            for index in range(3):
                result=runtime.run_now(job['id'])
                self.assertEqual(result['deadline_at'],deadline)
                self.assertEqual(result['status'],'retry' if index<2 else 'failed')
            self.assertEqual(handler.call_count,3)
            self.observations={'job_attempts':3,'deadline_reset':False,'terminal_status':result['status']}
        finally:runtime.close()


class Phase2DeadlineTests(FaultCase):
    def test_already_running_old_attempt_cannot_write_after_reclaim(self):
        store=Store(self.root/'running-reclaim.sqlite3')
        with store.connection() as db:db.execute('CREATE TABLE proof (owner TEXT)')
        entered=threading.Event();release=threading.Event();finished=threading.Event();result={}
        def old_handler(_job):
            entered.set();release.wait(2)
            try:
                with store.connection() as db:db.execute("INSERT INTO proof VALUES ('old')")
            finally:finished.set()
        def new_handler(_job):
            with store.connection() as db:db.execute("INSERT INTO proof VALUES ('new')")
            return {'status':'done'}
        old=JobRuntime(store,old_handler,start_worker=False);new=JobRuntime(store,new_handler,start_worker=False)
        job=old.enqueue('probe',{},'running-reclaim')
        worker=threading.Thread(target=lambda:result.update(old.run_now(job['id'])))
        try:
            worker.start();self.assertTrue(entered.wait(1))
            with store.connection() as db:db.execute('UPDATE personal_jobs SET lease_until=? WHERE id=?',('2000-01-01T00:00:00+00:00',job['id']))
            second=new._claim(job['id']);self.assertEqual(second['attempts'],2)
            worker.join(1);self.assertFalse(worker.is_alive());release.set();self.assertTrue(finished.wait(1))
            recovered=new._execute(second);self.assertEqual(recovered['status'],'succeeded')
            with store.connection() as db:rows=[row[0] for row in db.execute('SELECT owner FROM proof')]
            self.assertEqual(rows,['new'])
            self.observations={'old_handler_started':True,'old_late_rows':0,'new_effect_rows':1,'recovered_attempt':2}
        finally:release.set();worker.join(2);finished.wait(1);old.close();new.close()
    def test_legacy_future_jobs_migrate_without_expiring_before_due_time(self):
        store=Store(self.root/'legacy.sqlite3')
        due=datetime.now(timezone.utc)+timedelta(days=2)
        with store.connection() as db:
            db.execute('CREATE TABLE personal_jobs (id TEXT PRIMARY KEY,kind TEXT,status TEXT,dedupe_key TEXT UNIQUE,payload TEXT,run_at TEXT,attempts INTEGER,max_attempts INTEGER,owner TEXT,lease_until TEXT,result TEXT,error TEXT,created_at TEXT,updated_at TEXT)')
            db.execute('INSERT INTO personal_jobs VALUES (?,?,?,?,?,?,?,?,?,?,?,?,?,?)',
                       ('legacy','probe','pending','legacy','{}',due.isoformat(),0,3,None,None,None,None,due.isoformat(),due.isoformat()))
        runtime=JobRuntime(store,Mock(return_value={}),start_worker=False)
        try:
            migrated=runtime.get('legacy')
            self.assertGreater(datetime.fromisoformat(migrated['deadline_at']),due)
            self.assertEqual(runtime.run_now('legacy')['status'],'succeeded')
            deadline=datetime.fromisoformat(runtime.get('legacy')['deadline_at'])
            self.assertLess((deadline-datetime.now(timezone.utc)).total_seconds(),241)
            self.observations={'future_due_preserved':True,'manual_early_run_gets_current_budget':True}
        finally:runtime.close()

    def test_timeout_during_entry_preparation_finalizes_created_run(self):
        service=self.service()
        original=service.memory.link_message
        def stop_after_run_was_created(*args,**kwargs):
            original(*args,**kwargs)
            raise ExecutionStopped('DEADLINE_EXCEEDED','task')
        try:
            with patch.object(service.memory,'link_message',side_effect=stop_after_run_was_created):
                with self.assertRaises(ExecutionStopped):service.generate('demo',self.request,timezone_offset=-480)
            statuses=[service.store.run(key)['status'] for key in service.store.runs()]
            self.assertEqual(statuses,['timed_out']);self.assertIsNone(service.store.active_plan())
            self.observations={'timeout_phase':'entry_preparation','durable_status':'timed_out','active_plan':False}
        finally:service.close()
    def test_dependency_leaves_parent_time_for_degradation_and_finalization(self):
        def slow():self.clock.advance(9.5)
        with scope('task',10,clock=self.clock):
            with self.assertRaises(DependencyFailure):self.control.call('optional',slow,timeout=100,attempts=1,isolate=False)
            remaining=execution.remaining(100)
            self.assertGreater(remaining,0)
        budget=next(item['budget_seconds'] for item in self.events if item['event']=='scope.start' and item['layer']=='dependency')
        self.assertEqual(budget,9)
        self.observations={'parent_budget':10,'allocated_dependency_budget':budget,'parent_remaining':remaining,'parent_alive':True}
    def test_shutdown_signal_stops_running_job_without_waiting_for_handler(self):
        entered=threading.Event();release=threading.Event()
        def handler(_job):entered.set();release.wait(2);return {}
        runtime=JobRuntime(Store(self.root/'shutdown.sqlite3'),handler,start_worker=False)
        job=runtime.enqueue('probe',{},'shutdown');result={}
        worker=threading.Thread(target=lambda:result.update(runtime.run_now(job['id'])))
        try:
            worker.start();self.assertTrue(entered.wait(1));runtime.close();worker.join(1)
            self.assertFalse(worker.is_alive());self.assertEqual(result['status'],'cancelled')
            self.observations={'shutdown_observed':True,'job_status':result['status'],'handler_return_required':False}
        finally:release.set();worker.join(2);runtime.close()
    def test_root_entry_deadline_bounds_uncooperative_work_and_rejects_its_late_write(self):
        store=Store(self.root/'root-entry.sqlite3')
        with store.connection() as db:db.execute('CREATE TABLE proof (value INTEGER)')
        release=threading.Event();finished=threading.Event()
        @execution.task_execution
        def entry():
            release.wait(2)
            try:
                with store.connection() as db:db.execute('INSERT INTO proof VALUES (1)')
            finally:finished.set()
        try:
            start=time.monotonic()
            with patch.object(execution,'settings',replace(execution.settings,task_timeout_seconds=0.04)):
                with self.assertRaises(ExecutionStopped) as caught:entry()
            elapsed=time.monotonic()-start
            self.assertEqual(caught.exception.layer,'task');self.assertLess(elapsed,0.5)
            release.set();self.assertTrue(finished.wait(1))
            with store.connection() as db:count=db.execute('SELECT COUNT(*) FROM proof').fetchone()[0]
            self.assertEqual(count,0)
            self.observations={'deadline_seconds':0.04,'returned_seconds':elapsed,'late_business_rows':count}
        finally:release.set();finished.wait(1)

    def test_control_state_write_failure_remains_recoverable_without_false_success(self):
        store=Store(self.root/'control.sqlite3')
        locker=sqlite3.connect(store.path,check_same_thread=False)
        def handler(_job):
            locker.execute('BEGIN IMMEDIATE')
            return {'status':'done'}
        runtime=JobRuntime(store,handler,start_worker=False)
        try:
            job=runtime.enqueue('probe',{},'control')
            with self.assertRaises(sqlite3.OperationalError):runtime.run_now(job['id'])
            locker.rollback()
            self.assertEqual(runtime.get(job['id'])['status'],'running')
            with store.connection() as db:db.execute('UPDATE personal_jobs SET lease_until=? WHERE id=?',('2000-01-01T00:00:00+00:00',job['id']))
            runtime.handler=lambda _job:{'status':'recovered'}
            result=runtime.run_now(job['id']);self.assertEqual(result['status'],'succeeded');self.assertEqual(result['attempts'],2)
            self.observations={'false_success_reported':False,'recovered_attempt':2,'recovered_status':'succeeded'}
        finally:locker.rollback();locker.close();runtime.close()
    def test_model_dependency_timeout_can_use_backup_but_parent_timeout_cannot(self):
        for origin,advance,expected_backup in (('dependency',36,True),('node:activity',81,False),('task',101,False)):
            with self.subTest(origin=origin):
                clock=Clock();models=[]
                control=Controller(self.store,clock=clock,sleep=clock.advance,jitter=lambda:0)
                token=resilience.CONTROLLER.set(control)
                def transport(request,**_kwargs):
                    model=json.loads(request.data)['model'];models.append(model)
                    if model=='offline-model':clock.advance(advance)
                    return io.BytesIO(json.dumps({'choices':[{'message':{'content':'ok'}}]}).encode())
                config=replace(deepseek.settings,backup_model='offline-backup',backup_base_url='https://backup.invalid',backup_api_key='offline-backup-key')
                try:
                    if expected_backup:
                        with scope('task',100,clock=clock),scope('node:activity',80), \
                                patch.object(deepseek,'settings',config),patch.object(deepseek,'urlopen',side_effect=transport):
                            self.runner().request([{'role':'user','content':'probe'}],[])
                        self.assertEqual(models,['offline-model','offline-backup'])
                    else:
                        with self.assertRaises(ExecutionStopped) as caught:
                            with scope('task',100,clock=clock),scope('node:activity',80), \
                                    patch.object(deepseek,'settings',config),patch.object(deepseek,'urlopen',side_effect=transport):
                                self.runner().request([{'role':'user','content':'probe'}],[])
                        self.assertEqual(caught.exception.layer,origin);self.assertEqual(models,['offline-model'])
                finally:resilience.CONTROLLER.reset(token)
        self.observations={'dependency_expiry_can_fallback':True,'node_or_task_expiry_stops_fallback':True}

    def test_tool_timeout_can_be_reported_to_agent_while_parent_remains_live(self):
        from app.multi_agent.tools import ToolBinding,NoArguments
        release=threading.Event();finished=threading.Event()
        def slow():
            release.wait(2);finished.set();return {'late':True}
        try:
            with scope('task',2),patch.object(deepseek,'settings',replace(deepseek.settings,tool_timeout_seconds=0.04)):
                result=deepseek.execute_tool(ToolBinding(NoArguments,slow),{},'history')
                self.assertEqual(result['code'],'TOOL_TIMEOUT');execution.check()
            self.observations={'tool_error':result['code'],'timeout_layer':result['timeout_layer'],'parent_alive':True}
        finally:release.set();finished.wait(1)

    def test_overall_graph_deadline_prevents_downstream_coordination_and_activation(self):
        release=threading.Event();calls=[]
        class SlowDomains(DemoRunner):
            def run(self,role,*args,**kwargs):
                calls.append(role)
                if role in ('activity','diet','sleep'):release.wait(2)
                return super().run(role,*args,**kwargs)
        service=self.service(SlowDomains())
        try:
            with self.assertRaises(ExecutionStopped) as caught:
                with scope('task',0.15):service.generate('demo',self.request,timezone_offset=-480)
            self.assertEqual(caught.exception.layer,'task');self.assertNotIn('coordinator',calls)
            self.assertIsNone(service.store.active_plan())
            statuses=[service.store.run(key)['status'] for key in service.store.runs()]
            self.assertEqual(statuses,['timed_out'])
            self.observations={'timeout_origin':'task','coordinator_called':False,'active_plan':False,'run_status':'timed_out'}
        finally:release.set();service.close()

    def test_transient_sqlite_lock_is_classified_without_rerunning_permanent_errors(self):
        store=Store(self.root/'locked.sqlite3')
        locker=sqlite3.connect(store.path,check_same_thread=False);locker.execute('BEGIN IMMEDIATE')
        def handler(_job):
            db=sqlite3.connect(store.path,timeout=0.01)
            try:db.execute('CREATE TABLE locked_proof (value INTEGER)')
            except sqlite3.OperationalError:
                locker.rollback();raise
            finally:db.close()
        # 先构造队列并领取，再制造业务事务锁竞争，控制面仍能记录结果。
        locker.rollback()
        runtime=JobRuntime(store,handler,start_worker=False)
        try:
            job=runtime.enqueue('probe',{},'locked');claimed=runtime._claim(job['id'])
            locker.execute('BEGIN IMMEDIATE')
            result=runtime._execute(claimed)
            self.assertEqual(result['status'],'retry');self.assertTrue(result['result']['retryable'])
            self.observations={'sqlite_busy_retryable':True,'status':result['status']}
        finally:locker.rollback();locker.close();runtime.close()
    def test_parent_deadline_dominates_all_children(self):
        for layer in ('node:activity','dependency','attempt'):
            with self.subTest(layer=layer):
                clock=Clock()
                with self.assertRaises(ExecutionStopped) as caught:
                    with scope('task',1,clock=clock),scope(layer,100):
                        self.assertLessEqual(execution.remaining(100),1)
                        clock.advance(1.1);execution.check()
                self.assertEqual(caught.exception.layer,'task')
        self.observations={'timeout_origin':'task','children_cannot_extend_parent':True}

    def test_child_deadline_does_not_cancel_sibling(self):
        with scope('task',10,clock=self.clock):
            with self.assertRaises(ExecutionStopped) as caught:
                with scope('node:activity',1):self.clock.advance(2);execution.check()
            self.assertEqual(caught.exception.layer,'node:activity')
            with scope('node:diet',3):execution.check();self.assertEqual(execution.remaining(100),3)
        self.observations={'failed_child':'activity','unaffected_sibling':'diet'}

    def test_dependency_timeout_allows_next_dependency_with_remaining_budget(self):
        config=replace(resilience.settings,external_attempt_timeout_seconds=1)
        def slow():self.clock.advance(2);return {'late':True}
        with scope('task',5,clock=self.clock),patch.object(resilience,'settings',config):
            with self.assertRaises(DependencyFailure):self.control.call('slow',slow,timeout=1,attempts=1,isolate=False)
            self.assertEqual(self.control.call('backup',lambda:{'ok':True},attempts=1,isolate=False),{'ok':True})
        self.observations={'late_result_rejected':True,'backup_with_remaining_budget':True}

    def test_attempt_timeout_is_retryable_but_parent_timeout_is_not(self):
        config=replace(resilience.settings,external_attempt_timeout_seconds=0.5)
        count=0
        def function():
            nonlocal count
            count+=1
            if count==1:self.clock.advance(0.6)
            return {'attempt':count}
        with scope('task',5,clock=self.clock),patch.object(resilience,'settings',config):
            self.assertEqual(self.control.call('slow-first',function,isolate=False),{'attempt':2})
        with self.assertRaises(ExecutionStopped) as caught:
            with scope('task',0.1,clock=self.clock),patch.object(resilience,'settings',config):
                self.control.call('root-expired',lambda:self.clock.advance(0.2),isolate=False)
        self.assertEqual(caught.exception.layer,'task')
        self.observations={'attempt_recovered':True,'task_expiry_propagated':True}

    def test_transaction_rolls_back_when_deadline_expires_before_commit(self):
        store=Store(self.root/'state.sqlite3')
        with store.connection() as db:db.execute('CREATE TABLE proof (value INTEGER)')
        with self.assertRaises(ExecutionStopped):
            with scope('task',1,clock=self.clock),store.connection() as db:
                db.execute('INSERT INTO proof VALUES (1)');self.clock.advance(2)
        with store.connection() as db:count=db.execute('SELECT COUNT(*) FROM proof').fetchone()[0]
        self.assertEqual(count,0)
        self.observations={'rows_after_expired_transaction':count}

    def test_running_cancellation_blocks_late_business_write(self):
        store=Store(self.root/'cancel.sqlite3')
        with store.connection() as db:db.execute('CREATE TABLE proof (value INTEGER)')
        entered=threading.Event();release=threading.Event();finished=threading.Event()
        def handler(_job):
            entered.set();release.wait(2)
            try:
                with store.connection() as db:db.execute('INSERT INTO proof VALUES (1)')
            finally:finished.set()
        runtime=JobRuntime(store,handler,start_worker=False)
        result={}
        job=runtime.enqueue('probe',{},'cancel')
        worker=threading.Thread(target=lambda:result.update(runtime.run_now(job['id'])))
        try:
            worker.start();self.assertTrue(entered.wait(1))
            self.assertEqual(runtime.cancel(job['id'])['status'],'cancelling')
            worker.join(1);self.assertFalse(worker.is_alive());self.assertEqual(result['status'],'cancelled')
            release.set();self.assertTrue(finished.wait(1))
            with store.connection() as db:count=db.execute('SELECT COUNT(*) FROM proof').fetchone()[0]
            self.assertEqual(count,0)
            self.observations={'job_status':result['status'],'late_business_rows':count}
        finally:release.set();worker.join(2);runtime.close()

    def test_task_deadline_returns_before_late_handler_and_fences_write(self):
        store=Store(self.root/'timeout.sqlite3')
        with store.connection() as db:db.execute('CREATE TABLE proof (value INTEGER)')
        release=threading.Event();finished=threading.Event()
        def handler(_job):
            release.wait(2)
            try:
                with store.connection() as db:db.execute('INSERT INTO proof VALUES (1)')
            finally:finished.set()
        runtime=JobRuntime(store,handler,start_worker=False)
        try:
            job=runtime.enqueue('probe',{},'timeout')
            with store.connection() as db:
                db.execute('UPDATE personal_jobs SET deadline_at=? WHERE id=?',((datetime.now(timezone.utc)+timedelta(seconds=0.08)).isoformat(),job['id']))
            start=time.monotonic();result=runtime.run_now(job['id']);elapsed=time.monotonic()-start
            self.assertEqual(result['status'],'timed_out');self.assertLess(elapsed,0.5)
            release.set();self.assertTrue(finished.wait(1))
            with store.connection() as db:count=db.execute('SELECT COUNT(*) FROM proof').fetchone()[0]
            self.assertEqual(count,0)
            self.observations={'deadline_seconds':0.08,'returned_seconds':elapsed,'late_business_rows':count}
        finally:release.set();runtime.close()

    def test_reclaimed_attempt_never_enters_old_handler_or_overwrites_attempt_status(self):
        store=Store(self.root/'lease.sqlite3');old_handler=Mock(return_value={})
        old=JobRuntime(store,old_handler,start_worker=False);new=JobRuntime(store,Mock(return_value={}),start_worker=False)
        try:
            job=old.enqueue('probe',{},'lease');first=old._claim(job['id'])
            with store.connection() as db:db.execute('UPDATE personal_jobs SET lease_until=? WHERE id=?',('2000-01-01T00:00:00+00:00',job['id']))
            second=new._claim(job['id']);self.assertEqual(second['attempts'],2)
            old._execute(first);old_handler.assert_not_called()
            with store.connection() as db:
                first_status=db.execute('SELECT status FROM personal_job_attempts WHERE job_id=? AND attempt=1',(job['id'],)).fetchone()[0]
            self.assertEqual(first_status,'interrupted')
            self.assertEqual(new._execute(second)['status'],'succeeded')
            self.observations={'old_handler_calls':0,'old_attempt_status':first_status,'recovered_attempt':2}
        finally:old.close();new.close()

    def test_expired_queued_job_is_not_started(self):
        runtime=JobRuntime(Store(self.root/'queue.sqlite3'),Mock(),start_worker=False)
        try:
            job=runtime.enqueue('probe',{},'expired')
            with runtime.store.connection() as db:db.execute('UPDATE personal_jobs SET deadline_at=? WHERE id=?',('2000-01-01T00:00:00+00:00',job['id']))
            result=runtime.run_now(job['id']);self.assertEqual(result['status'],'timed_out')
            runtime.handler.assert_not_called()
            self.observations={'attempts':result['attempts'],'status':result['status']}
        finally:runtime.close()

    def test_process_exit_recovery_reconciles_existing_idempotent_effect(self):
        # 子进程只连接本测试的临时库；提交后、回执返回前退出。
        store=Store(self.root/'restart.sqlite3')
        with store.connection() as db:db.execute('CREATE TABLE receipts (key TEXT PRIMARY KEY)')
        marker=self.root/'child-ready'
        code='''import sys,time
from pathlib import Path
from app.backend.storage import Store
from app.personal.runtime import JobRuntime
store=Store(sys.argv[1])
def handler(job):
    with store.connection() as db:db.execute("INSERT OR IGNORE INTO receipts VALUES (?)",(job['dedupe_key'],))
    Path(sys.argv[2]).write_text(job['id'])
    time.sleep(30)
runtime=JobRuntime(store,handler,start_worker=False)
job=runtime.enqueue('probe',{},'restart')
runtime.run_now(job['id'])
'''
        child=subprocess.Popen([sys.executable,'-B','-c',code,str(store.path),str(marker)],
            cwd=Path(__file__).resolve().parents[1],stdout=subprocess.DEVNULL,stderr=subprocess.DEVNULL,
            creationflags=getattr(subprocess,'CREATE_NO_WINDOW',0))
        runtime=None
        try:
            until=time.monotonic()+5
            while not marker.exists() and time.monotonic()<until and child.poll() is None:time.sleep(0.02)
            self.assertTrue(marker.exists(),'isolated child did not reach the commit point')
            job_id=marker.read_text();child.kill();child.wait(timeout=2)
            with store.connection() as db:db.execute('UPDATE personal_jobs SET lease_until=? WHERE id=?',('2000-01-01T00:00:00+00:00',job_id))
            def recover(job):
                with store.connection() as db:db.execute('INSERT OR IGNORE INTO receipts VALUES (?)',(job['dedupe_key'],))
                return {'status':'reconciled'}
            runtime=JobRuntime(store,recover,start_worker=False)
            result=runtime.run_now(job_id)
            with store.connection() as db:count=db.execute('SELECT COUNT(*) FROM receipts').fetchone()[0]
            self.assertEqual(result['status'],'succeeded');self.assertEqual(result['attempts'],2);self.assertEqual(count,1)
            self.observations={'actual_child_exit':True,'recovered_attempt':2,'durable_effect_count':count}
        finally:
            if child.poll() is None:child.kill();child.wait(timeout=2)
            if runtime:runtime.close()


class Phase3DegradationTests(FaultCase):
    def test_batch_local_deadline_keeps_completed_tool_results(self):
        import asyncio
        from dataclasses import replace
        # 批次的局部期限耗尽，父任务尚有预算，已完成项必须继续可用。
        async def partial(_requests,progress):
            progress.append({'tool':'weather','status':'ok'})
            await asyncio.sleep(1)
        with scope('task',2),patch.object(mcp_client,'settings',replace(mcp_client.settings,tool_timeout_seconds=0.02)), \
                patch.object(mcp_client,'_batch',side_effect=partial):
            results=mcp_client.call_tools([{'name':n,'arguments':{}} for n in ('weather','restaurants')])
            execution.check()
        self.assertEqual(results[0]['status'],'ok');self.assertEqual(results[1]['code'],'TOOL_BATCH_TIMEOUT')
        self.observations={'first_success_preserved':True,'remaining_status':results[1]['code'],'parent_alive':True}

    def test_event_required_domain_failure_blocks_candidate_without_changing_plan(self):
        from app.personal.agent import HealthPersonalAgent
        from evals.tracing import fixed_clock
        class FailedActivity(DemoRunner):
            def run(self,role,*args,**kwargs):
                if role=='activity':raise deepseek.ModelCallError('injected')
                return super().run(role,*args,**kwargs)
        service=self.service();agent=HealthPersonalAgent(service,start_worker=False);service.personal=agent
        try:
            with fixed_clock('2026-11-16T06:00:00+08:00'):
                seed=service.generate('demo',self.request,timezone_offset=-480);service.decide(seed['id'],True);agent.sync_state()
                before=service.store.active_plan();activity=next(r for r in before['body']['daily_schedule'] if r['kind']=='exercise')
                start=datetime.fromisoformat(activity['start_at']);agent._runner=lambda _mode:FailedActivity()
                job=agent.ingest({'external_id':'domain-blocked','title':'会议','start_at':start.isoformat(),
                                 'end_at':(start+timedelta(hours=1)).isoformat()},mode='demo')['job']
                result=agent.runtime.run_now(job['id']);action=agent.actions()[0]
                self.assertEqual(result['status'],'succeeded');self.assertEqual(action['status'],'blocked')
                self.assertEqual(action['body']['role_failures'][0]['role'],'activity')
                self.assertEqual(service.store.active_plan()['version'],before['version'])
                self.observations={'execution_status':'succeeded','business_status':'blocked','active_version_unchanged':True}
        finally:agent.close();service.close()

    def test_receipt_reconciliation_prevents_retry_after_effect_was_already_applied(self):
        runtime=JobRuntime(Store(self.root/'receipt.sqlite3'),Mock(side_effect=ConnectionError('injected after commit')),start_worker=False)
        runtime.reconciler=lambda _job:{'action_id':'fixture-action','status':'applied'}
        try:
            job=runtime.enqueue('probe',{},'receipt');result=runtime.run_now(job['id'])
            self.assertEqual(result['status'],'succeeded');self.assertTrue(result['result']['reconciled'])
            runtime.run_now(job['id']);self.assertEqual(runtime.handler.call_count,1)
            self.observations={'reconciled_status':'applied','replayed_handler_calls':0,'job_status':result['status']}
        finally:runtime.close()
    def test_actual_tool_timeout_preserves_success_and_runs_next_tool(self):
        import asyncio
        called=[]
        class Session:
            async def initialize(self):pass
            async def list_tools(self):return SimpleNamespace(tools=[SimpleNamespace(name=n) for n in ('weather','restaurants','ingredients')])
            async def call_tool(self,name,arguments):
                called.append(name)
                if name=='restaurants':await asyncio.sleep(1)
                return SimpleNamespace(isError=False,content=[SimpleNamespace(type='text',text='{"status":"ok"}')])
        @asynccontextmanager
        async def stdio(_params):yield None,None
        @asynccontextmanager
        async def session(*_args):yield Session()
        with scope('task',2),patch.object(mcp_client,'settings',replace(mcp_client.settings,tool_timeout_seconds=0.03)), \
                patch.object(mcp_client,'stdio_client',stdio),patch.object(mcp_client,'ClientSession',session):
            results=mcp_client.call_tools([{'name':n,'arguments':{}} for n in ('weather','restaurants','ingredients')])
        self.assertEqual([r['status'] for r in results],['ok','unavailable','ok'])
        self.assertEqual(called,['weather','restaurants','ingredients'])
        self.observations={'statuses':[r['status'] for r in results],'failed_tool_code':results[1]['code'],'next_tool_executed':True}

    def test_weather_unknown_produces_indoor_candidate_without_route_invention(self):
        class OfflineLivePlanner(DemoRunner):mode='live'
        service=self.service()
        external=Mock(side_effect=lambda requests:[{'tool':r['name'],'status':'unavailable','data':{}} for r in requests])
        service.graphs['live']=build_graph(OfflineLivePlanner(),service.saver,service.memory,external_caller=external)
        try:
            result=service.generate('live','安排户外步行计划，每周三次，每次20分钟，20:00开始。',
                                    use_external=True,location={'latitude':39.9,'longitude':116.4,'accuracy_m':100},timezone_offset=-480)
            self.assertEqual(result['status'],'waiting_confirmation')
            rows=[r for r in result['state']['proposal']['daily_schedule'] if r['kind']=='exercise']
            self.assertTrue(rows);self.assertTrue(all(r['route_status']=='indoor' and r['candidate_id'] is None for r in rows))
            self.assertTrue(all(r['weather_assessment']['status']=='unknown' for r in rows))
            self.assertIsNone(service.store.active_plan());external.assert_called()
            self.observations={'sessions':len(rows),'weather_state':'unknown','route_status':'indoor','confirmation_required':True}
        finally:service.close()

    def test_event_coordinator_failure_uses_validated_program_candidate_with_confirmation(self):
        from app.personal.agent import HealthPersonalAgent
        from evals.tracing import fixed_clock
        class FailedCoordinator(DemoRunner):
            def run(self,role,*args,**kwargs):
                if role=='coordinator':raise deepseek.ModelCallError('injected')
                return super().run(role,*args,**kwargs)
        service=self.service();agent=HealthPersonalAgent(service,start_worker=False);service.personal=agent
        try:
            with fixed_clock('2026-11-16T06:00:00+08:00'):
                seed=service.generate('demo',self.request,timezone_offset=-480);service.decide(seed['id'],True);agent.sync_state()
                before=service.store.active_plan();activity=next(r for r in before['body']['daily_schedule'] if r['kind']=='exercise')
                start=datetime.fromisoformat(activity['start_at'])
                agent._runner=lambda _mode:FailedCoordinator()
                event={'external_id':'coordinator-fault','title':'会议','start_at':start.isoformat(),'end_at':(start+timedelta(hours=1)).isoformat()}
                job=agent.ingest(event,mode='demo')['job'];completed=agent.runtime.run_now(job['id'])
                self.assertEqual(completed['status'],'succeeded')
                action=agent.actions()[0];self.assertEqual(action['status'],'pending')
                self.assertTrue(action['body']['degraded']);self.assertFalse(action['body']['unresolved'])
                self.assertEqual(service.store.active_plan()['version'],before['version'])
                self.assertEqual(agent.decide(action['id'],True)['status'],'applied')
                self.observations={'degraded':True,'program_constraints_passed':True,'confirmation_required':True,'applied_after_confirmation':True}
        finally:agent.close();service.close()

    def test_cancelling_generation_prevents_confirming_its_pending_candidate(self):
        from app.personal.agent import HealthPersonalAgent
        from evals.tracing import fixed_clock
        service=self.service();agent=HealthPersonalAgent(service,start_worker=False);service.personal=agent
        try:
            with fixed_clock('2026-11-16T06:00:00+08:00'):
                seed=service.generate('demo',self.request,timezone_offset=-480);service.decide(seed['id'],True);agent.sync_state()
                before=service.store.active_plan();activity=next(r for r in before['body']['daily_schedule'] if r['kind']=='exercise')
                start=datetime.fromisoformat(activity['start_at'])
                job=agent.ingest({'external_id':'cancelled-candidate','title':'会议','start_at':start.isoformat(),
                                 'end_at':(start+timedelta(hours=1)).isoformat()},mode='demo')['job']
                agent.runtime.run_now(job['id']);action=agent.actions()[0]
                with service.store.connection() as db:db.execute("UPDATE personal_jobs SET status='cancelled',cancel_requested=1 WHERE id=?",(job['id'],))
                with self.assertRaises(ValueError):agent.decide(action['id'],True)
                self.assertEqual(service.store.active_plan()['version'],before['version'])
                self.observations={'cancelled_candidate_blocked':True,'active_version_unchanged':True}
        finally:agent.close();service.close()
    def test_mcp_later_failure_preserves_earlier_success(self):
        from evals.probe_fault_boundaries import mcp_partial_failure
        result=mcp_partial_failure()
        self.assertTrue(result['first_success_preserved'])
        self.assertEqual(result['returned_statuses'],['ok','unavailable'])
        self.observations=result

    def test_weather_primary_failure_uses_backup_and_both_failed_remain_unknown(self):
        from evals.probe_fault_boundaries import weather_failures
        primary,both=weather_failures()
        self.assertTrue(primary['fallback_used']);self.assertEqual(primary['secondary_attempts'],1)
        self.assertEqual(both['business_weather_state'],'unknown');self.assertEqual(both['forecast'],[])
        self.observations={'primary_failure':primary,'both_failed':both}

    def test_required_domain_failure_keeps_other_drafts_but_blocks_confirmation(self):
        class FailedActivity(DemoRunner):
            def run(self,role,*args,**kwargs):
                if role=='activity':raise deepseek.ModelCallError('injected')
                return super().run(role,*args,**kwargs)
        service=self.service(FailedActivity())
        try:
            result=service.generate('demo',self.request,timezone_offset=-480)
            self.assertEqual(result['status'],'needs_manual_revision')
            self.assertEqual(result['state']['role_failures'][0]['role'],'activity')
            self.assertTrue(result['state']['diet']['suggestions']);self.assertTrue(result['state']['sleep']['suggestions'])
            self.assertIsNone(service.store.active_plan())
            with self.assertRaises(Conflict):service.decide(result['id'],True)
            self.observations={'task_status':result['status'],'diet_draft_preserved':True,'sleep_draft_preserved':True,'committed':False}
        finally:service.close()

    def test_optional_review_failure_still_yields_explicit_degraded_candidate(self):
        class FailedReview(DemoRunner):
            def run(self,role,*args,**kwargs):
                if role=='review':raise deepseek.ModelCallError('injected')
                return super().run(role,*args,**kwargs)
        service=self.service(FailedReview())
        try:
            result=service.generate('demo',self.request+'生成完整计划。',timezone_offset=-480)
            self.assertEqual(result['status'],'waiting_confirmation');self.assertTrue(result['state']['degraded'])
            self.assertIn('辅助复盘未完成',result['state']['proposal']['rationale'])
            self.assertIsNone(service.store.active_plan())
            self.observations={'task_status':result['status'],'degraded':True,'confirmation_still_required':True}
        finally:service.close()

    def test_explicit_review_failure_cannot_be_reported_as_completed_review(self):
        class FailedReview(DemoRunner):
            def run(self,role,*args,**kwargs):
                if role=='review':raise deepseek.ModelCallError('injected')
                return super().run(role,*args,**kwargs)
        service=self.service(FailedReview())
        try:
            result=service.generate('demo','复盘最近一周的执行情况',timezone_offset=-480)
            self.assertEqual(result['status'],'needs_manual_revision')
            self.observations={'requested_review_completed':False,'status':result['status']}
        finally:service.close()

    def test_node_timeout_blocks_only_required_domain_without_expiring_whole_task(self):
        release=threading.Event()
        class SlowActivity(DemoRunner):
            def run(self,role,*args,**kwargs):
                if role=='activity':release.wait(2)
                return super().run(role,*args,**kwargs)
        service=self.service(SlowActivity())
        from app.multi_agent import execution as node_execution
        try:
            with scope('task',3),patch.object(node_execution,'settings',replace(node_execution.settings,role_timeout_seconds=0.08)):
                result=service.generate('demo',self.request,timezone_offset=-480)
                execution.check()
            self.assertEqual(result['status'],'needs_manual_revision')
            self.assertEqual(result['state']['role_failures'][0]['layer'],'node:activity')
            self.assertTrue(result['state']['diet']['suggestions'])
            self.observations={'origin':'node:activity','parent_alive':True,'diet_preserved':True,'status':result['status']}
        finally:release.set();service.close()

    def test_stale_and_duplicate_confirmation_remain_transactionally_safe(self):
        from evals.probe_fault_boundaries import commit_failures
        from evals.tracing import fixed_clock
        with fixed_clock('2026-11-16T06:00:00+08:00'):result=commit_failures(self.root/'confirm')
        self.assertTrue(result['stale_candidate_blocked']);self.assertEqual(result['plan_versions_after_duplicate_confirmation'],1)
        self.observations=result


class Phase4CircuitTests(FaultCase):
    def test_healthy_parallel_routes_fit_dependency_capacity_without_losing_candidates(self):
        from app.integrations import providers
        from urllib.parse import urlparse,parse_qs
        lock=threading.Lock();active=0;peak=0;routes=0
        def transport(request,**_kwargs):
            nonlocal active,peak,routes
            path=urlparse(request.full_url).path;query=parse_qs(urlparse(request.full_url).query)
            with lock:active+=1;peak=max(peak,active)
            try:
                time.sleep(0.1)
                if path.endswith('coordinate/convert'):body={'status':'1','locations':'116.4,39.9'}
                elif path.endswith('place/around'):
                    category=query['keywords'][0]
                    body={'status':'1','pois':[{'id':category+str(n),'name':category+str(n),'location':'116.4,39.9'} for n in range(2)]}
                elif path.endswith('direction/walking'):
                    with lock:routes+=1
                    body={'status':'1','route':{'paths':[{'distance':'100','duration':'60','steps':[]}]}}
                else:raise AssertionError('unexpected fixture endpoint')
                return io.BytesIO(json.dumps(body).encode())
            finally:
                with lock:active-=1
        with scope('task',5),patch.object(providers,'settings',replace(providers.settings,amap_api_key='offline-key')), \
                patch.object(providers,'urlopen',side_effect=transport):
            result=providers.restaurants(latitude=39.9,longitude=116.4,categories=['chinese','light','noodles'])
        candidates=result['data']['candidates']
        self.assertEqual(len(candidates),6)
        self.assertTrue(all(c['route']['status']=='ok' and c['return_route']['status']=='ok' for c in candidates))
        self.assertEqual(routes,12);self.assertLessEqual(peak,2)
        self.observations={'retained_candidates':6,'successful_route_requests':routes,'peak_http_concurrency':peak}
    def test_inflight_success_does_not_erase_new_rate_limit_pause(self):
        permit=self.store.admit('quota',self.clock())
        self.store.failure('quota',DependencyFailure('RATE_LIMITED',retry_after=5),self.clock(),permit)
        self.store.success('quota',permit,self.clock())
        with self.assertRaises(DependencyFailure) as caught:self.store.admit('quota',self.clock())
        self.assertEqual(caught.exception.code,'RATE_LIMITED')
        self.clock.advance(6);self.store.admit('quota',self.clock())
        self.observations={'inflight_success_preserves_throttle':True,'recovered_after_retry_after':True}
    def test_success_from_old_circuit_generation_cannot_close_new_open_circuit(self):
        permit=self.store.admit('generation',self.clock())
        error=DependencyFailure('DEPENDENCY_CONNECTION',count_for_circuit=True)
        for _ in range(3):self.store.failure('generation',error,self.clock(),permit)
        opened=self.health('generation')[1]
        self.store.success('generation',permit)
        self.assertEqual(self.health('generation')[1],opened)
        self.observations={'old_success_ignored':True,'circuit_still_open':True}
    def test_continuous_dependency_failure_opens_then_recovers_via_probe(self):
        bad=Mock(side_effect=TimeoutError('injected'))
        for _ in range(3):
            with self.assertRaises(DependencyFailure):self.control.call('primary',bad,attempts=1,isolate=False)
        with self.assertRaises(DependencyFailure) as caught:self.control.call('primary',bad,attempts=1,isolate=False)
        self.assertEqual(caught.exception.code,'CIRCUIT_OPEN');self.assertEqual(bad.call_count,3)
        self.clock.advance(31)
        self.assertEqual(self.control.call('primary',lambda:{'recovered':True},isolate=False),{'recovered':True})
        self.assertEqual(self.health('primary'),(0,0,0,0))
        self.observations={'dependency_failures':3,'blocked_without_transport':True,'half_open_recovered':True}

    def test_unrelated_dependency_remains_available(self):
        for _ in range(3):
            with self.assertRaises(DependencyFailure):self.control.call('weather',Mock(side_effect=TimeoutError()),attempts=1,isolate=False)
        self.assertEqual(self.control.call('model',lambda:{'ok':True},isolate=False),{'ok':True})
        self.observations={'weather_open':True,'model_available':True}

    def test_circuit_state_and_single_probe_are_shared_across_store_instances(self):
        for _ in range(3):
            with self.assertRaises(DependencyFailure):self.control.call('shared',Mock(side_effect=TimeoutError()),attempts=1,isolate=False)
        second=CircuitStore(self.store.path)
        with self.assertRaises(DependencyFailure):second.admit('shared',self.clock())
        self.clock.advance(31);self.store.admit('shared',self.clock())
        with self.assertRaises(DependencyFailure):second.admit('shared',self.clock())
        self.store.success('shared');second.admit('shared',self.clock())
        self.observations={'state_shared':True,'concurrent_probe_rejected':True,'recovered':True}

    def test_rate_limit_throttles_same_dependency_without_counting_provider_outage(self):
        error=HTTPError('https://example.invalid',429,'injected',{'Retry-After':'3'},None)
        with self.assertRaises(DependencyFailure):self.control.call('limited',Mock(side_effect=error),attempts=1,isolate=False)
        call=Mock(return_value={})
        with self.assertRaises(DependencyFailure) as caught:self.control.call('limited',call,isolate=False)
        call.assert_not_called();self.assertEqual(caught.exception.code,'RATE_LIMITED');self.assertEqual(self.health('limited')[0],0)
        self.clock.advance(4);self.control.call('limited',call,isolate=False);call.assert_called_once()
        self.observations={'throttle_respected':True,'outage_failures':0,'recovered_after_wait':True}

    def test_timed_out_work_retains_bulkhead_slot_until_actual_completion(self):
        entered=threading.Event();release=threading.Event();finished=threading.Event()
        def hung():
            entered.set();release.wait(2);finished.set();return 'late'
        key='bulkhead-'+self.root.name
        try:
            with self.assertRaises(ExecutionStopped):
                with scope('attempt',0.05):bounded_call(key,hung,limit=1)
            self.assertTrue(entered.is_set())
            second=Mock(return_value='ok')
            with self.assertRaises(DependencyFailure) as caught:bounded_call(key,second,limit=1)
            self.assertEqual(caught.exception.code,'BULKHEAD_FULL');second.assert_not_called()
            release.set();self.assertTrue(finished.wait(1))
            # completion callback释放槽位；通过短有界等待观察，不创建排队任务。
            until=time.monotonic()+1
            while True:
                try:self.assertEqual(bounded_call(key,second,limit=1),'ok');break
                except DependencyFailure:
                    if time.monotonic()>=until:raise
                    time.sleep(0.005)
            self.observations={'late_slot_retained':True,'overload_fast_rejected':True,'slot_recovered':True}
        finally:release.set();finished.wait(1)


if __name__=='__main__':unittest.main()
