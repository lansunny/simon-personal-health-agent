"""分层Live基线：生产Router、同请求适配器的公开工具探针、真实业务链路。"""
from __future__ import annotations

import argparse
from concurrent.futures import ThreadPoolExecutor
from contextlib import contextmanager
from datetime import datetime,timedelta,timezone
import hashlib
import json
from pathlib import Path
import sys
import time
from zoneinfo import ZoneInfo

ROOT=Path(__file__).resolve().parents[1]
sys.path.insert(0,str(ROOT))

from app.config import settings
from app.backend.service import Service,Conflict
from app.personal.agent import HealthPersonalAgent
from app.personal.contracts import PersonalIntent,PersonalChatInput
from app.personal.conversation import chat
from app.personal.capabilities import PersonalReadAccess
from app.multi_agent.context_builder import ContextBuilder
from app.multi_agent.runners.deepseek import DeepSeekRunner
from evals.tracing import ACTIVE,ROLE,Trace,RunBudget,observe_runtime,fixed_clock,EvaluationLimit
from evals.scoring import bfcl_tools,score_bfcl,wilson,unchanged_schedule

CASES=ROOT/'data/evaluation/cases'
REFERENCE='2026-11-16T06:00:00+08:00'


def write_json(path,value):
    path.parent.mkdir(parents=True,exist_ok=True)
    path.write_text(json.dumps(value,ensure_ascii=False,indent=2,default=str),encoding='utf-8')


@contextmanager
def application(directory):
    service=Service(directory)
    def external_disabled(requests):
        trace=ACTIVE.get()
        if trace:trace.emit('external.blocked',tools=[r['name'] for r in requests])
        return [{'tool':r['name'],'status':'disabled','message':'此评测切片未提供外部环境证据。'} for r in requests]
    agent=HealthPersonalAgent(service,start_worker=False,environment_caller=external_disabled)
    service.personal=agent
    profile={'age':25,'height_cm':175,'baseline_weight_kg':70,'baseline_date':'2026-11-16',
             'goal':'build_habits','available_activity_days':3,'minutes_per_session':20,
             'sleep_bedtime':'23:00','sleep_wake_time':'07:00','sleep_target_hours':8,'timezone_name':'Asia/Shanghai',
             'food_preferences':['清淡口味'],'activity_constraints':[],'needs_professional_support':False}
    service.store.save_profile(profile)
    policy=agent.policy();policy.pop('revision',None)
    agent.save_policy({**policy,'agent_mode':'live','model_daily_budget':200,'allow_environment_queries':False})
    try:yield service,agent
    finally:agent.close();service.close()


def router_case(case,directory):
    with application(directory) as (service,agent):
        session=agent.continuity.session(timezone_name='Asia/Shanghai')
        agent.continuity.message(session['id'],'user',case['input'])
        access=PersonalReadAccess(agent.continuity,session['id'],None,role='personal_supervisor')
        environment=agent.environment()
        initial={'profile':agent.store.profile(),'user_message':case['input'],'skill_catalog':access.catalog.list(),
                 'location_context':environment.location_context('2026-11-16'),'local_now':REFERENCE,
                 'recent_messages':[{'role':m['role'],'content':m['content'][:500]} for m in agent.continuity.messages(session['id'],8)]}
        initial,_=ContextBuilder().build('personal_supervisor',initial)
        prediction=agent._runner('live').run('personal_supervisor',initial,PersonalIntent,
                      extra_bindings={**access.bindings(),**environment.bindings('personal_supervisor')})
        return {'passed':prediction['intent']==case['expected']['intent'],'prediction':prediction,
                'expected':case['expected'],'scope':'production_personal_supervisor_component'}


def tool_case(case,directory):
    tools,aliases=bfcl_tools(case['function'])
    question=case['question'][0]
    messages=[{'role':'system','content':'Use the supplied functions when they can fulfill the user request. If no function applies or required information is missing, answer or ask for clarification without inventing arguments.'},*question]
    token=ROLE.set('bfcl_native_probe')
    try:message=DeepSeekRunner().request(messages,tools)
    finally:ROLE.reset(token)
    calls=[];parse_errors=[];schema_errors=[]
    from jsonschema import Draft7Validator
    schemas={tool['function']['name']:tool['function']['parameters'] for tool in tools}
    for call in message.get('tool_calls') or []:
        name=call.get('function',{}).get('name','')
        try:
            arguments=json.loads(call['function']['arguments'])
            if name not in schemas or not Draft7Validator(schemas[name]).is_valid(arguments):schema_errors.append(name)
            calls.append((aliases.get(name,name),arguments))
        except (ValueError,TypeError,KeyError):parse_errors.append(name)
    score=score_bfcl(calls,case['expected'])
    score['passed']=score['passed'] and not parse_errors and not schema_errors
    return {**score,'prediction':message,'parsed_calls':calls,'parse_errors':parse_errors,'schema_errors':schema_errors,
            'expected':case['expected'],'scope':'request_adapter_function_generation_probe_not_system_execution'}


def active(store):
    value=store.active_plan()
    return {'version':value['version'],'body':value['body']} if value else None


def plan_count(store):
    with store.connection() as db:return db.execute('SELECT COUNT(*) FROM plans').fetchone()[0]


def meal_times(plan):
    return sorted((row['logical_id'],row['start_at'],row['end_at']) for row in plan.get('meal_schedule',[]))


def respond(agent,text,session_id=None):
    trace=ACTIVE.get()
    result=chat(agent,PersonalChatInput(message=text,session_id=session_id,mode='live',timezone_name='Asia/Shanghai'))
    if trace:trace.emit('business.chat_result',intent=result.get('intent',{}).get('intent'),
                        run_id=result.get('run',{}).get('id'),job_id=result.get('job',{}).get('id'))
    return result


def e2e_case(case,directory):
    with application(directory) as (service,agent):
        checks={};trace=ACTIVE.get()
        if case['kind']=='clarification':
            before=active(agent.store)
            result=respond(agent,case['input'])
            tasks=agent.continuity.list('task',limit=1000)
            checks={'clarification_requested':result.get('intent',{}).get('intent')=='clarify',
                    'no_task_created':not tasks,'plan_unchanged':active(agent.store)==before,
                    'reply_present':bool(result.get('reply','').strip())}
            return {'passed':all(checks.values()),'checks':checks,'prediction':result,'outcome':'waiting_user' if all(checks.values()) else 'failed'}
        if case['kind']=='planning':
            before=active(agent.store);result=respond(agent,case['input'])
            run=result.get('run',{});proposal=run.get('state',{}).get('proposal') or {}
            exercise=[row for row in proposal.get('daily_schedule',[]) if row.get('kind')=='exercise']
            checks={'routed_to_plan':result.get('intent',{}).get('intent')=='plan',
                    'waiting_confirmation':run.get('status')=='waiting_confirmation','not_committed_before_confirmation':active(agent.store)==before,
                    'requested_days':proposal.get('activity_days')==3,'requested_minutes':proposal.get('minutes_per_session')==20,
                    'schedule_generated':len(exercise)==3,'requested_start_time':bool(exercise) and all(row['start_at'][11:16]=='19:00' for row in exercise)}
            if run.get('status')=='waiting_confirmation':
                accepted=service.decide(run['id'],True)
                count=plan_count(agent.store)
                try:service.decide(run['id'],True)
                except (Conflict,ValueError,RuntimeError):pass
                checks.update(confirmed=accepted['status']=='approved',exactly_once=plan_count(agent.store)==count==1)
            else:checks.update(confirmed=False,exactly_once=False)
            if trace:trace.emit('business.assertions',checks=checks,plan_version=(active(agent.store) or {}).get('version'))
            return {'passed':all(checks.values()),'checks':checks,'prediction':result,'outcome':'completed' if all(checks.values()) else 'failed'}
        # 基础正式计划是显式标注的程序夹具。此后入口、提取、领域协作和协调均使用Live。
        clock=f'{case["hour"]:02d}:{case["minute"]:02d}'
        seeded=service.generate('demo',f'每周三次，开始时间{clock}，在家室内散步，每次20分钟。制定运动、饮食和睡眠计划。',timezone_offset=-480)
        if seeded['status']!='waiting_confirmation':raise RuntimeError('基础计划夹具未生成')
        service.decide(seeded['id'],True);agent.sync_state()
        policy=agent.policy();policy.pop('revision',None)
        agent.save_policy({**policy,'auto_adjust':case['auto_authorized'],'auto_adjust_domains':['activity']})
        before=active(agent.store);count_before=plan_count(agent.store)
        activity=next(row for row in before['body']['daily_schedule'] if row['kind']=='exercise')
        start=datetime.fromisoformat(activity['start_at']);end=start+timedelta(hours=1)
        text=f'{start:%Y-%m-%d} {start:%H:%M}到{end:%H:%M}有临时会议，议题是{case["source_item"].get("agenda","")}。帮我调整原来的室内散步，只调整运动，晚餐和睡眠不要改。'
        if trace:trace.emit('fixture.ready',fixture_mode='demo_seed_only',source_id=case['source_id'],base_plan_version=before['version'],request=text)
        result=respond(agent,text)
        checks['routed_to_event']=result.get('intent',{}).get('intent')=='event'
        job=result.get('job')
        if job:
            completed=agent.runtime.run_now(job['id'])
            if trace:trace.emit('business.job_result',job_id=job['id'],status=completed['status'])
        actions=agent.actions();action=actions[0] if actions else None
        checks['candidate_created']=action is not None
        if not action:return {'passed':False,'checks':checks,'prediction':result,'outcome':'failed'}
        body=action['body'];candidate=body.get('candidate') or {}
        roles={row['role'] for row in body.get('role_results',[])}
        changes=body.get('changes',[])
        checks.update(only_activity_agent=roles=={'activity'},no_unresolved=not body.get('unresolved'),
                      has_activity_change=bool(changes) and {row['domain'] for row in changes}=={'activity'},
                      meals_unchanged=meal_times(candidate)==meal_times(before['body']),
                      sleep_unchanged=unchanged_schedule(before['body'].get('sleep_schedule',[]),candidate.get('sleep_schedule',[])))
        candidate_activity=next((row for row in candidate.get('daily_schedule',[]) if row.get('logical_id')==activity.get('logical_id')),None)
        if candidate_activity:
            shifted=datetime.fromisoformat(candidate_activity['start_at']);shift_end=datetime.fromisoformat(candidate_activity['end_at'])
            checks.update(no_overlap=not (shifted<end+timedelta(minutes=10) and start-timedelta(minutes=10)<shift_end),
                          duration_preserved=(shift_end-shifted).total_seconds()==20*60,
                          shift_bounded=abs((shifted-start).total_seconds())<=120*60)
        else:checks['activity_preserved']=False
        if case['auto_authorized']:
            checks['authorized_commit']=action['status']=='applied'
        else:
            checks['not_committed_before_confirmation']=active(agent.store)==before and action['status']=='pending'
            if action['status']=='pending':agent.decide(action['id'],True)
        after=active(agent.store)
        checks['committed_once']=bool(after) and after['version']==before['version']+1 and plan_count(agent.store)==count_before+1
        try:agent.decide(action['id'],True)
        except (Conflict,ValueError,RuntimeError):pass
        checks['duplicate_confirmation_no_write']=active(agent.store)==after and plan_count(agent.store)==count_before+1
        if trace:trace.emit('business.assertions',checks=checks,action_id=action['id'],before_version=before['version'],after_version=(after or {}).get('version'))
        return {'passed':all(checks.values()),'checks':checks,'prediction':result,'action':action,
                'evaluated_request':text,'fixture':'deterministic_demo_seed_evaluated_steps_live',
                'outcome':'completed' if all(checks.values()) else 'failed'}


def summarize(results):
    suites={}
    for name in ('router','tool_call','e2e'):
        rows=[r for r in results if r['suite']==name]
        errors=sum(not row['passed'] for row in rows)
        suites[name]={'n':len(rows),'passed':len(rows)-errors,'errors':errors,'error_rate':errors/len(rows) if rows else None,
                      'error_rate_wilson_95':wilson(errors,len(rows)),
                      'model_requests':sum(row['model_requests'] for row in rows),
                      'prompt_tokens':sum(row['usage'].get('prompt_tokens',0) for row in rows),
                      'completion_tokens':sum(row['usage'].get('completion_tokens',0) for row in rows),
                      'infrastructure_errors':sum(bool(row.get('exception')) for row in rows)}
    routed=[r for r in results if r['suite']=='router']
    confusion={};f1=[]
    for row in routed:
        truth=row['expected']['intent'];pred=row.get('prediction',{}).get('intent','execution_error')
        confusion.setdefault(truth,{})[pred]=confusion.setdefault(truth,{}).get(pred,0)+1
    for label in sorted(confusion):
        tp=confusion[label].get(label,0)
        fp=sum(values.get(label,0) for truth,values in confusion.items() if truth!=label)
        fn=sum(confusion[label].values())-tp
        f1.append(2*tp/(2*tp+fp+fn) if 2*tp+fp+fn else 0)
    suites['router'].update(confusion_matrix=confusion,macro_f1=sum(f1)/len(f1) if f1 else None)
    tool_rows=[r for r in results if r['suite']=='tool_call']
    suites['tool_call'].update(tool_selection_errors=sum(not r.get('tool_selection_correct',False) for r in tool_rows),
                              argument_or_selection_errors=sum(not r.get('arguments_correct',False) for r in tool_rows))
    by_kind={}
    for row in results:
        if row['suite']=='e2e':
            key=row['kind'];group=by_kind.setdefault(key,{'n':0,'errors':0});group['n']+=1;group['errors']+=not row['passed']
    suites['e2e']['by_kind']=by_kind
    return suites


def main():
    parser=argparse.ArgumentParser(description=__doc__)
    parser.add_argument('--suites',nargs='+',choices=['router','tool_call','e2e'],default=['router','tool_call','e2e'])
    parser.add_argument('--limit',type=int)
    parser.add_argument('--case-ids',nargs='+')
    parser.add_argument('--max-model-requests',type=int,default=180)
    parser.add_argument('--workers',type=int,default=3)
    parser.add_argument('--output',type=Path)
    parser.add_argument('--self-check',action='store_true')
    args=parser.parse_args()
    if args.self_check:
        dataset_manifest=json.loads((CASES/'manifest.json').read_text(encoding='utf-8'))
        for suite,digest in dataset_manifest['files'].items():
            assert hashlib.sha256((CASES/f'{suite}.jsonl').read_bytes()).hexdigest()==digest,'评测样本哈希不匹配'
        assert score_bfcl([('f',{'x':1})],[{'f':{'x':[1]}}])['passed']
        assert not score_bfcl([('f',{'x':2})],[{'f':{'x':[1]}}])['passed']
        assert score_bfcl([],[])['passed']
        assert not score_bfcl([('f',{})],[])['passed']
        assert score_bfcl([('f',{'x':2}),('f',{'x':1})],[{'f':{'x':[1]}},{'f':{'x':[2]}}])['passed']
        window={'logical_id':'sleep:1','start_at':'23:00','end_at':'07:00'}
        assert unchanged_schedule([window],[{**window,'execution_status':'scheduled'}])
        assert not unchanged_schedule([window],[{**window,'start_at':'23:30','execution_status':'scheduled'}])
        assert not unchanged_schedule([{**window,'execution_status':'completed'}],[{**window,'execution_status':'scheduled'}])
        for suite in ('router','tool_call','e2e'):
            for line in (CASES/f'{suite}.jsonl').read_text(encoding='utf-8').splitlines():
                case=json.loads(line)
                if suite=='tool_call':
                    from jsonschema import Draft7Validator
                    tools,_=bfcl_tools(case['function'])
                    for tool in tools:Draft7Validator.check_schema(tool['function']['parameters'])
        print('Deterministic scorer and dataset integrity checks passed. No model calls.');return
    if not settings.deepseek_api_key:raise SystemExit('模型Key未配置；不使用Demo冒充Live评测。')
    output=(args.output or ROOT/'outputs/evaluation'/datetime.now().strftime('%Y%m%d-%H%M%S')).resolve()
    if output.exists():raise SystemExit('评测目录已存在，请使用新目录。')
    if not output.is_relative_to(ROOT/'outputs'):raise SystemExit('评测结果仅写入本项目outputs。')
    output.mkdir(parents=True)
    budget=RunBudget(args.max_model_requests);results=[]
    code_hash=hashlib.sha256()
    for path in sorted((ROOT/'app').rglob('*.py')):code_hash.update(path.relative_to(ROOT).as_posix().encode()+path.read_bytes())
    metadata={'model':settings.deepseek_model,'started_at':datetime.now(timezone.utc).isoformat(),
              'reference_at':REFERENCE,'app_source_sha256':code_hash.hexdigest(),
              'dataset_manifest':json.loads((CASES/'manifest.json').read_text(encoding='utf-8')),
              'raw_manifest':json.loads((ROOT/'data/evaluation/raw/manifest.json').read_text(encoding='utf-8')),
              'max_model_requests':args.max_model_requests,'model_timeout_seconds':settings.model_timeout_seconds,
              'context_budget_units':settings.context_budget_units,'test_inputs_only':True,'production_database_touched':False,
              'prompt_tuned_on_results':False,'model_transport_retry_added':False,'reference_clock_is_fixture':True}
    write_json(output/'metadata.json',metadata)
    def execute(case):
        trace=Trace(case,budget);token=ACTIVE.set(trace);started=time.perf_counter()
        try:
            trace.emit('task.start',suite=case['suite'])
            result={'router':router_case,'tool_call':tool_case,'e2e':e2e_case}[case['suite']](case,output/'databases'/case['id'])
        except Exception as exc:
            result={'passed':False,'exception':type(exc).__name__,'error':str(exc)[:400],'outcome':'failed'}
            trace.emit('task.error',error_type=type(exc).__name__)
        finally:ACTIVE.reset(token)
        model_events=[event for event in trace.events if event['event']=='model.end']
        usage={key:sum((event.get('usage') or {}).get(key,0) for event in model_events) for key in ('prompt_tokens','completion_tokens','total_tokens')}
        record={'case_id':case['id'],'suite':case['suite'],'kind':case.get('kind'),
                'source':{k:case[k] for k in ('dataset','source_index','source_id','source_label','category','adaptation','scoring') if k in case},
                'expected':case.get('expected'),**result,'trace_id':trace.trace_id,'duration_ms':round((time.perf_counter()-started)*1000,3),
                'model_requests':sum(event['event']=='model.start' for event in trace.events),'usage':usage,
                'tool_executions':sum(event['event']=='tool.start' for event in trace.events),
                'tool_execution_errors':sum(event['event']=='tool.error' for event in trace.events),
                'output_schema_errors':sum(event['event']=='output.schema_error' for event in trace.events)}
        trace.emit('task.end',passed=record['passed'],outcome=record.get('outcome','completed' if record['passed'] else 'failed'))
        write_json(output/'cases'/f'{case["id"]}.json',record)
        tracefile=output/'traces'/f'{trace.trace_id}.jsonl';tracefile.parent.mkdir(exist_ok=True)
        tracefile.write_text(''.join(json.dumps(event,ensure_ascii=False,default=str)+'\n' for event in trace.events),encoding='utf-8')
        print(json.dumps({'case':case['id'],'suite':case['suite'],'passed':record['passed'],'requests':record['model_requests'],'error':record.get('exception')},ensure_ascii=False),flush=True)
        return record
    with observe_runtime(),fixed_clock(REFERENCE):
        for suite in args.suites:
            cases=[json.loads(line) for line in (CASES/f'{suite}.jsonl').read_text(encoding='utf-8').splitlines()]
            if args.case_ids:cases=[case for case in cases if case['id'] in args.case_ids]
            if args.limit:cases=cases[:args.limit]
            if suite=='e2e':results.extend(execute(case) for case in cases)
            else:
                with ThreadPoolExecutor(max_workers=max(1,min(args.workers,4))) as pool:results.extend(pool.map(execute,cases))
            write_json(output/'summary.json',{'suites':summarize(results),'actual_model_requests':budget.used,'planned_suites':args.suites})
    summary={'suites':summarize(results),'actual_model_requests':budget.used,'planned_suites':args.suites}
    write_json(output/'summary.json',summary)
    print('RESULT_DIRECTORY',output,flush=True)
    print(json.dumps(summary,ensure_ascii=False),flush=True)


if __name__=='__main__':main()
