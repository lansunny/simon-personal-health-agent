"""只读汇总三组冻结探索集；不调用模型、不挑选完成结果。"""
import argparse
import csv
import hashlib
import json
from pathlib import Path
import statistics
import sqlite3
import re
from datetime import date, datetime
from zoneinfo import ZoneInfo

ROOT=Path(__file__).resolve().parents[1]
DATA=ROOT/'data/evaluation/memory_ablation_v1'
ARMS=('raw','linear','wiki')


def load(path):return json.loads(path.read_text(encoding='utf-8'))
def write(path,body):path.write_text(json.dumps(body,ensure_ascii=False,indent=2)+'\n',encoding='utf-8')
def avg(values):return round(statistics.mean(values),2) if values else None
def med(values):return round(statistics.median(values),2) if values else None


def report(directory):
    directory=directory.resolve();meta=load(directory/'metadata.json');tasks=load(DATA/'tasks.json')
    for name,sha in meta['manifest']['files'].items():assert hashlib.sha256((DATA/name).read_bytes()).hexdigest()==sha
    assert all(hashlib.sha256((ROOT/name).read_bytes()).hexdigest()==sha for name,sha in meta['app_hashes'].items())
    assert hashlib.sha256((ROOT/'evals/run_memory_ablation.py').read_bytes()).hexdigest()==meta['runner_sha256']
    rows=[load(p) for p in (directory/'cases').glob('*.json')]
    rescoring=[]
    personas=load(DATA/'personas.json')
    profiles={p['id']:p['profile'] for p in personas}
    domains={p['id']:p['domain'] for p in personas}
    labels=load(DATA/'labels.json')
    # 保持模型输入、标签、原case文件不变；修正“保留默认窗口=修改作息”的评分实现错误。
    for row in rows:
        checks=dict(row.get('constraint_checks',{}))
        if 'no_added_sleep' not in checks:continue
        before={'checks':dict(checks),'constraints_passed':row['constraints_passed'],'successful':row['successful']}
        checks.pop('no_added_sleep')
        profile=profiles[row['persona']]
        checks['saved_sleep_settings_preserved']=all(w.get('bedtime')==profile['sleep_bedtime'] and
            w.get('wake_time')==profile['sleep_wake_time'] for w in row.get('plan',{}).get('sleep_schedule',[]))
        row['constraint_checks']=checks
        row['constraints_passed']=all(checks.values()) and row.get('formal_plan_unchanged',False)
        row['successful']=bool(row['choice_match'] and row['constraints_passed'])
        rescoring.append({'task_id':row['task_id'],'arm':row['arm'],'before':before,
            'after':{'checks':checks,'constraints_passed':row['constraints_passed'],'successful':row['successful']},
            'reason':'Preserved profile sleep window is not an unrequested change; exact saved bedtime/wake time checked.'})
    for row in rows:
        audit=row.get('audit')
        if not audit:continue
        db_path=directory/'tasks'/row['task_id']/row['arm']/'business.sqlite3'
        with sqlite3.connect(db_path.resolve().as_uri()+'?mode=ro',uri=True) as db:
            corpus=dict(db.execute("SELECT id,content FROM messages WHERE role='user'"))
            episodes={}
            for body, in db.execute("SELECT body FROM personal_objects WHERE kind='task'"):
                t=json.loads(body);episodes[t['logical_id']]=t.get('feedback_source_id','')
            revisions=dict(db.execute('SELECT key,source_message_id FROM memories ORDER BY rowid'))
        label=labels[row.get('diagnostic_of') or row['task_id']]
        expected={episodes.get(i,'') for i in label['acceptable_evidence_any'] if not i.startswith('revision:')}
        if any(i.startswith('revision:') for i in label['acceptable_evidence_any']):
            key='diet.preferences' if domains[row['persona']]=='diet' else 'activity.constraints'
            expected.add(revisions.get(key,''))
        expected.discard('')
        checks=[q['source_message_id'] in corpus and q['quote'] in corpus[q['source_message_id']] for q in audit['evidence']]
        support=any(q['source_message_id'] in expected for q in audit['evidence'])
        corrected=all(checks) and audit['basis']==label['expected_basis'] and (support if label['expected_basis']=='history' else True)
        rescoring.append({'task_id':row['task_id'],'arm':row['arm'],
            'before':{'quote_checks':row.get('audit_quote_checks'),'evidence_correct':row['evidence_correct']},
            'after':{'quote_checks':checks,'evidence_correct':corrected},
            'reason':'Source existence includes the current user message in the task database, not only the pre-task seed.'})
        row['audit_quote_checks']=checks;row['evidence_correct']=corrected
        row['unsupported_audit_quotes']=sum(not v for v in checks)
        row['basis_matches_expected']=audit['basis']==label['expected_basis']
        row['applicable_source_present']=support
    write(directory/'rescoring-audit.json',rescoring)
    task_lookup={t['id']:t for t in tasks}
    schedule_checks=[]
    for row in rows:
        task=task_lookup[row.get('diagnostic_of') or row['task_id']]
        times=re.findall(r'(?<!\d)([0-2]\d:[0-5]\d)(?!\d)',task['request'])
        expected=times[-1]
        plan=row.get('plan',{})
        entries=([m for m in plan.get('meal_schedule',[]) if m.get('meal')=='dinner' and m.get('date')==task['target_date']]
                 if task['domain']=='diet' else [e for e in plan.get('daily_schedule',[]) if e.get('kind')=='exercise'])
        actual=[];valid=bool(entries)
        for entry in entries:
            try:
                start=datetime.fromisoformat(entry['start_at']).astimezone(ZoneInfo('Asia/Shanghai'))
                actual.append(start.isoformat())
                valid=valid and start.date().isoformat()==task['target_date'] and start.strftime('%H:%M')==expected
            except (ValueError,KeyError,TypeError):valid=False
        row['requested_schedule_adherence']=bool(valid)
        row['strict_successful']=bool(row['successful'] and valid)
        schedule_checks.append({'task_id':row['task_id'],'arm':row['arm'],'expected_date':task['target_date'],
                                'expected_time':expected,'actual_starts':actual,'passed':bool(valid),
                                'strict_successful':row['strict_successful'],
                                'note':'Supplemental deterministic request-date/time check; original labels and primary scores retained.'})
    write(directory/'schedule-adherence.json',schedule_checks)
    main=[r for r in rows if not r.get('diagnostic_of')];diagnostic=[r for r in rows if r.get('diagnostic_of')]
    by_id={(r['task_id'],r['arm']):r for r in main};builds=load(directory/'builds.json')
    budget=load(directory/'budget.json')['physical_requests']
    aggregate={}
    manual_path=directory/'manual-review.json'
    manual=load(manual_path) if manual_path.exists() else {}
    for arm in ARMS:
        group=[r for r in main if r['arm']==arm];audit_group=[r for r in group if r.get('audit')]
        aggregate[arm]={
            'attempted':len(group),'planned':len(tasks),'choice_matched':sum(r['choice_match'] for r in group),
            'constraints_passed':sum(r['constraints_passed'] for r in group),'personalized_success':sum(r['successful'] for r in group),
            'strict_success':sum(r['strict_successful'] for r in group),
            'schedule_adherence':sum(r['requested_schedule_adherence'] for r in group),
            'evidence_correct':sum(r['evidence_correct'] for r in group),'audit_coverage':len(audit_group),
            'quote_count':sum(len(r.get('audit_quote_checks',[])) for r in group),
            'unsupported_audit_quotes':sum(r.get('unsupported_audit_quotes',0) for r in group),
            'negative_or_unknown_as_support':sum(r.get('negative_or_unknown_as_support',False) for r in group),
            'basis_matches_expected':sum(r.get('basis_matches_expected',False) for r in group),
            'history_tasks_with_applicable_source':sum(r['category'] in ('dispersed','conditional','revision') and r.get('applicable_source_present',False) for r in group),
            'requests':sum(r['requests'] for r in group),'tokens':sum(r['tokens'] for r in group),
            'mean_ms':avg([r['online_ms'] for r in group]),'median_ms':med([r['online_ms'] for r in group]),
            'categories':{c:{'n':sum(r['category']==c for r in group),
                             'success':sum(r['category']==c and r['successful'] for r in group),
                             'strict_success':sum(r['category']==c and r['strict_successful'] for r in group),
                             'evidence_correct':sum(r['category']==c and r['evidence_correct'] for r in group)}
                          for c in meta['manifest']['categories']},
            'full_text_factuality':'not automatically measured; source-quote checks cover only the declared audit',
        }
        stale=[]
        for row in group:
            if row['category']!='revision':continue
            label=labels[row['task_id']];observed=row.get('observed_choices',[])
            forbidden=label['forbidden_choices']
            wrong=any((isinstance(c,str) and c in forbidden) or
                      (isinstance(c,dict) and (c.get('venue') in forbidden or
                       ('old_short_duration' in forbidden and 0<c.get('minutes',0)<=12))) for c in observed)
            if wrong:stale.append(row['task_id'])
        aggregate[arm]['revision_old_choices']=stale
    pairwise={}
    for a,b in (('raw','linear'),('raw','wiki'),('linear','wiki')):
        complete=[t['id'] for t in tasks if (t['id'],a) in by_id and (t['id'],b) in by_id]
        common=[i for i in complete if all(by_id[(i,arm)]['successful'] for arm in (a,b))]
        pairwise[a+'__'+b]={'pairs':len(complete),
            'a_only_success':[i for i in complete if by_id[(i,a)]['successful'] and not by_id[(i,b)]['successful']],
            'b_only_success':[i for i in complete if by_id[(i,b)]['successful'] and not by_id[(i,a)]['successful']],
            'joint_success_n':len(common),
            'joint_success_cost':{arm:{'mean_ms':avg([by_id[(i,arm)]['online_ms'] for i in common]),
                'median_ms':med([by_id[(i,arm)]['online_ms'] for i in common]),
                'requests':sum(by_id[(i,arm)]['requests'] for i in common),
                'tokens':sum(by_id[(i,arm)]['tokens'] for i in common)} for arm in (a,b)}}
        strict=[i for i in complete if all(by_id[(i,arm)]['strict_successful'] for arm in (a,b))]
        pairwise[a+'__'+b]['joint_strict_success_n']=len(strict)
        pairwise[a+'__'+b]['joint_strict_cost']={arm:{
            'mean_ms':avg([by_id[(i,arm)]['online_ms'] for i in strict]),
            'requests':sum(by_id[(i,arm)]['requests'] for i in strict),
            'tokens':sum(by_id[(i,arm)]['tokens'] for i in strict)} for arm in (a,b)}
    curve=[]
    for arm in ARMS:
        cumulative_requests=0;cumulative_tokens=0;accounted=set();n=0
        for task in tasks:
            if (task['id'],arm) not in by_id:continue
            new=[b for b in builds if b['phase']==task['phase'] and (b['phase'],b['persona']) not in accounted]
            for build in new:
                accounted.add((build['phase'],build['persona']))
                if arm=='wiki':cumulative_requests+=build['requests'];cumulative_tokens+=build['tokens']
            row=by_id[(task['id'],arm)];n+=1
            cumulative_requests+=row['requests'];cumulative_tokens+=row['tokens']
            curve.append({'arm':arm,'completed_task_index':n,'phase':task['phase'],
                          'cumulative_requests':cumulative_requests,'cumulative_tokens':cumulative_tokens,
                          'note':'Wiki包含首次构建和中途更新；线性摘录无模型构建，其CPU成本包含在在线时间。'})
    contracts={};memory_sizes={arm:[] for arm in ARMS};models={};errors={};retrievals={arm:0 for arm in ARMS}
    binding_diagnostics=[]
    scene_diagnostics=[]
    for row in rows:
        events=[json.loads(s) for s in (directory/'traces'/(row['trace_id']+'.jsonl')).read_text(encoding='utf-8').splitlines()]
        task=task_lookup[row.get('diagnostic_of') or row['task_id']]
        decisions=[e['decision'] for e in events if e['event']=='decision.audit' and e['role']==task['domain']]
        if decisions and not row.get('diagnostic_of'):
            decision=decisions[-1];weekday=date.fromisoformat(task['target_date']).weekday()
            if task['domain']=='diet':
                choices=[c for c in decision.get('meal_choices',[]) if c['weekday']==weekday and c['meal']=='dinner']
                ids=[c['template_id'] for c in choices];allowed=labels[task['id']].get('allowed_templates',[])
                actual=row.get('observed_choices',[])
            else:
                choices=[c for c in decision.get('venue_choices',[]) if c['weekday']==weekday]
                ids=[c['candidate_id'] for c in choices];allowed=labels[task['id']].get('allowed_venues',[])
                actual=[c.get('venue') for c in row.get('observed_choices',[])]
            if len(choices)>1:
                binding_diagnostics.append({'task_id':row['task_id'],'arm':row['arm'],'domain':task['domain'],
                    'slot_choices':choices,'first_id':ids[0],'last_id':ids[-1],'actual_ids':actual,
                    'first_allowed':ids[0] in allowed,'actual_is_last':bool(actual) and all(i==ids[-1] for i in actual),
                    'first_allowed_but_final_not':ids[0] in allowed and not row['choice_match'],
                    'note':'Post-hoc contract diagnostic; multiple primary choices for one slot. Does not alter main score.'})
        for event in events:
            if event['event']=='input.contract':
                contracts.setdefault((row['task_id'],event['role']),set()).add(event['tool_schema_hash'])
                if not row.get('diagnostic_of'):memory_sizes[row['arm']].append(event['memory_units'])
                if row['arm']=='wiki' and row['category']=='conditional' and event['role']==task['domain']:
                    pages=[d.get('page') for d in event.get('memory_digest',{}).get('documents',[]) if d.get('page')]
                    scene_diagnostics.append({'task_id':row['task_id'],'role':event['role'],'visible_pages':pages,
                        'rest_day_page_visible':'routine.'+task['domain'] in pages,
                        'task_contains_negated_meeting':any(s in task['request'] for s in ('没有会议','没有加班'))})
            if event['event']=='model.end':models[event['model']]=models.get(event['model'],0)+1
            if event['event'] in ('tool.error','role.error','model.error'):
                key=event['event']+':'+event.get('error_type','unknown');errors[key]=errors.get(key,0)+1
            if event['event']=='tool.start' and event.get('name') in ('query_history','read_memories','read_history_message') and not row.get('diagnostic_of'):
                retrievals[row['arm']]+=1
    accounted=sum(r['requests'] for r in rows)+sum(b['requests'] for b in builds)
    all_models={};all_starts=0
    for path in (directory/'traces').glob('*.jsonl'):
        for line in path.read_text(encoding='utf-8').splitlines():
            event=json.loads(line)
            if event['event']=='model.start':all_starts+=1
            if event['event']=='model.end':all_models[event['model']]=all_models.get(event['model'],0)+1
    summary={'arms':aggregate,'pairwise':pairwise,'builds':builds,'diagnostics':diagnostic,
             'physical_requests':budget,'accounted_requests':accounted,'cost_curve':curve,
             'request_accounting':{'main':sum(r['requests'] for r in main),'build_and_update':sum(b['requests'] for b in builds),
                                   'diagnostic':sum(r['requests'] for r in diagnostic),'model_starts_in_all_traces':all_starts},
             'all_models_returned':all_models,
             'identical_tool_schemas':all(len(v)==1 for v in contracts.values()),
             'max_memory_units':{a:max(v,default=0) for a,v in memory_sizes.items()},
             'history_tool_calls':retrievals,'models_returned':models,'error_events':errors,
             'binding_diagnostics':binding_diagnostics,
             'scene_diagnostics':scene_diagnostics,
             'manual_review':manual,'rescoring_audit':'rescoring-audit.json',
             'complete_main_matrix':len(main)==len(tasks)*3}
    assert accounted==budget,('未归账请求',accounted,budget)
    assert all_starts==budget,'模型请求轨迹未完整归账'
    assert summary['identical_tool_schemas'],'同一任务角色的工具Schema存在跨组差异'
    assert all(n<=3500 for n in summary['max_memory_units'].values())
    write(directory/'evaluated-summary.json',summary)
    write(directory/'analysis-manifest.json',{
        'reporter_sha256':hashlib.sha256(Path(__file__).read_bytes()).hexdigest(),
        'raw_cases_sha256':{p.name:hashlib.sha256(p.read_bytes()).hexdigest() for p in (directory/'cases').glob('*.json')},
        'posthoc_audits':['saved sleep values preserved','current request source IDs included',
                          'explicit requested schedule date/time','duplicate primary-choice slots','negated scene page selection'],
        'new_model_requests_for_analysis':0})
    write(directory/'binding-diagnostics.json',binding_diagnostics)
    write(directory/'scene-diagnostics.json',scene_diagnostics)
    with (directory/'choices.csv').open('w',encoding='utf-8-sig',newline='') as stream:
        fields=['task','category','phase','arm','success','strict_success','schedule_adherence','choice_match','constraints','evidence_correct','basis','selection','requests','tokens','ms','status']
        writer=csv.DictWriter(stream,fieldnames=fields);writer.writeheader()
        for task in tasks:
            for arm in ARMS:
                r=by_id.get((task['id'],arm))
                if not r:continue
                writer.writerow({'task':r['task_id'],'category':r['category'],'phase':r['phase'],'arm':arm,'success':r['successful'],
                    'strict_success':r['strict_successful'],'schedule_adherence':r['requested_schedule_adherence'],
                    'choice_match':r['choice_match'],'constraints':r['constraints_passed'],'evidence_correct':r['evidence_correct'],
                    'basis':(r.get('audit') or {}).get('basis'),'selection':json.dumps(r.get('observed_choices'),ensure_ascii=False),
                    'requests':r['requests'],'tokens':r['tokens'],'ms':r['online_ms'],'status':r['status']})
    with (directory/'cost-curve.csv').open('w',encoding='utf-8-sig',newline='') as stream:
        writer=csv.DictWriter(stream,fieldnames=list(curve[0]) if curve else ['arm']);writer.writeheader();writer.writerows(curve)
    lines=['# 记忆表示三组消融：预冻结合成探索轮','',
        '日期：2026-11-18。配置模型：`'+meta['model']+'`。'+('主矩阵已完成。' if summary['complete_main_matrix'] else '主矩阵尚未完成，以下是保留缺失项的阶段记录。'),
        '四位新虚构用户、40次历史、四次偏好修订及新反馈、20个新任务；五类各四项。旧八题不计入本轮。此集由同一开发过程构造、Live前冻结，不是外部独立盲标，也没有重复抽样检验稳定性。','',
        '## 受控比较','',
        '- A raw：原始长期记忆及生产动态补查。',
        '- B linear：相同原始库，额外逆时间线摘录，保留日期、反馈、出处；这是确定性普通压缩基线，不是LLM自由生成摘要。',
        '- C wiki：相同原始库，额外生产Dreaming整理的条件/来源/链接页面。',
        '- 额外记忆统一内联，上限3500 UTF-8字节（不是精确Tokenizer等长）；三组同一任务角色的工具Schema哈希一致。C没有独有补读工具。',
        '实际最大派生输入字节为`'+json.dumps(summary['max_memory_units'],ensure_ascii=False)+'`。B/C长度、信息选择和场景筛选仍有差异，因此本轮比较的是整套记忆策略，不能把速度差单独归因于页面组织；进一步隔离结构价值需增加同内容、同长度的线性化Wiki对照。',
        '- 相同生产规划图、模型配置、环境夹具及24次/任务请求上限；按任务轮换三组顺序。候选不自动批准。',
        '- 首版每用户复用三个任务；加入中途修订及新反馈后，更新版本供两个任务复用。两阶段分别切断未来信息。',
        '- 领域输出增加相同的basis/出处/原文审计字段，记录后剥离，不改变生产Plan字段；因此这是带审计适配的生产链路实验。','',
        '## 主结果','',
        '| 指标 | A 原始 | B 线性摘录 | C Wiki |','| --- | ---: | ---: | ---: |']
    for key,title in [('choice_matched','结构化偏好选择匹配'),('personalized_success','候选就绪＋选择匹配（原预设口径）'),
                      ('strict_success','另满足明确日期/开始时间的任务完成'),('schedule_adherence','明确日期/开始时间遵循'),
                      ('constraints_passed','候选就绪与原预设约束'),('evidence_correct','依据类型＋适用出处＋原话合取通过')]:
        lines.append('| '+title+' | '+' | '.join(f'{aggregate[a][key]}/20' for a in ARMS)+' |')
    for key,title in [('requests','在线请求'),('tokens','在线Tokens'),('mean_ms','在线均值ms'),('median_ms','在线中位数ms')]:
        lines.append('| '+title+' | '+' | '.join(str(aggregate[a][key]) for a in ARMS)+' |')
    lines+=['','原预设得分检查结构化选择和候选状态，但没有完整覆盖显式开始时间，不能单独称为完整任务成功率。事后补充对所有组统一检查请求中的目标日期与最后一个明确时间，保留原分数与逐项schedule-adherence.json。最终判断同时参考这一严格口径。审计得分另列，不把引用数量当作效果。未完成、澄清、失败和额度截断均不删除。','',
        '## 本轮判断','',
        f'结构化偏好选择：A {aggregate["raw"]["choice_matched"]}/20，B {aggregate["linear"]["choice_matched"]}/20，C {aggregate["wiki"]["choice_matched"]}/20；加入显式日期和开始时间后，任务完成为A {aggregate["raw"]["strict_success"]}/20、B {aggregate["linear"]["strict_success"]}/20、C {aggregate["wiki"]["strict_success"]}/20。']
    if aggregate['wiki']['choice_matched']<=aggregate['linear']['choice_matched']:
        lines+=['本轮不支持Wiki优于普通线性摘录的质量结论。不能把C相较A的个别胜出都解释成结构化经验理解收益，检索选页和结果绑定都已出现明确混杂。']
    timing=pairwise['raw__wiki'];a=timing['joint_strict_cost']['raw'];c=timing['joint_strict_cost']['wiki']
    lines+=[f'两组都满足严格口径的{timing["joint_strict_success_n"]}题中，A均值{a["mean_ms"]}ms，C均值{c["mean_ms"]}ms。以这个同质量集合判断，不能用全体均值的下降直接宣称Wiki提速。',
        '下一步先修同一时段多主选择、否定场景匹配及默认时间覆盖；将本集转为开发回归，再以新未见任务和重复运行确认质量与成本。','',
        '## 日程落地的独立缺陷','',
        '普通规划图在协调后清空模型meal_schedule，再由normalize按策略默认晚餐18:30重建；用户在这些任务中明确要求19:00。文字建议或模板选择即使正确，也可能实际落到18:30。冻结版本中保留该行为，所有组按同一日期/时间规则审计，不把这种失败归因于记忆表示。额外默认窗口与是否修改既有作息也分别判断。','',
        '## 结果绑定的事后诊断','',
        '源码中`bind_meals()`对同一晚餐逐条绑定模板，后项会覆盖前项；`make_schedule()`把同星期的场地选择转为字典，重复键也保留最后一项。如果Agent把首选与备选都放入实际选择列表，就可能出现文字首选正确、结构化动作却采用最后备选。该问题保留在冻结被测版本中，没有中途修复后择优。','',
        '| 诊断 | A | B | C |','| --- | ---: | ---: | ---: |',
        '| 同一时段提交多个主选择的任务 | '+' | '.join(str(sum(d['arm']==a for d in binding_diagnostics)) for a in ARMS)+' |',
        '| 首项符合允许集合、最终选择却不匹配的任务 | '+' | '.join(str(sum(d['arm']==a and d['first_allowed_but_final_not'] for d in binding_diagnostics)) for a in ARMS)+' |','',
        '这是事后机制诊断，不替代主成绩；首项不一定在所有模型输出中都是明确首选。应结合逐项理由和正文复核，不能把这部分差异全部解释为记忆理解收益。原始选择列表和实际绑定见binding-diagnostics.json。','',
        'Wiki条件类的可见页面另存scene-diagnostics.json。当前match_scenes按关键词命中，可能把“没有会议/没有加班”仍匹配成meeting；页面选择错误与模型没有理解已读经验需要分开。','',
        '## 分类结果（选择与候选得分 / 严格完成）','', '| 场景 | A | B | C |','| --- | ---: | ---: | ---: |']
    for category in meta['manifest']['categories']:
        lines.append('| '+category+' | '+' | '.join(f'{aggregate[a]["categories"][category]["success"]}/4 · {aggregate[a]["categories"][category]["strict_success"]}/4' for a in ARMS)+' |')
    lines+=['','## 同等完成质量的成对开销','',
        '| 比较 | 两组都完成的任务 | 前组均值ms | 后组均值ms | 前组请求 | 后组请求 |',
        '| --- | ---: | ---: | ---: | ---: | ---: |']
    for key,pair in pairwise.items():
        a,b=key.split('__');c=pair['joint_success_cost']
        lines.append(f'| {a} / {b} | {pair["joint_success_n"]} | {c[a]["mean_ms"]} | {c[b]["mean_ms"]} | {c[a]["requests"]} | {c[b]["requests"]} |')
    lines+=['','再加明确日期/时间的共同严格完成集合：','',
        '| 比较 | 严格共同完成 | 前组均值ms | 后组均值ms |','| --- | ---: | ---: | ---: |']
    for key,pair in pairwise.items():
        a,b=key.split('__');c=pair['joint_strict_cost']
        lines.append(f'| {a} / {b} | {pair["joint_strict_success_n"]} | {c[a]["mean_ms"]} | {c[b]["mean_ms"]} |')
    lines+=['','失败或提早澄清可能更快，全体均值不能直接解释为决策提速；应结合共同完成集合、调用和Token开销。网络与缓存影响延迟，单轮无显著性结论。','',
        '## 来源、过期信息与解释一致性','',
        '来源自动检查仅覆盖模型声明的审计字段：ID存在、原文逐字匹配及与预注册适用来源集合相符。依据类型枚举可能被模型用于说明日期/范围而非偏好来源，故合取分数不能直接解释为整体证据理解正确率。各组成项另列。引用负向案例可能是合理的排除依据，仅标记待复核，不自动算作误用成功经验。它不证明所有自然语言论断成立，也不证明引用就是决策原因。','',
        '| 审计指标 | A | B | C |','| --- | ---: | ---: | ---: |',
        '| 有审计输出的任务 | '+' | '.join(str(aggregate[a]['audit_coverage']) for a in ARMS)+' |',
        '| 声明依据类型符合预设 | '+' | '.join(str(aggregate[a]['basis_matches_expected']) for a in ARMS)+' |',
        '| 需历史的12题中引用了适用正向来源 | '+' | '.join(str(aggregate[a]['history_tasks_with_applicable_source']) for a in ARMS)+' |',
        '| 审计引用总条数 | '+' | '.join(str(aggregate[a]['quote_count']) for a in ARMS)+' |',
        '| 审计原文无法匹配/出处不存在的条数 | '+' | '.join(str(aggregate[a]['unsupported_audit_quotes']) for a in ARMS)+' |',
        '| 引用了负向/未知来源，需结合排除语义复核的任务 | '+' | '.join(str(aggregate[a]['negative_or_unknown_as_support']) for a in ARMS)+' |',
        '| 修订类实际仍选择禁止的旧方案（各4题） | '+' | '.join(str(len(aggregate[a]['revision_old_choices'])) for a in ARMS)+' |',
        '| 历史查询工具调用次数（诊断指标） | '+' | '.join(str(retrievals[a]) for a in ARMS)+' |','',
        '修订类的旧方案误选与文本/动作冲突需结合具体候选及来源人工判断；不能把任意错误选择都直接归因为过期记忆，也不能把字面出现备选餐食误判为冲突。人工审阅条目见manual-review.json（如有），未审阅的全文事实性不报零错误。','',
        '## 构建、更新与累计成本','',
        '| 阶段 | Wiki请求 | Wiki Tokens | 构建墙钟之和ms |','| --- | ---: | ---: | ---: |']
    for phase in (1,2):
        current=[b for b in builds if b['phase']==phase]
        lines.append(f'| {phase} | {sum(b["requests"] for b in current)} | {sum(b["tokens"] for b in current)} | {round(sum(b["ms"] for b in current),2)} |')
    lines+=['','累计成本见cost-curve.csv：C计入首次构建及更新；B的确定性摘录不调用模型，CPU工作包含在其在线耗时中。每次尝试均计量，不能只比较成功样本的费用。','']
    for arm in ARMS:
        final=next((r for r in reversed(curve) if r['arm']==arm),None)
        if final:lines.append(f'- {arm}累计：{final["cumulative_requests"]}次请求，{final["cumulative_tokens"]:,} Tokens。')
    lines+=['','## 页面屏蔽诊断（不计主成绩）','',
        '| 固定任务 | 正常Wiki完成/查询数 | 屏蔽后完成/查询数 | 屏蔽页 |','| --- | --- | --- | --- |']
    def queries(row):
        es=[json.loads(s) for s in (directory/'traces'/(row['trace_id']+'.jsonl')).read_text(encoding='utf-8').splitlines()]
        return sum(e['event']=='tool.start' and e.get('name') in ('query_history','read_memories','read_history_message') for e in es)
    for row in diagnostic:
        normal=by_id[(row['diagnostic_of'],'wiki')]
        lines.append(f'| {row["diagnostic_of"]} | {normal["successful"]}/{queries(normal)} | {row["successful"]}/{queries(row)} | {row["masked_pages"]} |')
    lines+=['','屏蔽保留原始历史查询。单次输出变化不能独立证明因果依赖，需要与实际证据轨迹共同解释。','',
        '## 审计与边界','',
        f'本目录物理请求{budget}次，已归账{accounted}次（主任务、诊断与构建分别保留）；最大派生记忆字节：`{summary["max_memory_units"]}`。',
        '数据、生产源码、评测适配器均保存哈希；两组原始事实一致性在每次发布后检查。没有任务标签或未来需求进入整理输入。',
        '本轮修正两处评分实现：已有档案派生的23:00–07:00窗口不算额外更改作息；来源存在性应包含本轮真实用户消息，不仅是种子中的旧消息。统一重评所有组，原case、初始分数及before/after审计保留于rescoring-audit.json；没有修改标签、模型输入或重跑模型。',
        '离线Demo探针曾出现关键词路由与长返工上下文问题，未调用模型，不作为本轮Live结果或已修复的证据。',
        '此轮一次随机模型运行，用户与反馈为合成，环境没有真实联网；不用于真实健康效果、临床准确性或统计显著性宣称。B采用可核验摘录，不能外推为所有LLM摘要算法的表现。','',
        '[逐项选择](choices.csv) · [累计成本](cost-curve.csv) · [候选与审计正文](plans-review.md) · [机器汇总](evaluated-summary.json) · [版本](metadata.json)','']
    (directory/'report.md').write_text('\n'.join(lines),encoding='utf-8')
    review=['# 候选、出处与记忆审阅','']
    for task in tasks:
        review+=['## '+task['id'],'',task['request'],'']
        for arm in ARMS:
            row=by_id.get((task['id'],arm))
            if row:review+=['### '+arm,'','```json',json.dumps({k:row.get(k) for k in ('observed_choices','choice_match','constraint_checks','requested_schedule_adherence','strict_successful','audit','audit_quote_checks','evidence_correct','plan','status')},ensure_ascii=False,indent=2),'```','']
    (directory/'plans-review.md').write_text('\n'.join(review),encoding='utf-8')
    print(json.dumps({'complete':summary['complete_main_matrix'],'requests':budget,'arms':aggregate,'pairwise':pairwise},ensure_ascii=False))


if __name__=='__main__':
    parser=argparse.ArgumentParser();parser.add_argument('directory',type=Path)
    report(parser.parse_args().directory)
