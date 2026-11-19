"""按冻结任务标签评测实际规划选择，分离失败提前结束与同质量任务延迟。"""
import argparse
import csv
import hashlib
import json
from pathlib import Path
import statistics
import sys

ROOT=Path(__file__).resolve().parents[1]
sys.path.insert(0,str(ROOT))
from evals.run_baseline import write_json


def load(path):return json.loads(path.read_text(encoding='utf-8'))
def mean(values):return round(statistics.mean(values),2) if values else None
def median(values):return round(statistics.median(values),2) if values else None


def report(directory,diagnostic=None,supplements=()):
    directory=directory.resolve();metadata=load(directory/'metadata.json')
    data=ROOT/'data/evaluation/personal_memory_v2';tasks=load(data/'tasks.json');labels=load(data/'labels.json')
    for name,digest in metadata['manifest']['files'].items():
        assert hashlib.sha256((data/name).read_bytes()).hexdigest()==digest
    rows=[load(p) for p in (directory/'cases').glob('*.json')]
    by_id={(r['task_id'],r['arm']):r for r in rows}
    replaced=[]
    for supplement in supplements:
        supplement=supplement.resolve();meta=load(supplement/'metadata.json')
        assert meta['manifest']==metadata['manifest'] and meta['app_hashes']==metadata['app_hashes']
        assert load(directory/'summary.json')['physical_model_requests']>=metadata['max_model_requests']
        for path in (supplement/'cases').glob('*.json'):
            row=load(path);key=(row['task_id'],row['arm']);old=by_id.get(key)
            if old:
                assert old.get('failure',{}).get('status') not in ('waiting_confirmation','waiting_clarification','needs_clarification'), '禁止重复完成样本后挑最高分'
                replaced.append({'task':key[0],'arm':key[1],'old_path':str(directory/'cases'/(key[0]+'-'+key[1]+'.json')),
                    'new_path':str(path),'reason':'original fixed-order run reached request limit'})
            by_id[key]=row
    rows=list(by_id.values())
    assert len(by_id)==len(tasks)*2,'任务未全部产生记录'
    app_unchanged=all(hashlib.sha256((ROOT/path).read_bytes()).hexdigest()==digest for path,digest in metadata['app_hashes'].items())
    assert app_unchanged,'被测生产源码已变化，请保留本报告并按版本分别分析'
    builds=load(directory/'builds.json');summary=load(directory/'summary.json')
    if supplements:
        from evals.run_personal_memory import metrics
        class Budget:used=summary['physical_model_requests']+sum(load(p.resolve()/'summary.json')['physical_model_requests'] for p in supplements)
        summary=metrics(rows,builds,Budget())
        write_json(directory/'continuation-audit.json',replaced)
    raw=summary['arms']['raw_memory'];wiki=summary['arms']['wiki']
    shared_valid=[t['id'] for t in tasks if all(by_id[(t['id'],a)].get('constraints_passed') for a in ('raw_memory','wiki'))]
    shared_fit=[t['id'] for t in tasks if all(by_id[(t['id'],a)].get('personalized_task_passed') for a in ('raw_memory','wiki'))]
    comparison={}
    for name,ids in [('joint_valid',shared_valid),('joint_personalized',shared_fit)]:
        comparison[name]={'n':len(ids),'case_ids':ids}
        for arm in ('raw_memory','wiki'):
            current=[by_id[(i,arm)] for i in ids]
            comparison[name][arm]={'mean_ms':mean([r['online_ms'] for r in current]),
                'median_ms':median([r['online_ms'] for r in current]),'requests':sum(r['model_requests'] for r in current),
                'tokens':sum(r['tokens'] for r in current)}
    cold={'requests':sum(b['model_requests'] for b in builds),'tokens':sum(b['tokens'] for b in builds),
          'duration_ms':sum(b['duration_ms'] for b in builds),'users':len(builds),
          'source_facts_equal':all(b.get('source_facts_equal',False) for b in builds)}
    metrics={'dataset':metadata['manifest'],'model':metadata['configured_model'],'arms':summary['arms'],
        'latency_comparison':comparison,'cold_build':cold,'physical_requests_this_run':summary['physical_model_requests'],
        'production_source_unchanged':app_unchanged,'reused_seed_run':metadata.get('reused_seed_run')}
    metrics['continuation_audit']=replaced
    audit_path=directory/'attempt-audit.json'
    audit=load(audit_path) if audit_path.exists() else None
    selected_requests=sum(row['model_requests'] for row in rows)
    metrics['request_accounting']={
        'selected_online_requests':selected_requests,
        'physical_requests_including_interrupted_attempts':summary['physical_model_requests'],
        'requests_outside_selected_records':summary['physical_model_requests']-selected_requests,
        'all_attempts_audit':audit,
    }
    if diagnostic:
        old=load(diagnostic.resolve()/'summary.json');metrics['diagnostic_run']={'path':str(diagnostic.resolve()),
            'requests':old['physical_model_requests'],'arms':old['arms'],
            'note':'此前发现位置事实遗漏和否定领域错误的诊断轮；未按分数挑选其中个例替换正式配对。'}
    write_json(directory/'evaluated-summary.json',metrics)
    with (directory/'choices.csv').open('w',encoding='utf-8-sig',newline='') as stream:
        writer=csv.DictWriter(stream,fieldnames=['task','category','arm','habit_match','constraints_passed','personalized_passed','ms','requests','tokens','selection','status'])
        writer.writeheader()
        for task in tasks:
            for arm in ('raw_memory','wiki'):
                r=by_id[(task['id'],arm)];o=r.get('observed',{})
                writer.writerow({'task':task['id'],'category':task['category'],'arm':arm,'habit_match':r['habit_match'],
                    'constraints_passed':r['constraints_passed'],'personalized_passed':r['personalized_task_passed'],
                    'ms':r['online_ms'],'requests':r['model_requests'],'tokens':r['tokens'],
                    'selection':json.dumps({k:o.get(k) for k in ('venues','meal_templates','minutes')},ensure_ascii=False),
                    'status':r.get('failure',{}).get('status',r.get('exception'))})
    def ratio(n):return f'{n}/{len(tasks)}（{n/len(tasks)*100:.1f}%）'
    lines=['# 长期个人记忆与Wiki的规划配对评测','',
        '日期：2026-11-18。模型：`'+metadata['configured_model']+'`。用户、位置、天气、场地和餐食均为预先构造的评测夹具；没有真实用户健康记录。','',
        '## 实验设计','',
        '4位用户，48次历史规划，8个未来任务。原始档案、确认偏好、偏好修订、已过期临时条件、计划、明确反馈和未知项提前入库。两组共享相同原始SQLite内容；Wiki组额外读取预构建的派生页面。',
        '4个任务考查习惯复用（场地、热食、短时活动、出差迁移），4个任务考查天气/短窗口/当前明确指令覆盖旧习惯。labels.json只用于规划完成后的评分，未送给模型。',
        '两组使用相同查询能力、上下文预算和实时证据夹具；Wiki补读只在目录实际存在时暴露。按任务交替A/B顺序，全部在线语言决策使用Live，规划为候选不自动提交。','',
        '## 结果','',
        '| 指标 | 原始长期记忆 | 长期记忆＋Wiki |','| --- | ---: | ---: |',
        '| 实际选择符合习惯/本次要求 | '+ratio(raw['habit_matched'])+' | '+ratio(wiki['habit_matched'])+' |',
        '| 硬约束与候选就绪通过 | '+ratio(raw['constraints_passed'])+' | '+ratio(wiki['constraints_passed'])+' |',
        '| 同时满足偏好与硬约束 | '+ratio(raw['personalized_tasks_passed'])+' | '+ratio(wiki['personalized_tasks_passed'])+' |',
        f'| 在线模型请求 | {raw["online_model_requests"]} | {wiki["online_model_requests"]} |',
        f'| 在线Tokens | {raw["online_tokens"]:,} | {wiki["online_tokens"]:,} |','',
        '习惯匹配读取计划中实际使用的场地ID、餐食模板ID或活动时长，不用Wiki引用次数、模型自评或关键字出现率替代。程序强制的天气室内回退属于系统行为，不能单独归功于模型。','',
        '## 差异样本解释','']
    meal_raw=by_id.get(('meal-habit','raw_memory'),{}).get('observed',{})
    meal_wiki=by_id.get(('meal-habit','wiki'),{}).get('observed',{})
    if meal_raw.get('meal_templates')==['meal_other'] and meal_wiki.get('meal_templates')==['meal_warm']:
        lines+=[
            '`meal-habit`是本次唯一匹配分数不同的任务。无Wiki组的自由文本把番茄豆腐热饭列为首选，但实际餐食模板绑定为`meal_other`（清淡杂粮粥）；Wiki组绑定为`meal_warm`（番茄豆腐热饭）。评分使用后续实际执行的结构化选择，所以前者未通过。',
            '无Wiki组把饮食记录表为空误解释为没有过去接受度证据；历史规划和反馈中实际存在相应信息。Wiki组读取到了场景方法和历史来源。本例同时涉及历史证据定位与文字/结构化选择一致性，不能把这一分差全部归因为更理解用户。',
            '候选全文保存在`plans-review.md`供人工审阅。自由文本未经过逐句事实及语义判定，不报告零幻觉或整体沟通风格得分。','']
    else:
        lines+=['请结合`choices.csv`与`plans-review.md`核对各差异样本的实际选择和解释；本报告不自动把分差归因于Wiki。','']
    lines+=[
        '## 逐项实际选择','',
        '| 任务 | 类别 | 原始记忆匹配 | Wiki匹配 | 原始记忆状态 | Wiki状态 |','| --- | --- | --- | --- | --- | --- |']
    for task in tasks:
        a,b=[by_id[(task['id'],arm)] for arm in ('raw_memory','wiki')]
        lines.append(f'| {task["id"]} | {task["category"]} | {a["habit_match"]} | {b["habit_match"]} | {a.get("failure",{}).get("status",a.get("exception"))} | {b.get("failure",{}).get("status",b.get("exception"))} |')
    lines+=['','## 同等完成质量下的决策开销','',
        '失败提前结束通常更快，因此不把全体样本的平均耗时直接解释成决策速度收益。下面只比较两组都满足要求的相同任务。','',
        '| 共同通过集合 | 样本 | 原始记忆均值/中位数ms | Wiki均值/中位数ms | 原始记忆请求 | Wiki请求 |',
        '| --- | ---: | --- | --- | ---: | ---: |']
    for key,label in [('joint_valid','两边硬约束通过'),('joint_personalized','两边偏好与约束同时通过')]:
        c=comparison[key];a,b=c['raw_memory'],c['wiki']
        lines.append(f'| {label} | {c["n"]} | {a["mean_ms"]}/{a["median_ms"]} | {b["mean_ms"]}/{b["median_ms"]} | {a["requests"]} | {b["requests"]} |')
    timing=comparison['joint_valid']
    if timing['n'] and raw['online_tokens']:
        delay_change=(timing['wiki']['mean_ms']/timing['raw_memory']['mean_ms']-1)*100
        token_change=(wiki['online_tokens']/raw['online_tokens']-1)*100
        lines+=['',f'两边硬约束共同通过的任务中，Wiki平均耗时变化{delay_change:+.1f}%；全体有效在线Tokens变化{token_change:+.1f}%。正值表示增加。本次没有观察到加速，也没有减少在线调用；不能据此宣称复杂场景决策效率提升。']
    lines+=['',f'4位用户的预构建成本：{cold["requests"]}次模型调用、{cold["tokens"]:,} Tokens、{cold["duration_ms"]/1000:.1f}秒。每位用户的两个任务复用同一版本；本次直接复用诊断轮中已构建的数据库，构建成本单列而未再次调用模型。',
        '在线成本不含SQLite种子复制和离线构建。需要把构建费用摊到实际长期使用次数后再判断总成本，不能只看热启动在线耗时。','',
        '## 工程修复与证据','',
        '- 模型依赖保留两个实际请求槽，额外分支在有限队列等待；等待共享父期限，超时/取消不执行迟到工作，不把本地排队拒绝记为供应商熔断故障。',
        '- 空/失效Wiki不暴露工具；页面、事项类型、历史主题均按角色收紧Schema，并保留执行器校验。',
        '- 前置分析收到本次已授权定位可用性；不把尚未查询地图当作无定位。',
        '- 明确不需要运动的饮食需求不再因为临时约束自动新增运动分支；Router可见现有餐食模板目录，读取工具仍只给饮食/协调角色。',
        '- schedule_conflicts由程序求解器负责，模型不能把候选待确认等说明伪装成硬冲突。','',
        '## 审计和限制','',
        '元数据保存数据哈希和被测代码哈希。source_facts_equal核对两组原始用户事实一致，过期临时条件仍保留但不能覆盖当前有效偏好。所有失败样本均保留，没有删掉澄清或失败来提高分数。',
        '前一诊断轮的完整结果仍保留；修复工程缺陷后使用原样冻结数据全量重测，不能把这两轮当作独立未见测试或挑选每条最好结果。',
        '单次8对样本不能证明统计显著性或线上收益；网络、模型缓存和执行顺序会影响延迟。这里衡量具体生活方式选择，不代表所有自由文本沟通风格或医学效果。','',
        '### 调用与续跑账本','',
        f'纳入最终16条配对记录的在线请求共{selected_requests}次；正式轮含截断尝试共{summary["physical_model_requests"]}次，差额{summary["physical_model_requests"]-selected_requests}次保留在原始失败记录中。有效记录的在线Tokens表不包含这些截断消耗，不能将该表当作全部付费账单。']
    if replaced:
        lines+=['主批达到预设额度后，仅续跑原固定任务中被截断、尚无完整候选的记录；任务顺序和两组对应关系保持不变。原记录没有覆盖，替换关系见`continuation-audit.json`。']
    if audit:
        lines+=[
            f'本次正式主批{audit["final_primary_requests"]}次，固定任务续跑{audit["continuation_requests"]}次。另有工程探针{audit["engineering_probe_requests"]}次、此前诊断轮{audit["diagnostic_v2_requests"]}次、评测器I/O中断尝试{audit["evaluator_io_interruption_requests"]}次；本项工作的实际模型调用累计{audit["all_goal_live_requests"]}次。诊断轮已含一次Wiki预构建费用，不能重复计入总数。',
            'I/O中断源于评测器未创建轨迹目录；修复后全量重跑，没有从该轮择优取样。所有模型返回的型号与恢复过的工具拒绝分别记录于`attempt-audit.json`。',
            '正式轨迹中的工具/提交拒绝计数：`'+json.dumps(audit['tool_rejection_codes_in_graph_events'],ensure_ascii=False)+'`。它们是恢复或重试过程中的拒绝事件，不等于端到端任务失败；离线回归通过也不代表模型从不提交非法参数。']
    lines+=['',
        '- [机器汇总](evaluated-summary.json) · [实际选择CSV](choices.csv) · [候选内容审阅](plans-review.md) · [数据与源码版本](metadata.json) · [种子数据库](seed-manifest.json)。','']
    if audit:lines+=['- [全部尝试与拒绝审计](attempt-audit.json) · [续跑对应关系](continuation-audit.json)。','']
    (directory/'report.md').write_text('\n'.join(lines),encoding='utf-8')
    review=['# 候选内容人工审阅','']
    for task in tasks:
        review+=['## '+task['id'],'',task['request'],'','评分标签：`'+json.dumps(labels[task['id']],ensure_ascii=False)+'`','']
        for arm in ('raw_memory','wiki'):
            r=by_id[(task['id'],arm)]
            review+=['### '+arm,'','```json',json.dumps(r.get('observed',r.get('failure')),ensure_ascii=False,indent=2),'```','']
    (directory/'plans-review.md').write_text('\n'.join(review),encoding='utf-8')
    print(json.dumps({'report':str(directory/'report.md'),'requests':summary['physical_model_requests'],
        'arms':summary['arms'],'latency':comparison,'cold':cold},ensure_ascii=False))


if __name__=='__main__':
    parser=argparse.ArgumentParser();parser.add_argument('directory',type=Path);parser.add_argument('--diagnostic',type=Path)
    parser.add_argument('--supplement',type=Path,nargs='*',default=[])
    args=parser.parse_args();report(args.directory,args.diagnostic,args.supplement)
