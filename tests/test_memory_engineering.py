"""模型有界排队和按实际目录暴露工具的回归，不调用外网。"""
from concurrent.futures import ThreadPoolExecutor
import threading
import time
import unittest
from pathlib import Path
from tempfile import TemporaryDirectory
from uuid import uuid4

from app.execution import bounded_call,scope,ExecutionStopped
from app.resilience import DependencyFailure
from app.errors import ToolArgumentError


class QueueTests(unittest.TestCase):
    def test_controller_automatically_queues_model_branches(self):
        from app.resilience import Controller,CircuitStore
        with TemporaryDirectory() as temp:
            controller=Controller(CircuitStore(Path(temp)/'circuits.sqlite3'))
            key='model:concurrent-'+uuid4().hex;lock=threading.Lock();active=0;maximum=0;meter=[]
            def request():
                nonlocal active,maximum
                with lock:active+=1;maximum=max(maximum,active)
                time.sleep(0.06)
                with lock:active-=1
                return 'ok'
            with ThreadPoolExecutor(max_workers=3) as pool:
                results=[pool.submit(controller.call,key,request,meter=lambda:meter.append(1)) for _ in range(3)]
                self.assertEqual([f.result() for f in results],['ok']*3)
            self.assertEqual(maximum,2);self.assertEqual(len(meter),3)
            with controller.store.connection() as db:self.assertEqual(db.execute('SELECT failures FROM circuits').fetchone()[0],0)

    def test_three_branches_share_two_actual_slots(self):
        key='queued-'+uuid4().hex; lock=threading.Lock(); live=0; maximum=0
        def work():
            nonlocal live,maximum
            with lock:live+=1; maximum=max(maximum,live)
            time.sleep(0.06)
            with lock:live-=1
            return 'ok'
        with ThreadPoolExecutor(max_workers=3) as pool:
            futures=[pool.submit(bounded_call,key,work,limit=2,wait_seconds=1,max_waiters=2) for _ in range(3)]
            self.assertEqual([f.result() for f in futures],['ok']*3)
        self.assertEqual(maximum,2)

    def test_queue_is_bounded_and_does_not_execute_rejected_work(self):
        key='queue-cap-'+uuid4().hex; entered=threading.Event(); release=threading.Event(); waiting=threading.Event()
        def occupied():entered.set(); release.wait(2)
        def queued():
            waiting.set()
            return bounded_call(key,lambda:'queued',limit=1,wait_seconds=1,max_waiters=1)
        with ThreadPoolExecutor(max_workers=2) as pool:
            first=pool.submit(bounded_call,key,occupied,limit=1)
            self.assertTrue(entered.wait(1)); second=pool.submit(queued); self.assertTrue(waiting.wait(1))
            # 观察实际队列槽，不靠固定睡眠猜测已入队。
            from app.execution import _QUEUES
            deadline=time.monotonic()+1
            while _QUEUES.get(((key,1),1)) is None or _QUEUES[((key,1),1)]._value:
                if time.monotonic()>deadline:self.fail('未进入有界队列')
                time.sleep(0.002)
            try:
                with self.assertRaises(DependencyFailure):bounded_call(key,lambda:self.fail('不应执行'),limit=1,wait_seconds=1,max_waiters=1)
            finally:release.set()
            first.result(); self.assertEqual(second.result(),'queued')

    def test_parent_deadline_cancels_wait_without_late_side_effect(self):
        key='queue-cancel-'+uuid4().hex; entered=threading.Event(); release=threading.Event(); executed=[]
        with ThreadPoolExecutor(max_workers=1) as pool:
            future=pool.submit(bounded_call,key,lambda:(entered.set(),release.wait(2)),limit=1)
            self.assertTrue(entered.wait(1))
            try:
                with self.assertRaises(ExecutionStopped):
                    with scope('task',0.04):bounded_call(key,lambda:executed.append(True),limit=1,wait_seconds=1,max_waiters=1)
            finally:release.set(); future.result()
        self.assertEqual(executed,[])


class DirectoryTests(unittest.TestCase):
    def setUp(self):
        import test_dreaming
        self.fixture=test_dreaming.DreamingTests(); self.fixture.setUp()
        self.addCleanup(self.fixture.tearDown)

    def test_empty_directory_has_no_tool(self):
        context,bindings=self.fixture.wiki.prepare('activity',{'user_message':'临时会议'})
        self.assertNotIn('read_scenario_wiki',bindings)
        self.assertEqual(context['wiki_allowed_strategy_ids'],[])

    def test_schema_and_executor_share_exact_role_directory(self):
        self.fixture.case(); self.fixture.build()
        _,bindings=self.fixture.wiki.prepare('activity',{'user_message':'临时会议'})
        binding=bindings['read_scenario_wiki']; prop=binding.spec('read_scenario_wiki')['function']['parameters']['properties']['page_id']
        self.assertEqual(set(prop.get('enum',[prop.get('const')])),{'meeting.activity'})
        for args in ({'page_id':'meeting.diet'},{'page_id':'../private'},{'page_id':'meeting.activity','version':'arbitrary'}):
            with self.assertRaises(ToolArgumentError):binding.call(args)
        self.assertEqual(binding.call({'page_id':'meeting.activity'})['status'],'ok')

    def test_stale_directory_has_no_tool(self):
        self.fixture.case(); self.fixture.build()
        self.fixture.service.store.save_profile({**self.fixture.profile,'minutes_per_session':10})
        _,bindings=self.fixture.wiki.prepare('activity',{'user_message':'临时会议'})
        self.assertEqual(bindings,{})

    def test_rest_day_ignores_negated_and_other_day_meetings(self):
        from app.personal.scenario_wiki import match_scenes
        context={'user_message':'当天是休息日，没有会议或加班。',
                 'intent_plan':{'target_date':'2026-11-21'},
                 'life_events':[{'kind':'meeting','status':'confirmed','start_at':'2026-11-20T17:00:00+08:00'}]}
        self.assertEqual(match_scenes(context),['routine'])
        self.assertEqual(match_scenes({**context,'user_message':'没有会议，但今天需要加班。'}),['meeting'])
        context['life_events'][0]['start_at']='2026-11-21T17:00:00+08:00'
        self.assertIn('meeting',match_scenes(context))

    def test_single_day_dinner_binds_date_and_exact_time_without_overwrite(self):
        from datetime import date, timedelta
        from app.multi_agent.graph import build_graph
        from app.multi_agent.runners.demo import DemoRunner
        from app.multi_agent.state import IntentPlan

        class DinnerRunner(DemoRunner):
            def run(self, role, context, output_type, **kwargs):
                if role == 'router':
                    return IntentPlan(intent='plan', sections=['diet'], dining_mode='home', reason='晚餐').model_dump()
                result = super().run(role, context, output_type, **kwargs)
                if role == 'diet':
                    result['meal_choices'] = [{'template_id': template['id'], 'weekday': wrong_weekday,
                                               'meal': 'dinner', 'servings': 1} for template in templates]
                return result

        service=self.fixture.service
        target=date.today()+timedelta(days=3)
        wrong_weekday=(target.weekday()+1)%7
        templates=[self.fixture.agent.save_meal_template({'name':name,'items':[{'name':name,'grams':200,
            'kcal_per_100g':90,'source_label':'测试标签'}]}) for name in ('豆腐饭','番茄面')]
        service.graphs['demo']=build_graph(DinnerRunner(),service.saver,service.memory,meal_templates_provider=lambda:templates)
        run=service.generate('demo',f'请只规划{target.isoformat()}当天19:00晚餐，不需要运动计划。')
        self.assertEqual(run['status'],'waiting_confirmation')
        scheduled=[m for m in run['state']['proposal']['meal_schedule'] if m.get('template_id')]
        self.assertEqual([(m['date'],m['start_at'][11:16],m['template_id']) for m in scheduled],
                         [(target.isoformat(),'19:00',templates[0]['id'])])

    def test_single_day_venue_keeps_first_primary_on_target_date(self):
        from app.multi_agent.schedule import make_schedule
        target = '2026-11-21'
        routes = {'status':'ok','duration_seconds':60,'distance_m':80}
        candidates = [{'id':name,'name':name,'route':routes,'return_route':routes} for name in ('first','second')]
        forecast = {'time':target,'weather_code':0,'precipitation_probability_max':0,
                    'temperature_2m_max':20,'temperature_2m_min':15}
        state = {'local_now':'2026-11-18T08:00:00+08:00','intent_plan':{
            'single_day':True,'target_date':target,'available_weekdays':[0],'preferred_time':'19:00'},
            'activity':{'venue_choices':[{'weekday':6,'candidate_id':name} for name in ('first','second')]},
            'external_evidence':[{'tool':'outing','data':{'candidates':candidates}},
                {'tool':'weather','status':'ok','data':{'forecast':[forecast]}}]}
        plan=make_schedule({'activity_days':1,'minutes_per_session':30},state)
        exercise = [day for day in plan['daily_schedule'] if day['kind']=='exercise']
        self.assertEqual([(day['start_at'][:16],day['candidate_id']) for day in exercise],[(target+'T19:00','first')])

    def test_model_cannot_forge_program_conflict_flags(self):
        from app.multi_agent.runners.demo import DemoRunner
        from app.multi_agent.graph import build_graph
        class Forged(DemoRunner):
            def run(self,role,context,output_type,**kwargs):
                result=super().run(role,context,output_type,**kwargs)
                if role=='activity':result['days']=context['profile']['available_activity_days']
                if role=='coordinator':result['schedule_conflicts']=['候选还未确认，模型称为硬冲突']
                return result
        service=self.fixture.service
        service.graphs['demo']=build_graph(Forged(),service.saver,service.memory)
        run=service.generate('demo','明天19:00在家室内活动，每次20分钟，制定运动计划。')
        self.assertEqual(run['status'],'waiting_confirmation')
        self.assertEqual(run['state']['proposal']['schedule_conflicts'],[])

    def test_explicit_diet_only_does_not_grow_activity_branch(self):
        from app.multi_agent.routing import normalize_intent
        from app.multi_agent.state import IntentPlan,TemporaryConstraints
        request='只规划晚餐，不需要运动计划。'
        plan=IntentPlan(intent='plan',sections=['diet'],reason='只规划饮食',temporary=TemporaryConstraints(activity_constraints=['不需要运动计划']))
        normalized=normalize_intent(plan.model_dump(),{'user_message':request})
        self.assertEqual(normalized['sections'],['diet']);self.assertEqual(normalized['intent'],'plan')

    def test_domain_tools_have_domain_specific_parameter_enums(self):
        from app.personal.capabilities import PersonalReadAccess
        from app.multi_agent.tools import assemble_role_tools
        personal=PersonalReadAccess(self.fixture.agent.continuity,role='activity').bindings()
        with self.assertRaises(ToolArgumentError):personal['read_personal_tasks'].call({'kind':'meal'})
        memory=self.fixture.service.memory
        tools=assemble_role_tools('activity',{'profile':self.fixture.profile},retrieval=memory.agent_access('activity','2026-11-18',{}))
        with self.assertRaises(ToolArgumentError):tools['query_history'].call({'kind':'records','topic':'diet'})

    def test_analysis_receives_current_location_availability(self):
        from app.multi_agent.runners.demo import DemoRunner
        from app.multi_agent.graph import build_graph
        seen={}
        class Capture(DemoRunner):
            def run(self,role,context,output_type,**kwargs):
                if role=='analysis':seen.update(context)
                result=super().run(role,context,output_type,**kwargs)
                if role=='activity':result['days']=context['profile']['available_activity_days']
                return result
        service=self.fixture.service
        service.graphs['demo']=build_graph(Capture(),service.saver,service.memory)
        service.generate('demo','明天19:00在家室内活动，20分钟的运动计划。',location={'latitude':31.2,'longitude':121.5,'accuracy_m':20})
        self.assertTrue(seen['location_available']);self.assertEqual(seen['location_context']['status'],'available')


if __name__=='__main__':unittest.main()
