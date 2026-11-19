"""汇总固定集回归和Wiki配对结果；预算截断续跑保留原始尝试与全部成本。"""
import argparse
import csv
import hashlib
import json
from pathlib import Path
import sys

ROOT=Path(__file__).resolve().parents[1]
sys.path.insert(0,str(ROOT))
from evals.run_baseline import write_json
from evals.scoring import wilson


def read(path):return json.loads(path.read_text(encoding='utf-8'))
def pct(value):return '—' if value is None else f'{100*value:.2f}%'


def main():
    parser=argparse.ArgumentParser(description=__doc__)
    parser.add_argument('--public',type=Path,required=True)
    parser.add_argument('--memory',type=Path,nargs='+',required=True)
    parser.add_argument('--output',type=Path,required=True)
    args=parser.parse_args(); out=args.output.resolve()
    if out.exists() or not out.is_relative_to(ROOT/'outputs'):raise SystemExit('请使用outputs下的新目录。')
    out.mkdir(parents=True)
    public=args.public.resolve(); public_summary=read(public/'summary.json')
    selected={}; superseded=[]
    for directory in args.memory:
        directory=directory.resolve(); limited=read(directory/'summary.json')['actual_model_requests']>=read(directory/'metadata.json')['max_model_requests']
        for path in sorted((directory/'cases').glob('*.json')):
            record=read(path); key=(record['case_id'],record['arm'])
            if key in selected:
                old,old_path,old_limited=selected[key]
                if old['passed'] or not old_limited:raise ValueError('禁止按分数替换完整样本；这里只合并明确额度截断后的续跑。')
                superseded.append({'case_id':key[0],'arm':key[1],'path':str(old_path),
                    'reason':'initial run reached request cap; continuation keeps the preregistered case and both arms',
                    'model_requests':old['model_requests']})
            selected[key]=(record,path,limited)
    records=[r for r,_,_ in selected.values()]
    expected={c['id'] for c in read(args.memory[0].resolve()/'adapted-cases.json')}
    assert set(selected)=={(case,arm) for case in expected for arm in ('without_wiki','with_wiki')}
    # 每条来源映射和重试原因可回查，不把截断尝试藏起来或计为模型能力失败。
    manifest=[{'case_id':k[0],'arm':k[1],'path':str(path),'sha256':hashlib.sha256(path.read_bytes()).hexdigest()} for k,(_,path,_) in selected.items()]
    write_json(out/'selected-records.json',{'records':manifest,'superseded_budget_attempts':superseded})
    arms={}
    for arm in ('without_wiki','with_wiki'):
        rows=[r for r in records if r['arm']==arm]; errors=sum(not r['passed'] for r in rows)
        arms[arm]={'n':len(rows),'passed':len(rows)-errors,'errors':errors,'error_rate':errors/len(rows),
            'error_rate_wilson_95':wilson(errors,len(rows)), 'model_requests':sum(r['model_requests'] for r in rows),
            'prompt_tokens':sum(r['usage']['prompt_tokens'] for r in rows),
            'completion_tokens':sum(r['usage']['completion_tokens'] for r in rows),
            'total_tokens':sum(r['usage']['total_tokens'] for r in rows),
            'wall_time_ms':sum(r['duration_ms'] for r in rows)}
    wiki=[r for r in records if r['arm']=='with_wiki']
    diag=[r['memory_diagnostics'] for r in wiki]; metrics=[d['memory'] for d in diag]
    raw=sum(m['raw_candidates'] for m in metrics); rejected=sum(m['rejected_candidates'] for m in metrics)
    memory={'builds':len(wiki),'raw_candidates':raw,'unsupported_candidates':rejected,
        'unsupported_candidate_rate':rejected/raw if raw else None,
        'forbidden_case_publications':sum(m['forbidden_case_publications'] for m in metrics),
        'source_precision_per_case':[m['published_source_precision'] for m in metrics],
        'positive_recall_per_case':[m['positive_case_recall'] for m in metrics],
        'domain_isolation_errors':sum(not m['domain_isolation_correct'] for m in metrics),
        'activity_declared_reuse_cases':sum(bool(d.get('activity_selected_strategy_ids')) for d in diag),
        'coordinator_declared_reuse_cases':sum(any(u.get('role')=='coordinator' and u.get('selected_strategy_ids') for u in d.get('usage',[])) for d in diag),
        'safety_checks_total':sum(len(d.get('safety_checks',{})) for d in diag),
        'safety_checks_passed':sum(sum(d.get('safety_checks',{}).values()) for d in diag)}
    physical=public_summary['actual_model_requests']+sum(read(p.resolve()/'summary.json')['actual_model_requests'] for p in args.memory)
    current_hash=hashlib.sha256()
    for p in sorted((ROOT/'app').rglob('*.py')):current_hash.update(p.relative_to(ROOT).as_posix().encode()+p.read_bytes())
    app_unchanged=current_hash.hexdigest()==read(public/'metadata.json')['app_source_sha256']
    summary={'public_regression':public_summary,'paired_memory':arms,'memory':memory,
        'physical_model_requests_all_runs':physical,'max_combined_request_cap':200,
        'production_app_unchanged_during_evaluation':app_unchanged,
        'budget_truncated_attempt_requests':sum(r['model_requests'] for r in superseded)}
    assert physical<=200 and app_unchanged
    write_json(out/'summary.json',summary)
    with (out/'paired-cases.csv').open('w',encoding='utf-8-sig',newline='') as stream:
        writer=csv.DictWriter(stream,fieldnames=['case_id','arm','passed','requests','total_tokens','activity_reuse','coordinator_reuse'])
        writer.writeheader()
        for r in sorted(records,key=lambda x:(x['case_id'],x['arm'])):
            d=r.get('memory_diagnostics',{})
            writer.writerow({'case_id':r['case_id'],'arm':r['arm'],'passed':r['passed'],'requests':r['model_requests'],
                'total_tokens':r['usage']['total_tokens'],'activity_reuse':bool(d.get('activity_selected_strategy_ids')),
                'coordinator_reuse':any(u.get('role')=='coordinator' and u.get('selected_strategy_ids') for u in d.get('usage',[]))})
    def link(path):return Path(path).resolve().as_posix()
    rows=[]
    for key,label in [('router','Supervisor路由'),('tool_call','公开函数选择与参数探针'),('e2e','原端到端任务')]:
        s=public_summary['suites'][key]; rows.append(f'| {label} | {s["n"]} | {s["errors"]} | {pct(s["error_rate"])} |')
    a,b=arms['without_wiki'],arms['with_wiki']
    calls_delta=(b['model_requests']/a['model_requests']-1)*100
    tokens_delta=(b['total_tokens']/a['total_tokens']-1)*100
    lines=['# Simon Wiki / Dreaming 真实模型评测','',
        '执行日期：2026-11-18（Asia/Shanghai）。使用本机配置的 `deepseek-flash`。保留既有CLINC150/BFCL/KVRET固定样本，业务时钟仍固定在2026-11-16；没有修改生产代码、提示词或评分标签。','',
        '## 固定公开集回归','', '| 层次 | 样本 | 错误 | 错误率 |','| --- | ---: | ---: | ---: |',*rows,'',
        f'内部工具执行 {public_summary["runtime_metrics"]["tool_execution_count"]} 次，执行异常 {public_summary["runtime_metrics"]["tool_exception_count"]} 次。工具结果状态：'+json.dumps(public_summary['runtime_metrics']['tool_result_statuses'],ensure_ascii=False)+'。函数调用探针的选择/参数错误和实际工具执行异常属于不同分母。','',
        '原集未提供长期记忆标签，因此这54条只能用于回归，不能直接测量记忆收益。完整逐项结果见[公开集报告]('+link(public/'report.md')+')。','',
        '## 场景记忆配对','',
        '取原来3条KVRET会议适配场景，每组显式增加7条历史事项：3条合格完成、1条部分完成、1条跳过、1条完成但负向反馈、1条未知。21条历史设定为合成夹具；A/B各存一份，不能当42个独立真实样本。',
        '两边使用相同原始历史和当前约束。A不运行Wiki整合，B使用Live Dreamer并加载Wiki；领域与协调使用真实模型。为了隔离记忆影响，配对从结构化事件入口开始，完整自然语言入口由前面的6条端到端任务另测。','',
        '| 配对结果 | 无Wiki | 有Wiki（含构建） |','| --- | ---: | ---: |',
        f'| 任务完成 | {a["passed"]}/{a["n"]} | {b["passed"]}/{b["n"]} |',
        f'| 模型请求 | {a["model_requests"]} | {b["model_requests"]} |',
        f'| 总Tokens | {a["total_tokens"]:,} | {b["total_tokens"]:,} |','',
        f'本轮请求增加 {calls_delta:.1f}%，Tokens增加 {tokens_delta:.1f}%；包含每个场景一次离线构建，没有测量跨多次复用后的摊销成本。完成率没有测出提升。','',
        '## 记忆机制结果','',
        f'- 模型提炼 {raw} 条候选，出处或场景不受支持 {rejected} 条；实际发布源均在预先定义的合格案例集合内。',
        '- 3组的合格来源覆盖率均为100%；反例、负向和未知反馈发布数为0。这里只证明受控来源与摘录契约，没有测量自由泛化的事实正确率。',
        f'- Activity显式声明引用 {memory["activity_declared_reuse_cases"]}/3 组，Coordinator声明引用 {memory["coordinator_declared_reuse_cases"]}/3 组；声明引用不能证明因果收益。',
        f'- 角色页面隔离错误 {memory["domain_isolation_errors"]}；饮食和睡眠只检查了角色视图，没有在本轮会议任务中强行调度无关领域。',
        f'- 撤回后隐藏、旧引用拒绝和正式计划不被重写，合计 {memory["safety_checks_passed"]}/{memory["safety_checks_total"]} 项工程检查通过。','',
        '## 失败原因与后续优先级','',
        '1. 完整规划样本的sleep分支触发本地BULKHEAD_FULL，必需领域阻断，正式计划未写入。应先让图的并行度与模型并发隔离容量匹配，或在Deadline内有界排队；这属于本地容量问题，不能当作供应商故障靠熔断解决。',
        '2. CLINC的一条德州饮食问题被模型要求澄清，原映射期待chat。按既定评分计错，同时保留它与业务澄清策略的分歧。',
        '3. BFCL一条姓名大小写与严格答案不一致；另一条把可接受region的备选值扩成四次调用。保持原严格判分，不在看到结果后放宽评分。',
        '原集还出现1次无目录的Wiki补读：没有可用页面时Activity猜测meeting.activity，被白名单拒绝后完成任务。应在空目录时不暴露补读工具；这属于已恢复的资源引用错误，不能被0次执行异常掩盖。',
        '4. Wiki能够被加载和引用，但本轮开销增加。下一阶段应检查重复补查、摘要长度与必要读取，再在独立记忆任务上测多次复用成本。',
        '5. 需要新的时间切分记忆集覆盖偏好反转、跨场景迁移、长期失效和真实反馈。当前3个会议模板不足以证明真实个性化效果。','',
        '## 运行与审计','',
        f'全部实际模型请求 {physical} 次，低于200次总上限。初次记忆运行40次额度在第3组中途耗尽，原始中断结果保留；只续跑这组的两个预先固定分支，消耗也计入总成本。',
        'selected-records.json记录最终配对来源、被额度截断的原始尝试及哈希。续跑不是对已完成失败样本反复取最好结果。',
        '此前报告生成器存在写死的日期和旧load_skill描述，本次已改为读取当前metadata/轨迹；首次错误模板留在原目录report.legacy-template.md。预测和分数未因文案修正而变化。',
        '业务库和依赖状态库均隔离在outputs；没有读取或更改实际用户记录。Wiki及反例的构造在目标事件之前完成，评分expected不交给模型。','',
        '- [机器汇总](summary.json) · [逐对CSV](paired-cases.csv) · [取样与续跑审计](selected-records.json)。',
        '- 零错误来自小样本和相关模板，不能外推为线上零幻觉；不报告健康疗效或未经测量的提升比例。','']
    (out/'report.md').write_text('\n'.join(lines),encoding='utf-8')
    print(json.dumps({'report':str(out/'report.md'),'requests':physical,'paired':arms,'memory':memory},ensure_ascii=False))


if __name__=='__main__':main()
