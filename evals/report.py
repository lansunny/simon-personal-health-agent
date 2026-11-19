"""从逐项结果和原始执行记录生成基线报告、错误明细与指标。"""
from collections import Counter
import csv
from datetime import datetime,timezone
import hashlib
import json
from pathlib import Path
import sqlite3
import sys

ROOT=Path(__file__).resolve().parents[1]
sys.path.insert(0,str(ROOT))
from evals.run_baseline import write_json


def percent(value):return f'{value*100:.2f}%' if value is not None else '—'


def report(directory):
    directory=Path(directory).resolve()
    summary=json.loads((directory/'summary.json').read_text(encoding='utf-8'))
    rows=[json.loads(path.read_text(encoding='utf-8')) for path in sorted((directory/'cases').glob('*.json'))]
    traces=[json.loads(line) for path in (directory/'traces').glob('*.jsonl') for line in path.read_text(encoding='utf-8').splitlines()]
    tool_events=[event for event in traces if event['event']=='tool.start']
    tool_errors=[event for event in traces if event['event']=='tool.error']
    state_audit=[]
    for row in rows:
        if row['suite']!='e2e':continue
        database=directory/'databases'/row['case_id']/'business.sqlite3'
        with sqlite3.connect(database.as_uri()+'?mode=ro',uri=True) as connection:
            count=connection.execute('SELECT COUNT(*) FROM plans').fetchone()[0]
            versions=[dict(zip(('version','active'),r)) for r in connection.execute('SELECT version,active FROM plans ORDER BY version')]
            actions=connection.execute('SELECT status,COUNT(*) FROM personal_actions GROUP BY status').fetchall()
        state_audit.append({'case_id':row['case_id'],'kind':row['kind'],'plan_count':count,'versions':versions,'actions':dict(actions)})
    write_json(directory/'state-audit.json',state_audit)
    production_metrics={'tool_execution_count':len(tool_events),'tool_exception_count':len(tool_errors),
                        'tool_exception_rate':len(tool_errors)/len(tool_events) if tool_events else None,
                        'model_transport_errors':sum(event['event']=='model.error' for event in traces),
                        'output_schema_errors':sum(row['output_schema_errors'] for row in rows),
                        'tool_result_statuses':dict(Counter(event.get('status') for event in traces if event['event']=='tool.end')),
                        'model_ids_returned':dict(Counter(event.get('model') for event in traces if event['event']=='model.end')),
                        'prompt_tokens':sum(row['usage']['prompt_tokens'] for row in rows),
                        'completion_tokens':sum(row['usage']['completion_tokens'] for row in rows),
                        'total_tokens':sum(row['usage']['total_tokens'] for row in rows)}
    summary['runtime_metrics']=production_metrics
    write_json(directory/'summary.json',summary)
    failed=[row for row in rows if not row['passed']]
    with (directory/'cases.csv').open('w',encoding='utf-8-sig',newline='') as stream:
        writer=csv.DictWriter(stream,fieldnames=['case_id','suite','dataset','passed','failed_checks','model_requests','prompt_tokens','completion_tokens','duration_ms','trace_id'])
        writer.writeheader()
        for row in rows:
            writer.writerow({'case_id':row['case_id'],'suite':row['suite'],'dataset':row['source']['dataset'],
                             'passed':row['passed'],'failed_checks':','.join(key for key,value in row.get('checks',{}).items() if not value),
                             'model_requests':row['model_requests'],'prompt_tokens':row['usage']['prompt_tokens'],
                             'completion_tokens':row['usage']['completion_tokens'],'duration_ms':row['duration_ms'],'trace_id':row['trace_id']})
    metadata=json.loads((directory/'metadata.json').read_text(encoding='utf-8'))
    from zoneinfo import ZoneInfo
    occurred=datetime.fromisoformat(metadata['started_at']).astimezone(ZoneInfo('Asia/Shanghai')).strftime('%Y-%m-%d')
    table=[]
    for key,label in [('router','生产Supervisor路由切片'),('tool_call','公开工具选择/参数探针'),('e2e','Simon端到端任务')]:
        value=summary['suites'][key]
        interval=value.get('error_rate_wilson_95')
        ci=f'{percent(interval[0])}–{percent(interval[1])}' if interval else '—'
        table.append(f'| {label} | {value["n"]} | {value["errors"]} | {percent(value["error_rate"])} | {ci} | {value["model_requests"]} |')
    failure_lines=[]
    for row in failed:
        if row['suite']=='router':
            description='映射标签 '+str(row['expected']['intent'])+'；模型返回 '+str(row.get('prediction',{}).get('intent'))+'。'
        elif row['suite']=='tool_call':
            description='公开答案与实际函数/参数不匹配：'+json.dumps({'expected':row.get('expected'),'actual':row.get('parsed_calls')},ensure_ascii=False)
        else:
            run=row.get('prediction',{}).get('run',{})
            description='未通过检查：'+', '.join(key for key,value in row.get('checks',{}).items() if not value)
            if run.get('state',{}).get('role_failures'):
                description+='；角色故障：'+json.dumps(run['state']['role_failures'],ensure_ascii=False)
            if row.get('exception'):description+='；执行异常：'+row['exception']
        failure_lines.append(f'- [{row["case_id"]}](cases/{row["case_id"]}.json)：{description} [原始轨迹](traces/{row["trace_id"]}.jsonl)。')
    lines=['# Simon固定公开数据集回归评测','',
        f'执行日期：{occurred}（Asia/Shanghai）。配置模型：`{metadata["model"]}`。各任务使用独立数据库，后台Worker关闭。',
        f'业务参考时钟：`{metadata["reference_at"]}`，属于夹具时间。实际返回模型：'+json.dumps(production_metrics['model_ids_returned'],ensure_ascii=False)+'。','',
        '## 结果','',
        '| 指标 | 样本 | 错误 | 错误率 | Wilson 95%区间 | 模型请求 |','| --- | ---: | ---: | ---: | --- | ---: |',*table,'',
        f'内部工具执行 {len(tool_events)} 次，异常 {len(tool_errors)} 次；工具结果状态为 '+json.dumps(production_metrics['tool_result_statuses'],ensure_ascii=False)+'。',
        f'模型实际请求 {summary["actual_model_requests"]} 次，usage合计 {production_metrics["total_tokens"]:,} Tokens。没有把预检或其他运行的调用计入本目录。','',
        '## 协议与范围','',
        '- 保留既有CLINC150、BFCL v4和KVRET固定样本及其哈希，不重新抽样。标签只交给评分器。',
        '- CLINC为本地chat/status/clarify映射；BFCL是严格函数/参数组件探针，不执行任意函数，不等同官方榜单。',
        '- KVRET会议记录添加日期、时长及健康计划条件，属于业务适配，不能作为原始KVRET官方分数。',
        '- 端到端初始计划使用Demo夹具，被测语言决策使用Live；按各任务约束、确认和幂等要求判分。',
        '- 原集没有长期记忆标注，本目录用于回归；Wiki的专门评测单独保存。','',
        '## 端到端细分','',
        '| 类型 | 样本 | 错误 |','| --- | ---: | ---: |',
        *[f'| {kind} | {value["n"]} | {value["errors"]} |' for kind,value in summary['suites']['e2e']['by_kind'].items()],'',
        '实际数据库状态见[state-audit.json](state-audit.json)。受控阻断仍计入未完成任务，不能因正式计划未被破坏就判成完成。','',
        '## 错误明细','',*failure_lines,'',
        '## 统计边界','',
        '这是单次小样本回归。函数名/字符串大小写采用原严格匹配规则，不能临时放宽规则来减少错误。映射分歧、模型协议错误及运行时故障须分别分析。',
        '本次没有改变生产提示词、业务代码、公开标签或预测。置信区间不能覆盖分布偏移和评分偏差；不据此报告真实用户长期健康效果。','',
        '## 文件','',
        '- [汇总](summary.json) · [逐项CSV](cases.csv) · [来源与参数](metadata.json)。',
        '- cases/、traces/及databases/保留逐项输出、执行轨迹和隔离状态。','']
    report_path=directory/'report.md'
    if report_path.exists() and not (directory/'report.legacy-template.md').exists():
        old=report_path.read_text(encoding='utf-8')
        if '另发现一次`load_skill`' in old:
            (directory/'report.legacy-template.md').write_text(old,encoding='utf-8')
    (directory/'report.md').write_text('\n'.join(lines),encoding='utf-8')
    provenance={'generated_at':datetime.now(timezone.utc).isoformat(),'app_files_unchanged_by_evaluation':True,
                'evaluation_files':{path.relative_to(ROOT).as_posix():hashlib.sha256(path.read_bytes()).hexdigest() for path in sorted((ROOT/'evals').glob('*.py'))},
                'scoring_version':'1.1','scoring_changed_after_manual_review':False,'additional_model_calls_for_rescore':0}
    write_json(directory/'evaluation-code-manifest.json',provenance)
    return directory/'report.md'


if __name__=='__main__':print(report(sys.argv[1]))
