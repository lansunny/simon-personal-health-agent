"""只重新判分已保存输出，保存审计；不重新调用模型。"""
from pathlib import Path
import json
import sys

ROOT=Path(__file__).resolve().parents[1]
sys.path.insert(0,str(ROOT))
from evals.scoring import unchanged_schedule
from evals.run_baseline import summarize,write_json


def rescore(directory):
    directory=Path(directory).resolve()
    summary_path=directory/'summary.json'
    original=json.loads(summary_path.read_text(encoding='utf-8'))
    audit_path=directory/'scoring-audit.json'
    if audit_path.exists():raise ValueError('审计已存在，不重复覆盖。')
    results=[];changes=[]
    for path in sorted((directory/'cases').glob('*.json')):
        row=json.loads(path.read_text(encoding='utf-8'))
        if row.get('kind')=='event_replan' and row.get('action'):
            action=row['action']['body']
            value=unchanged_schedule(action['before_plan'].get('sleep_schedule',[]),action['candidate'].get('sleep_schedule',[]))
            old=row['checks']['sleep_unchanged']
            if old!=value:
                changes.append({'case_id':row['case_id'],'old':{'passed':row['passed'],'sleep_unchanged':old},
                                'new':{'sleep_unchanged':value},'reason':'忽略补充默认execution_status=scheduled的视图元数据；所有原有字段与窗口仍逐项比较。'})
                row['initial_scoring']={'passed':row['passed'],'checks':dict(row['checks'])}
                row['checks']['sleep_unchanged']=value;row['passed']=all(row['checks'].values())
                row['outcome']='completed' if row['passed'] else 'failed';row['scoring_version']='1.1'
                write_json(path,row)
        results.append(row)
    write_json(audit_path,{'original_summary':original,'changes':changes,'model_calls_for_rescore':0,'predictions_modified':False})
    updated={**original,'suites':summarize(results),'scoring_version':'1.1','scoring_audit':'scoring-audit.json'}
    write_json(summary_path,updated)
    return updated


if __name__=='__main__':print(json.dumps(rescore(sys.argv[1]),ensure_ascii=False))
