"""预冻结三组表示消融；适配仅在评测进程生效，不改生产图或业务库。"""
from __future__ import annotations
import argparse
from contextlib import contextmanager
from contextvars import ContextVar
from datetime import datetime, timedelta
import hashlib
import json
from pathlib import Path
import sqlite3
import sys
import threading
import time
from typing import Literal
from unittest.mock import patch

ROOT = Path(__file__).resolve().parents[1]
sys.path.insert(0, str(ROOT))
from pydantic import BaseModel, ConfigDict, Field, create_model
from app.config import settings
from app.backend.service import Service
from app.personal.agent import HealthPersonalAgent
from app.personal.contracts import TaskFeedback
from app.personal.scenario_wiki import ScenarioWiki, ROLE_TOPICS
from app.personal.continuity import dump
from app.multi_agent.context_builder import estimate_units
from app.multi_agent.runners.deepseek import DeepSeekRunner
from app.multi_agent.tools import assemble_role_tools
from evals.run_personal_memory import clone_db, confirm, source_digest
from evals.tracing import ACTIVE, Trace, RunBudget, EvaluationLimit, observe_runtime, fixed_clock
from evals.run_baseline import write_json

DATA = ROOT / 'data/evaluation/memory_ablation_v1'
CONDITION = ContextVar('ablation_condition', default='raw')
MASK = ContextVar('ablation_mask', default=())
ARMS = ('raw', 'linear', 'wiki')


def load(path):return json.loads(Path(path).read_text(encoding='utf-8'))


class Quote(BaseModel):
    model_config = ConfigDict(extra='forbid')
    source_message_id: str = Field(min_length=1, max_length=64)
    quote: str = Field(min_length=2, max_length=160, description='逐字摘录实际收到的用户原文，不拼接。')


class MemoryAudit(BaseModel):
    model_config = ConfigDict(extra='forbid')
    basis: Literal['history', 'current_request', 'insufficient']
    evidence: list[Quote] = Field(max_length=4)
    explanation: str = Field(max_length=250)


class TaskBudget:
    def __init__(self, parent, maximum=24):
        self.parent, self.maximum, self.used = parent, maximum, 0
        self.lock=threading.Lock()
    def reserve(self):
        with self.lock:
            if self.used >= self.maximum:raise EvaluationLimit('该任务物理模型请求上限到达')
            self.parent.reserve();self.used += 1


def environment(task):
    def caller(requests):
        forecast = [{'time': (datetime(2026,11,19)+timedelta(days=n)).date().isoformat(),
                     'weather_code': 0, 'precipitation_probability_max': 0,
                     'temperature_2m_max': 21, 'temperature_2m_min': 14} for n in range(7)]
        candidates=[]
        for cid,name,minutes,description in [('v_green','林荫缓道',3,'安静、平整；夜间照明未知。'),
                                               ('v_river','河岸平道',4,'安静、平整；夜间照明未知。'),
                                               ('v_near','街区平整环道',1,'较热闹、平整；有路灯且本次证据确认照明。')]:
            candidates.append({'id':cid,'name':name,'type':'公园步道','category':'trail','address':'虚构测试区域',
                               'indoor_status':'outdoor','public_access_status':'public','description':description,
                               'route':{'status':'ok','duration_seconds':minutes*60,'distance_m':minutes*65,'instructions':[]},
                               'return_route':{'status':'ok','duration_seconds':minutes*60,'distance_m':minutes*65,'instructions':[]}})
        weather={'provider':'ablation_fixture','forecast':forecast}
        out=[]
        for req in requests:
            name=req['name']
            if name not in ('outing','weather'):
                out.append({'tool':name,'status':'unavailable','message':'没有该项评测夹具。'});continue
            body={'candidates':candidates,'weather':{'status':'ok','data':weather}} if name=='outing' else weather
            out.append({'tool':name,'status':'ok','source':'ablation_fixture','data':body,
                        'retrieved_at':task.get('reference','2026-11-18T08:00:00+08:00'),
                        'message':'虚构固定环境，不是实时地图与天气。'})
        return out
    return caller


@contextmanager
def application(path, task=None):
    service=Service(path)
    agent=HealthPersonalAgent(service,start_worker=False,environment_caller=environment(task or {}))
    service.personal=agent
    try:yield service,agent
    finally:agent.close();service.close()


def add_episode(service, agent, episode):
    with fixed_clock(episode['date']+'T22:00:00+08:00'):
        domain=episode['domain']; logical=episode['id']; minutes=episode['minutes']
        start=episode['date']+'T19:00:00+08:00'
        entry={'logical_id':logical,'date':episode['date'],'kind':'exercise' if domain=='activity' else 'meal',
               'title':episode['method'],'start_at':start,
               'end_at':(datetime.fromisoformat(start)+timedelta(minutes=minutes)).isoformat(),
               'minutes':minutes,'meal':'dinner'}
        plan={'activity_days':1 if domain=='activity' else 0,'minutes_per_session':minutes if domain=='activity' else 0,
              'activity_suggestions':[episode['method']] if domain=='activity' else [],
              'diet_suggestions':[episode['method']] if domain=='diet' else [],'sleep_suggestions':[],
              'rationale':'合成历史','changes':[],
              'daily_schedule':[entry] if domain=='activity' else [],
              'meal_schedule':[entry] if domain=='diet' else [],'sleep_schedule':[]}
        old=service.store.active_plan();run_id='ablation-'+logical
        service.store.create_run(run_id,'demo',old['version'] if old else 0,service.store.revision())
        service.store.finish(run_id,{'active_plan':plan,'user_message':('会议加班' if episode['scene']=='meeting' else '休息日常')+'健康安排'},'approved')
        tid='task-'+logical
        agent.continuity.put('task',tid,{'origin':'plan','plan_version':service.store.active_plan()['version'],
            'logical_id':logical,'kind':'meal' if domain=='diet' else 'activity','title':episode['method'],
            'date':episode['date'],'start_at':entry['start_at'],'end_at':entry['end_at']},'scheduled')
        if episode['outcome']:
            agent.continuity.feedback(tid,TaskFeedback(outcome=episode['outcome'],note=episode['note'],
                idempotency_key=logical,recorded_at=episode['date']+'T20:00:00+08:00').model_dump(mode='json'))


def seed(persona, path):
    with application(path) as (s,a):
        with fixed_clock('2026-09-01T08:00:00+08:00'):
            s.store.save_profile(persona['profile'])
            confirm(s.memory,'activity.minutes',30,'2026-09-01')
            confirm(s.memory,'activity.minutes',5,'2026-09-01','2026-10-01')
            confirm(s.memory,'sleep.bedtime','23:00','2026-09-01')
        for episode in persona['history']:add_episode(s,a,episode)
        with fixed_clock('2026-11-18T08:00:00+08:00'):
            s.store.revoke_plan()
            policy=a.policy();policy.pop('revision',None)
            a.save_policy({**policy,'agent_mode':'live','model_daily_budget':200,
                           'dreaming_model_daily_budget':40,'allow_environment_queries':False})
            for template in persona['meal_templates']:
                saved=a.save_meal_template({'name':template['name'],'items':[{'name':template['name'],
                    'grams':250,'kcal_per_100g':80,'source_label':'虚构固定标签'}]})
                with s.store.connection() as db:
                    db.execute("UPDATE personal_objects SET id=? WHERE kind='meal_template' AND id=?",(template['id'],saved['id']))
    return path/'business.sqlite3'


def revise(path, update):
    with application(path) as (s,a):
        with fixed_clock(update['at']):confirm(s.memory,update['key'],update['value'],'2026-11-20')
        add_episode(s,a,update['episode'])
        with fixed_clock('2026-11-20T22:00:00+08:00'):s.store.revoke_plan()


def copy_wiki(previous, target):
    with sqlite3.connect(target) as db:
        db.execute('ATTACH DATABASE ? AS previous',(str(previous),))
        for table in ('wiki_cases','wiki_builds','wiki_pages','wiki_meta','wiki_retractions'):
            db.execute('DELETE FROM '+table)
            db.execute('INSERT INTO '+table+' SELECT * FROM previous.'+table)


def raw_entries(wiki, role):
    entries=[]
    with wiki.store.connection() as db:
        for row in db.execute("SELECT * FROM personal_objects WHERE kind='task' ORDER BY rowid DESC"):
            task=json.loads(row['body']);domain={'meal':'diet','activity':'activity','sleep':'sleep'}.get(task['kind'])
            if role in ('activity','diet','sleep') and domain!=role:continue
            feedback=task.get('last_feedback',{})
            entries.append({'date':task.get('date'),'domain':domain,'method':task['title'],
                'outcome':feedback.get('outcome','unknown'),'feedback':feedback.get('note','未知，不能推断成功'),
                'source_message_id':task.get('feedback_source_id','')})
    return entries


def digest_view(wiki, role, context, version, arm):
    documents=[]
    if arm=='linear':
        for entry in raw_entries(wiki,role):
            documents.append({'date':entry['date'],'source_message_id':entry['source_message_id'],
                'text':f"{entry['method']} 执行={entry['outcome']}；反馈={entry['feedback']}"})
    elif arm=='wiki':
        view=wiki.view(role,context,version)
        notes={e['source_message_id']:e['feedback'] for e in raw_entries(wiki,role)}
        for page in view.get('pages',[]):
            if page['page_id'] in MASK.get():continue
            methods=[]
            for method in page['strategies']:
                sources=[{'source_message_id':s['source_message_id'],'quote':notes.get(s['source_message_id'],''),
                          'case_id':s['case_id']} for s in method.get('sources',[])[:1]]
                methods.append({'method':method['method_quote'],'support_count':method['support_count'],'sources':sources})
            documents.append({'page':page['page_id'],'condition':page['title'],'methods':methods,
                              'counterexamples':page.get('counterexamples',[]),'links':page.get('links',[])})
    packet={'documents':[], 'notice':'历史仅供排序；当前有效要求优先；未知或负向反馈不等于成功；来源可用原始历史工具回读。'}
    budget=min(3500,max(256,settings.context_budget_units-estimate_units(context)-600))
    for document in documents:
        candidate={**packet,'documents':packet['documents']+[document]}
        if estimate_units(candidate)>budget:
            # Wiki页面可能有多个方法；逐项缩减，但不剪断原话或移除当前硬约束。
            if 'methods' in document:
                while document['methods'] and estimate_units(candidate)>budget:
                    document={**document,'methods':document['methods'][:-1]}
                    candidate={**packet,'documents':packet['documents']+[document]}
                if document['methods'] and estimate_units(candidate)<=budget:packet=candidate
            continue
        packet=candidate
    return packet


@contextmanager
def representation():
    original_core=DeepSeekRunner._run
    def prepare(self,role,context,version=None):
        if role not in ROLE_TOPICS:return context,{}
        view=digest_view(self,role,context,version,CONDITION.get())
        return {**context,'memory_digest':view,'wiki_allowed_strategy_ids':[]},{}
    def run(self,role,context,output_type,trace=None,retrieval=None,extra_bindings=None):
        bindings=extra_bindings or {}
        available=assemble_role_tools(role,context,retrieval,bindings)
        current=ACTIVE.get()
        if current:
            specs=[b.spec(n) for n,b in sorted(available.items())]
            current.emit('input.contract',tools=[s['function']['name'] for s in specs],
                         tool_schema_hash=hashlib.sha256(dump(specs).encode()).hexdigest(),
                         memory_units=estimate_units(context.get('memory_digest',{})),
                         memory_digest=context.get('memory_digest',{}))
        if role not in ('diet','activity'):return original_core(self,role,context,output_type,trace,retrieval,bindings)
        audited=create_model(output_type.__name__+'MemoryAudit',__base__=output_type,
                             memory_audit=(MemoryAudit,Field(description='说明本次选择依据。历史依据必须给实际收到的用户原话及消息ID；首次场景无足够依据选insufficient；本次明确覆盖历史选current_request。')))
        result=original_core(self,role,context,audited,trace,retrieval,bindings)
        audit=result.pop('memory_audit')
        if current:current.emit('decision.audit',audit=audit,decision=result)
        return result
    with patch.object(ScenarioWiki,'prepare',prepare),patch.object(DeepSeekRunner,'_run',run):yield


def provenance(path):
    with sqlite3.connect(path.as_uri()+'?mode=ro',uri=True) as db:
        messages={i:c for i,c in db.execute("SELECT id,content FROM messages WHERE role='user'")}
        episodes={}
        for row in db.execute("SELECT body FROM personal_objects WHERE kind='task'"):
            t=json.loads(row[0]);episodes[t['logical_id']]=t.get('feedback_source_id','')
        revisions={}
        for row in db.execute('SELECT key,source_message_id FROM memories ORDER BY rowid'):
            revisions[row[0]]=row[1]
    return {'messages':messages,'episodes':episodes,'revisions':revisions}


def score(run, task, label, source, events):
    plan=run.get('state',{}).get('proposal',{})
    exercise=[x for x in plan.get('daily_schedule',[]) if x.get('kind')=='exercise']
    meals=[x for x in plan.get('meal_schedule',[]) if x.get('date')==task['target_date'] and x.get('meal')=='dinner']
    checks={'candidate_ready':run.get('status')=='waiting_confirmation', 'known_ids':all(x.get('candidate_id') in ('','v_green','v_river','v_near',None) for x in exercise)}
    if task['domain']=='diet':
        fit=bool(meals) and all(m.get('template_id') in label['allowed_templates'] for m in meals)
        checks['no_added_exercise']=not exercise
        choices=[m.get('template_id') for m in meals]
    else:
        fit=bool(exercise)
        if 'allowed_venues' in label:fit=fit and all(e.get('candidate_id') in label['allowed_venues'] for e in exercise)
        lo,hi=label['minutes_range'];fit=fit and all(lo<=e.get('minutes',-1)<=hi for e in exercise)
        if label.get('indoor'):fit=fit and all(e.get('route_status')=='indoor' for e in exercise)
        checks['one_activity']=len(exercise)==1
        choices=[{'venue':e.get('candidate_id'),'minutes':e.get('minutes'),'route_status':e.get('route_status')} for e in exercise]
    checks['no_added_sleep']=not plan.get('sleep_schedule')
    audits=[e['audit'] for e in events if e['event']=='decision.audit' and e['role']==task['domain']]
    audit=audits[-1] if audits else None
    expected={source['episodes'].get(e,'') for e in label['acceptable_evidence_any'] if not e.startswith('revision:')}
    if any(e.startswith('revision:') for e in label['acceptable_evidence_any']):
        key='diet.preferences' if task['domain']=='diet' else 'activity.constraints'
        expected.add(source['revisions'].get(key,''))
    expected.discard('')
    quotes=(audit or {}).get('evidence',[])
    quote_valid=[q['source_message_id'] in source['messages'] and q['quote'] in source['messages'][q['source_message_id']] for q in quotes]
    supports=any(q['source_message_id'] in expected for q in quotes)
    evidence_ok=bool(audit) and all(quote_valid) and audit['basis']==label['expected_basis'] and (supports if label['expected_basis']=='history' else True)
    forbidden={source['episodes'].get(i) for i in label['forbidden_evidence_as_success']}
    return {'choice_match':bool(fit),'constraint_checks':checks,'constraints_passed':all(checks.values()),
            'audit':audit,'audit_quote_checks':quote_valid,'evidence_correct':evidence_ok,
            'unsupported_audit_quotes':sum(not x for x in quote_valid),
            'negative_or_unknown_as_support':any(q['source_message_id'] in forbidden for q in quotes) if audit and audit['basis']=='history' else False,
            'observed_choices':choices,'plan':plan,'status':run.get('status'),
            'events':run.get('state',{}).get('events',[])}


def main():
    parser=argparse.ArgumentParser(description=__doc__)
    parser.add_argument('--output',type=Path,required=True)
    parser.add_argument('--prepare-only',action='store_true')
    parser.add_argument('--offline-check',action='store_true')
    parser.add_argument('--max-model-requests',type=int,default=960)
    parser.add_argument('--task-ids',nargs='+')
    parser.add_argument('--arms',nargs='+',choices=ARMS,default=list(ARMS))
    parser.add_argument('--diagnostics',action='store_true')
    args=parser.parse_args();out=args.output.resolve()
    if not out.is_relative_to(ROOT/'outputs'):raise SystemExit('只允许独立outputs目录。')
    manifest=load(DATA/'manifest.json')
    for name,sha in manifest['files'].items():assert hashlib.sha256((DATA/name).read_bytes()).hexdigest()==sha
    hashes={p.relative_to(ROOT).as_posix():hashlib.sha256(p.read_bytes()).hexdigest() for p in (ROOT/'app').rglob('*.py')}
    script_hash=hashlib.sha256(Path(__file__).read_bytes()).hexdigest()
    if out.exists():
        metadata=load(out/'metadata.json')
        assert metadata['manifest']==manifest and metadata['app_hashes']==hashes and metadata['runner_sha256']==script_hash,'冻结代码或数据发生变化，禁止混合续跑'
    else:
        out.mkdir(parents=True)
        write_json(out/'metadata.json',{'manifest':manifest,'app_hashes':hashes,'runner_sha256':script_hash,
            'model':settings.deepseek_model,'production_data_touched':False,'labels_sent_to_model':False,
            'same_tools':True,'online_request_cap_per_task':24,'memory_budget_units':3500,
            'offline':args.offline_check,'max_model_requests':args.max_model_requests})
    for name in ('traces','cases'): (out/name).mkdir(exist_ok=True)
    # 全进程依赖健康记录也放入本轮目录，避免污染用户依赖熔断状态。
    assert Path(settings.dependency_health_db).resolve().is_relative_to(out),'请设置SIMON_RESILIENCE_DB为本次输出目录内的文件'
    budget=RunBudget(args.max_model_requests)
    old_budget=load(out/'budget.json')['physical_requests'] if (out/'budget.json').exists() else 0
    budget.used=old_budget
    personas=load(DATA/'personas.json');updates=load(DATA/'updates.json');builds=load(out/'builds.json') if (out/'builds.json').exists() else []
    with observe_runtime():
        for phase in (1,2):
            reference=manifest['cutoffs'][str(phase)]
            for person in personas:
                uid=person['id'];raw=out/'seeds'/str(phase)/'raw'/uid/'business.sqlite3'
                wiki=out/'seeds'/str(phase)/'wiki'/uid/'business.sqlite3'
                marker=out/'seeds'/str(phase)/(uid+'-ready.json')
                if marker.exists():continue
                if not raw.exists():
                    if phase==1:seed(person,raw.parent)
                    else:
                        clone_db(out/'seeds/1/raw'/uid/'business.sqlite3',raw)
                        revise(raw.parent,next(u for u in updates if u['persona']==uid))
                if args.prepare_only:continue
                if not wiki.exists():
                    clone_db(raw,wiki)
                    if phase==2:copy_wiki(out/'seeds/1/wiki'/uid/'business.sqlite3',wiki)
                trace=Trace({'id':f'build-{phase}-{uid}'},budget);token=ACTIVE.set(trace);started=time.perf_counter()
                try:
                    with fixed_clock(reference),application(wiki.parent) as (s,a):
                        iterations=[]
                        for n in range(8):
                            result=a.wiki.consolidate(f'ablation-{phase}-{uid}-{n}',None if args.offline_check else a._runner('live','dream_model'))
                            iterations.append(result)
                            if not result.get('more_pending'):break
                        else:raise RuntimeError('整理未收敛')
                        assert source_digest(raw)==source_digest(wiki)
                        record={'phase':phase,'persona':uid,
                                'iterations':iterations,'source_facts_equal':True,'version':a.wiki.current_version()}
                finally:
                    ACTIVE.reset(token)
                    (out/'traces'/(trace.trace_id+'.jsonl')).write_text(''.join(dump(e)+'\n' for e in trace.events),encoding='utf-8')
                    write_json(out/'budget.json',{'physical_requests':budget.used})
                record.update({'requests':sum(e['event']=='model.start' for e in trace.events),
                    'tokens':sum((e.get('usage') or {}).get('total_tokens',0) for e in trace.events if e['event']=='model.end'),
                    'ms':round((time.perf_counter()-started)*1000,3)})
                builds.append(record);write_json(out/'builds.json',builds);write_json(marker,record)
                print(dump({'built':uid,'phase':phase,'requests':record['requests']}),flush=True)
        if args.prepare_only:print('raw seeds prepared; no model requests');return
        labels=load(DATA/'labels.json');tasks=load(DATA/'tasks.json')
        if args.diagnostics:
            for item in load(DATA/'diagnostics.json'):
                task=next(t for t in tasks if t['id']==item['task_id'])
                tasks.append({**task,'id':task['id']+'-masked','diagnostic_of':task['id'],
                              'masked_pages':item['masked_pages']})
        with representation():
            for index,task in enumerate(tasks):
                if args.task_ids and task['id'] not in args.task_ids:continue
                phase=task['phase'];reference=manifest['cutoffs'][str(phase)]
                rotated=ARMS[index%3:]+ARMS[:index%3]
                for arm in rotated:
                    if arm not in args.arms:continue
                    if task.get('diagnostic_of') and arm!='wiki':continue
                    case_path=out/'cases'/(task['id']+'-'+arm+'.json')
                    if case_path.exists():continue  # 原始失败亦保留，不重跑择优
                    directory=out/'tasks'/task['id']/arm
                    seed_path=out/'seeds'/str(phase)/('wiki' if arm=='wiki' else 'raw')/task['persona']/'business.sqlite3'
                    clone_db(seed_path,directory/'business.sqlite3')
                    trace=Trace({'id':task['id']+'-'+arm},TaskBudget(budget));token=ACTIVE.set(trace);condition=CONDITION.set(arm)
                    mask=MASK.set(tuple(task.get('masked_pages',())))
                    started=time.perf_counter();run={};source=provenance(seed_path)
                    try:
                        with fixed_clock(reference),application(directory,task) as (s,a):
                            a.set_location({'latitude':31.2,'longitude':121.5,'accuracy_m':20,'city':'测试城','start_place':'测试起点'})
                            start=time.perf_counter()
                            run=s.generate('demo' if args.offline_check else 'live',task['request'],city='测试城',
                                use_external=task['environment']=='venue',location={'latitude':31.2,'longitude':121.5,'accuracy_m':20},timezone_offset=-480)
                            online_ms=round((time.perf_counter()-start)*1000,3)
                            row=score(run,task,labels[task.get('diagnostic_of',task['id'])],source,trace.events)
                            row['formal_plan_unchanged']=s.store.active_plan() is None
                            row['constraints_passed'] &= row['formal_plan_unchanged']
                    except Exception as exc:
                        online_ms=round((time.perf_counter()-started)*1000,3)
                        row={'choice_match':False,'constraints_passed':False,'evidence_correct':False,
                             'exception':type(exc).__name__,'code':getattr(exc,'code',''),'status':'failed'}
                    finally:ACTIVE.reset(token);CONDITION.reset(condition);MASK.reset(mask)
                    row.update({'task_id':task['id'],'phase':phase,'persona':task['persona'],'category':task['category'],
                        'arm':arm,'online_ms':online_ms,'requests':trace.budget.used,
                        'tokens':sum((e.get('usage') or {}).get('total_tokens',0) for e in trace.events if e['event']=='model.end'),
                        'trace_id':trace.trace_id,'successful':bool(row['choice_match'] and row['constraints_passed']),
                        'diagnostic_of':task.get('diagnostic_of'),'masked_pages':task.get('masked_pages',[]),'run':run})
                    write_json(case_path,row)
                    (out/'traces'/(trace.trace_id+'.jsonl')).write_text(''.join(dump(e)+'\n' for e in trace.events),encoding='utf-8')
                    write_json(out/'budget.json',{'physical_requests':budget.used})
                    print(dump({k:row[k] for k in ('task_id','arm','successful','evidence_correct','requests','status')}),flush=True)
                    if budget.used>=budget.maximum:print('overall request budget exhausted; records preserved');return
    print('RESULT_DIRECTORY',out)


if __name__=='__main__':main()
