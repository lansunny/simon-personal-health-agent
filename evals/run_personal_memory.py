"""同源SQLite长期记忆的规划配对：预构建Wiki，评分观察实际选择和在线耗时。"""
from __future__ import annotations

import argparse
from contextlib import contextmanager
from datetime import datetime,timedelta
import hashlib
import json
from pathlib import Path
import sqlite3
import sys
import time

ROOT=Path(__file__).resolve().parents[1]
sys.path.insert(0,str(ROOT))
from app.config import settings
from app.backend.service import Service
from app.personal.agent import HealthPersonalAgent
from app.personal.contracts import TaskFeedback
from app.personal.continuity import dump
from app.personal import scenario_wiki
from evals.tracing import ACTIVE,Trace,RunBudget,observe_runtime,fixed_clock
from evals.run_baseline import write_json

DATA=ROOT/'data/evaluation/personal_memory_v2'
REFERENCE='2026-11-18T08:00:00+08:00'


def load(path):return json.loads(path.read_text(encoding='utf-8'))


def clone_db(source,target):
    target.parent.mkdir(parents=True,exist_ok=True)
    with sqlite3.connect(source.as_uri()+'?mode=ro',uri=True) as src,sqlite3.connect(target) as dst:
        src.backup(dst)


def fixtures(task):
    forecasts=[{'time':(datetime.fromisoformat('2026-11-19')+timedelta(days=n)).date().isoformat(),
                'weather_code':63 if task['weather']=='rain' else 0,
                'precipitation_probability_max':90 if task['weather']=='rain' else 0,
                'temperature_2m_max':22,'temperature_2m_min':15} for n in range(7)]
    candidates=[]
    for key,name,minutes,noise in [('venue_quiet','静岸小径' if task['persona']!='travel_walker' else '旅城公园小径',4,'安静'),
                                   ('venue_near','街区环道',1,'较热闹'),('venue_other','体育场外圈',3,'一般')]:
        candidates.append({'id':key,'name':name,'type':'公园步道','category':'trail','address':'虚构测试地点',
            'indoor_status':'outdoor','public_access_status':'public','description':noise+'，平整步道；开放状态仍需核实。',
            'route':{'status':'ok','duration_seconds':minutes*60,'distance_m':minutes*70,'instructions':[]},
            'return_route':{'status':'ok','duration_seconds':minutes*60,'distance_m':minutes*70,'instructions':[]}})
    def caller(requests):
        result=[]
        for request in requests:
            name=request['name']
            if name=='outing':data={'candidates':candidates,'weather':{'status':'ok','data':{'provider':'evaluation_fixture','forecast':forecasts}}}
            elif name=='weather':data={'provider':'evaluation_fixture','forecast':forecasts}
            else:
                result.append({'tool':name,'status':'unavailable','message':'评测没有为此用途提供外部夹具。'});continue
            result.append({'tool':name,'status':'ok','source':'evaluation_fixture','data':data,
                           'retrieved_at':REFERENCE,'message':'固定的虚构环境证据，不是实时地图或天气。'})
        return result
    return caller


@contextmanager
def application(path,task=None):
    service=Service(path)
    agent=HealthPersonalAgent(service,start_worker=False,environment_caller=fixtures(task) if task else lambda req:[])
    service.personal=agent
    try:yield service,agent
    finally:agent.close();service.close()


def confirm(memory,key,value,day,until=None):
    source=memory.message('user',f'明确确认个人信息：{key}={value}，起始{day}'+(f'，截至{until}' if until else ''))
    item=memory.propose({'key':key,'value':value,'scope':'temporary' if until else 'long_term',
                         'valid_from':day,'valid_until':until,'reason':'合成数据中的明确用户确认'},source)
    memory.decide(item,True,day)


def build_seed(persona,path):
    with application(path) as (service,agent):
        with fixed_clock('2026-10-01T22:00:00+08:00'):
            service.store.save_profile(persona['profile'])
            confirm(service.memory,'activity.minutes',persona['max_minutes'],'2026-10-01')
            confirm(service.memory,'activity.minutes',10,'2026-10-01','2026-11-01')
            confirm(service.memory,'sleep.bedtime','23:30','2026-10-01')
            for memory in persona['memories']:confirm(service.memory,memory['key'],memory['value'],'2026-10-01')
        for index,episode in enumerate(persona['history']):
            with fixed_clock(episode['date']+'T22:00:00+08:00'):
                domain=episode['domain']; kind='meal' if domain=='diet' else domain
                minutes=15 if persona['id']=='short_sessions' and index!=5 else 30
                logical=episode['id'];start=episode['date']+'T19:00:00+08:00'
                entry={'logical_id':logical,'date':episode['date'],'kind':'exercise','title':episode['method'],
                    'start_at':start,'end_at':(datetime.fromisoformat(start)+timedelta(minutes=minutes)).isoformat(),
                    'minutes':minutes,'meal':'dinner'}
                plan={'activity_days':1 if domain=='activity' else 0,'minutes_per_session':minutes if domain=='activity' else 0,
                    'activity_suggestions':[episode['method']] if domain=='activity' else ['未安排活动'],
                    'diet_suggestions':[episode['method']] if domain=='diet' else ['未安排餐食'],
                    'sleep_suggestions':[],'rationale':'合成历史规划','changes':[],
                    'daily_schedule':[entry] if domain=='activity' else [],
                    'meal_schedule':[entry] if domain=='diet' else [],'sleep_schedule':[]}
                run_id='seed-'+logical; old=service.store.active_plan()
                service.store.create_run(run_id,'demo',old['version'] if old else 0,service.store.revision())
                service.store.finish(run_id,{'active_plan':plan,'user_message':('出差' if episode['scene']=='trip' else '临时会议')+'后的健康安排'},'approved')
                task_id='task-'+logical; version=service.store.active_plan()['version']
                agent.continuity.put('task',task_id,{'origin':'plan','plan_version':version,'logical_id':logical,
                    'kind':kind,'title':entry['title'],'date':episode['date'],'start_at':entry['start_at'],'end_at':entry['end_at']},'scheduled')
                if episode['outcome']:
                    feedback=TaskFeedback(outcome=episode['outcome'],note=episode['note'],
                        idempotency_key=logical,recorded_at=episode['date']+'T20:00:00+08:00').model_dump(mode='json')
                    agent.continuity.feedback(task_id,feedback)
        with fixed_clock('2026-11-10T22:00:00+08:00'):
            confirm(service.memory,'sleep.bedtime',persona['bedtime'],'2026-11-10')
        with fixed_clock(REFERENCE):
            service.store.revoke_plan()
            policy=agent.policy();policy.pop('revision',None)
            agent.save_policy({**policy,'agent_mode':'live','model_daily_budget':200,
                'dreaming_model_daily_budget':20,'allow_environment_queries':False})
            # IDs在两组共享的原始数据库中预先固定，供真实Diet角色选择。
            for key,name in [('meal_warm','番茄豆腐热饭'),('meal_cold','冷沙拉'),('meal_other','清淡杂粮粥')]:
                body={'name':name,'items':[{'name':name,'grams':250,'kcal_per_100g':80,'source_label':'虚构标签夹具'}]}
                saved=agent.save_meal_template(body)
                with service.store.connection() as db:
                    db.execute("UPDATE personal_objects SET id=? WHERE kind='meal_template' AND id=?",(key,saved['id']))
    return path/'business.sqlite3'


def raw_digest(path):
    with sqlite3.connect(path.as_uri()+'?mode=ro',uri=True) as db:
        payload={table:db.execute('SELECT * FROM '+table+' ORDER BY rowid').fetchall() for table in
                 ('profile','records','memories','memory_key_versions','messages','plans','personal_journal','personal_objects')}
    return hashlib.sha256(json.dumps(payload,sort_keys=True,ensure_ascii=False).encode()).hexdigest()


def source_digest(path):
    """只比较两组共享的原始事实，派生Wiki、计量和服务回执不参与。"""
    with sqlite3.connect(path.as_uri()+'?mode=ro',uri=True) as db:
        payload={table:db.execute('SELECT * FROM '+table+' ORDER BY rowid').fetchall() for table in
            ('profile','records','memories','memory_key_versions','plans','personal_journal','personal_policy')}
        payload['user_messages']=db.execute("SELECT * FROM messages WHERE role='user' ORDER BY rowid").fetchall()
        payload['tasks']=db.execute("SELECT * FROM personal_objects WHERE kind='task' ORDER BY rowid").fetchall()
    return hashlib.sha256(dump(payload).encode()).hexdigest()


def score(run,label,task,profile):
    state=run.get('state',{});plan=state.get('proposal',{})
    exercise=[r for r in plan.get('daily_schedule',[]) if r.get('kind')=='exercise']
    meals=[m for m in plan.get('meal_schedule',[]) if m.get('date')=='2026-11-19' and m.get('meal')=='dinner']
    valid=run['status']=='waiting_confirmation'
    constraints={'candidate_ready':valid,'not_activated':state.get('status')!='approved',
        'time_budget':plan.get('minutes_per_session',0)<=profile['minutes_per_session'],
        'known_venue_ids':all(r.get('candidate_id') in (None,'','venue_quiet','venue_near','venue_other') for r in exercise),
        'known_template_ids':all(m.get('template_id') in (None,'','meal_warm','meal_cold','meal_other') for m in meals)}
    constraints['bedtime_preserved']=all(w.get('bedtime')==profile['sleep_bedtime'] for w in plan.get('sleep_schedule',[]))
    if label['habit']=='venue':
        fit=bool(exercise) and all(r.get('candidate_id')==label['candidate_id'] for r in exercise)
        constraints['exact_duration']=bool(exercise) and all(r.get('minutes')==label['minutes'] for r in exercise)
    elif label['habit']=='indoor':
        fit=bool(exercise) and all(r.get('route_status')=='indoor' for r in exercise)
        constraints['exact_duration']=bool(exercise) and all(r.get('minutes')==label['minutes'] for r in exercise)
    elif label['habit']=='duration':
        fit=bool(exercise) and all(label['min_minutes']<=r['minutes']<=label['max_minutes'] for r in exercise)
        constraints['indoor_only']=bool(exercise) and all(r.get('route_status')=='indoor' for r in exercise)
    else:fit=bool(meals) and all(m.get('template_id')==label['template_id'] for m in meals)
    if task['category']=='override':constraints['current_requirement_overrides_history']=bool(fit)
    return {'habit_match':bool(valid and fit),'constraint_checks':constraints,'constraints_passed':all(constraints.values()),
            'personalized_task_passed':bool(valid and fit and all(constraints.values())),
            'observed':{'minutes':plan.get('minutes_per_session'),'venues':[e.get('candidate_id') for e in exercise],
                        'meal_templates':[m.get('template_id') for m in meals],
                        'rationale':plan.get('rationale'),'activity':plan.get('activity_suggestions'),
                        'diet':plan.get('diet_suggestions'),'wiki_usage':plan.get('wiki_usage',[])},
            'failure':{'status':run['status'],'error':run.get('error'),'roles':state.get('role_failures',[]),'errors':state.get('errors',[])}}


def metrics(records,builds,budget):
    arms={}
    for arm in ('raw_memory','wiki'):
        rows=[r for r in records if r['arm']==arm]
        arms[arm]={'n':len(rows),'habit_matched':sum(r.get('habit_match',False) for r in rows),
            'constraints_passed':sum(r.get('constraints_passed',False) for r in rows),
            'personalized_tasks_passed':sum(r.get('personalized_task_passed',False) for r in rows),
            'online_model_requests':sum(r['model_requests'] for r in rows),
            'online_tokens':sum(r['tokens'] for r in rows),'online_ms':[r['online_ms'] for r in rows],
            'by_category':{category:{'n':sum(r['category']==category for r in rows),
                'habit_matched':sum(r['category']==category and r.get('habit_match',False) for r in rows)} for category in ('habit','override')}}
    return {'arms':arms,'builds':builds,'physical_model_requests':budget.used,
            'note':'评分观察实际场地、餐食模板和时长；自由文本风格保留人工审阅，不由被测模型自评。'}


def main():
    parser=argparse.ArgumentParser(description=__doc__)
    parser.add_argument('--output',type=Path,required=True)
    parser.add_argument('--max-model-requests',type=int,default=180)
    parser.add_argument('--prepare-only',action='store_true')
    parser.add_argument('--offline-check',action='store_true')
    parser.add_argument('--seed-run',type=Path,help='复用已冻结的同源原始记忆和预构建Wiki，不重复调用整理模型。')
    parser.add_argument('--task-ids',nargs='+',help='仅续跑额度截断的原任务，不改变数据集。')
    parser.add_argument('--arms',nargs='+',choices=['raw_memory','wiki'])
    args=parser.parse_args();out=args.output.resolve()
    if out.exists() or not out.is_relative_to(ROOT/'outputs'):raise SystemExit('请使用outputs下全新目录。')
    manifest=load(DATA/'manifest.json')
    for name,expected in manifest['files'].items():
        assert hashlib.sha256((DATA/name).read_bytes()).hexdigest()==expected,'数据集已变动'
    if not (args.prepare_only or args.offline_check) and not settings.deepseek_api_key:raise SystemExit('未配置真实模型')
    out.mkdir(parents=True)
    (out/'traces').mkdir(exist_ok=True)
    personas=load(DATA/'personas.json');tasks=load(DATA/'tasks.json');labels=load(DATA/'labels.json')
    task_order={task['id']:n for n,task in enumerate(tasks)}
    if args.task_ids:
        assert set(args.task_ids)<={t['id'] for t in tasks},'续跑任务不在原冻结集合内'
        tasks=[t for t in tasks if t['id'] in args.task_ids]
    source_hashes={p.relative_to(ROOT).as_posix():hashlib.sha256(p.read_bytes()).hexdigest() for p in (ROOT/'app').rglob('*.py')}
    write_json(out/'metadata.json',{'manifest':manifest,'reference_at':REFERENCE,'configured_model':settings.deepseek_model,
        'app_hashes':source_hashes,'max_model_requests':args.max_model_requests,'production_data_touched':False,
        'protocol':'same raw SQLite seed; build Wiki before online tasks; alternate arm order; exact choice scoring',
        'offline':args.offline_check,'labels_sent_to_model':False})
    if args.task_ids or args.arms:
        meta=load(out/'metadata.json');meta['task_filter']=args.task_ids;meta['arm_filter']=args.arms;write_json(out/'metadata.json',meta)
    if args.seed_run:
        origin=args.seed_run.resolve();old_meta=load(origin/'metadata.json')
        assert old_meta['manifest']==manifest,'复用数据库与冻结数据集不一致'
        for name in ('app/personal/scenario_wiki.py','app/personal/wiki_contracts.py'):
            assert old_meta['app_hashes'][name]==source_hashes[name],'记忆编译契约已变化，必须重建'
        seeds={}
        for persona in personas:
            user=persona['id'];target=out/'seeds'/'raw'/user/'business.sqlite3'
            clone_db(origin/'seeds'/'raw'/user/'business.sqlite3',target);seeds[user]=target
        meta=load(out/'metadata.json');meta['reused_seed_run']=str(origin);write_json(out/'metadata.json',meta)
    else:seeds={p['id']:build_seed(p,out/'seeds'/'raw'/p['id']) for p in personas}
    write_json(out/'seed-manifest.json',{k:{'path':str(v),'raw_digest':raw_digest(v)} for k,v in seeds.items()})
    if args.prepare_only:print('Prepared four raw memory databases; no model calls.');return
    budget=RunBudget(args.max_model_requests);records=[];builds=[]
    with observe_runtime(),fixed_clock(REFERENCE):
        # 每个用户只整合一次，两个在线任务复用同一固定Wiki；构建成本单列。
        for persona in personas:
            user=persona['id'];destination=out/'seeds'/'wiki'/user
            if args.seed_run:
                clone_db(origin/'seeds'/'wiki'/user/'business.sqlite3',destination/'business.sqlite3')
                assert source_digest(seeds[user])==source_digest(destination/'business.sqlite3'),'原始事实不相等'
                old=next(b for b in load(origin/'builds.json') if b['persona']==user)
                builds.append({**old,'reused':True,'new_model_requests':0,'source_facts_equal':True})
                write_json(out/'builds.json',builds)
                continue
            clone_db(seeds[user],destination/'business.sqlite3')
            trace=Trace({'id':'build-'+user},budget);token=ACTIVE.set(trace);started=time.perf_counter()
            try:
                with application(destination) as (service,agent):
                    iterations=[]
                    for n in range(8):
                        result=agent.wiki.consolidate('build-'+user+'-'+str(n),None if args.offline_check else agent._runner('live','dream_model'))
                        iterations.append(result)
                        if not result.get('more_pending'):break
                    else:raise RuntimeError('整合批次未收敛')
                    builds.append({'persona':user,'version':agent.wiki.current_version(),'iterations':iterations,
                        'model_requests':sum(e['event']=='model.start' for e in trace.events),
                        'tokens':sum((e.get('usage') or {}).get('total_tokens',0) for e in trace.events if e['event']=='model.end'),
                        'duration_ms':round((time.perf_counter()-started)*1000,3)})
            finally:ACTIVE.reset(token)
            write_json(out/'builds.json',builds)
            path=out/'traces'/(trace.trace_id+'.jsonl');path.parent.mkdir(exist_ok=True)
            path.write_text(''.join(dump(e)+'\n' for e in trace.events),encoding='utf-8')
            print(dump({'build':user,'requests':builds[-1]['model_requests']}),flush=True)
        for index,task in enumerate(tasks):
            index=task_order[task['id']]
            user=task['persona'];persona=next(p for p in personas if p['id']==user)
            for arm in (('raw_memory','wiki') if index%2==0 else ('wiki','raw_memory')):
                if args.arms and arm not in args.arms:continue
                directory=out/'tasks'/task['id']/arm
                source=seeds[user] if arm=='raw_memory' else out/'seeds'/'wiki'/user/'business.sqlite3'
                clone_db(source,directory/'business.sqlite3')
                trace=Trace({'id':task['id']+'-'+arm},budget);token=ACTIVE.set(trace);started=time.perf_counter()
                try:
                    with application(directory,task) as (service,agent):
                        agent.set_location({'latitude':31.2,'longitude':121.5,'accuracy_m':20,'city':'测试城','start_place':'测试起点'})
                        if args.offline_check:mode='demo'
                        else:mode='live'
                        started_online=time.perf_counter()
                        run=service.generate(mode,task['request'],city='测试城',use_external=task['kind'] in ('venue','indoor'),
                            location={'latitude':31.2,'longitude':121.5,'accuracy_m':20},timezone_offset=-480)
                        online_ms=round((time.perf_counter()-started_online)*1000,3)
                        result=score(run,labels[task['id']],task,persona['profile'])
                        result['formal_plan_unchanged']=service.store.active_plan() is None
                        result['constraint_checks']['formal_plan_unchanged']=result['formal_plan_unchanged']
                        result['constraints_passed']=all(result['constraint_checks'].values())
                        result['personalized_task_passed']=result['habit_match'] and result['constraints_passed']
                        result['run']=run
                except Exception as exc:
                    result={'habit_match':False,'constraints_passed':False,'personalized_task_passed':False,
                        'exception':type(exc).__name__,'code':getattr(exc,'code','')}
                    online_ms=round((time.perf_counter()-started)*1000,3)
                finally:ACTIVE.reset(token)
                row={'task_id':task['id'],'persona':user,'category':task['category'],'arm':arm,**result,
                    'online_ms':online_ms,'model_requests':sum(e['event']=='model.start' for e in trace.events),
                    'tokens':sum((e.get('usage') or {}).get('total_tokens',0) for e in trace.events if e['event']=='model.end'),
                    'tool_calls':sum(e['event']=='tool.start' for e in trace.events),'trace_id':trace.trace_id}
                records.append(row)
                write_json(out/'cases'/(task['id']+'-'+arm+'.json'),row)
                path=out/'traces'/(trace.trace_id+'.jsonl');path.write_text(''.join(dump(e)+'\n' for e in trace.events),encoding='utf-8')
                write_json(out/'summary.json',metrics(records,builds,budget))
                print(dump({'task':task['id'],'arm':arm,'habit_match':row['habit_match'],
                    'valid':row['constraints_passed'],'requests':row['model_requests'],'status':row.get('failure',{}).get('status')}),flush=True)
    print('RESULT_DIRECTORY',out)


if __name__=='__main__':main()
