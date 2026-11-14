"""四批运行时故障评测，保留逐例断言、观察、时间轨迹与源码指纹。"""
import argparse
from collections import Counter
from datetime import datetime
import hashlib
import json
from pathlib import Path
import sys
import time
import unittest

ROOT=Path(__file__).resolve().parents[1]
sys.path.insert(0,str(ROOT))
sys.path.insert(0,str(ROOT/'tests'))
import test_resilience
from app.config import settings


PHASES={
    'Phase1ClassificationTests':'错误分类、请求重试与额度计量',
    'Phase2DeadlineTests':'分层期限、取消、租约与恢复',
    'Phase3DegradationTests':'部分成功、业务降级与提交安全',
    'Phase4CircuitTests':'依赖熔断、限流与并发隔离',
}


def write(path,value):
    path.parent.mkdir(parents=True,exist_ok=True)
    path.write_text(json.dumps(value,ensure_ascii=False,indent=2),encoding='utf-8')


def fingerprint():
    files=sorted([*ROOT.glob('app/**/*.py'),*ROOT.glob('tests/*.py'),*ROOT.glob('evals/*.py')])
    return {str(path.relative_to(ROOT)).replace('\\','/'):hashlib.sha256(path.read_bytes()).hexdigest() for path in files}


class RecordedResult(unittest.TestResult):
    def __init__(self,directory,repetition):
        super().__init__();self.directory=directory;self.repetition=repetition;self.rows=[];self.current={}

    def startTest(self,test):
        super().startTest(test)
        self.current={'id':test.id().split('.',1)[1],'phase':test.__class__.__name__,
                      'repetition':self.repetition,'passed':True,'started':time.perf_counter()}

    def addError(self,test,error):
        super().addError(test,error);self.current.update(passed=False,error_type=error[0].__name__,
                                                       error=self._exc_info_to_string(error,test))

    def addFailure(self,test,error):
        super().addFailure(test,error);self.current.update(passed=False,error_type=error[0].__name__,
                                                         error=self._exc_info_to_string(error,test))

    def addSkip(self,test,reason):
        super().addSkip(test,reason);self.current.update(passed=False,skipped=reason)

    def addSubTest(self,test,subtest,error):
        super().addSubTest(test,subtest,error)
        if error:self.current.update(passed=False,error=self._exc_info_to_string(error,test))

    def stopTest(self,test):
        row=self.current
        row['test_wall_seconds']=round(time.perf_counter()-row.pop('started'),6)
        row['observations']=getattr(test,'observations',{})
        events=getattr(test,'events',[])
        row['trace_events']=len(events)
        row['trace_counts']=dict(Counter(item['event'] for item in events))
        slug=hashlib.sha256((row['id']+str(self.repetition)).encode()).hexdigest()[:16]
        write(self.directory/'cases'/(slug+'.json'),row)
        write(self.directory/'traces'/(slug+'.json'),events)
        self.rows.append(row.copy())
        super().stopTest(test)


def main():
    parser=argparse.ArgumentParser()
    parser.add_argument('--output',type=Path,required=True)
    parser.add_argument('--repetitions',type=int,default=3)
    args=parser.parse_args()
    if not 1<=args.repetitions<=10:raise SystemExit('重复次数必须为1至10。')
    directory=args.output.resolve()
    if directory.exists():raise SystemExit('输出目录已存在，请指定新目录以保留历史实验。')
    directory.mkdir(parents=True)
    before=fingerprint()
    # 仅快照Python源码，不读取.env、密钥或业务数据。
    for relative in before:
        target=directory/'source-snapshot'/relative
        target.parent.mkdir(parents=True,exist_ok=True)
        target.write_bytes((ROOT/relative).read_bytes())
    rows=[]
    for repetition in range(1,args.repetitions+1):
        suite=unittest.TestSuite(unittest.defaultTestLoader.loadTestsFromTestCase(getattr(test_resilience,name)) for name in PHASES)
        result=RecordedResult(directory,repetition)
        suite.run(result);rows.extend(result.rows)
        print(f'round={repetition}; cases={len(result.rows)}; failed={sum(not row["passed"] for row in result.rows)}',flush=True)
    phase_rows=[]
    for key,name in PHASES.items():
        items=[row for row in rows if row['phase']==key]
        failed=sum(not row['passed'] for row in items)
        phase_rows.append({'phase':key,'name':name,'unique_cases':len(items)//args.repetitions,
                           'evaluations':len(items),'failed':failed,
                           'assertion_pass_rate':(len(items)-failed)/len(items)})
    budget_names=['task_timeout_seconds','finalization_reserve_seconds','control_timeout_seconds','mcp_batch_timeout_seconds','role_timeout_seconds','dependency_timeout_seconds','tool_timeout_seconds',
                 'model_attempt_timeout_seconds','external_attempt_timeout_seconds','dependency_max_attempts',
                 'retry_base_seconds','dependency_max_inflight','circuit_failure_threshold','circuit_cooldown_seconds']
    summary={'created_at':datetime.now().astimezone().isoformat(),'repetitions':args.repetitions,
             'unique_cases':len(rows)//args.repetitions,'evaluations':len(rows),'failed':sum(not row['passed'] for row in rows),
             'phases':phase_rows,'configured_budgets':{name:getattr(settings,name) for name in budget_names},
             'source_unchanged_during_evaluation':before==fingerprint(),
             'external_api_requests':0,'paid_model_requests':0,
             'scope':'Injected deterministic dependency responses, real short wall-clock deadlines, isolated SQLite and an actual killed subprocess.',
             'limits':['Assertion pass rate is not production task success or model accuracy.',
                       'Repeated deterministic cases are correlated, not independent statistical samples.',
                       'Pure retry-policy tests use a virtual clock; deadline and cancellation integration tests use real time.',
                       'test_wall_seconds includes fixture setup and cleanup and is not product request latency.',
                       'Backup model transport is simulated; real backup credentials and model quality are not validated.']}
    write(directory/'summary.json',summary)
    write(directory/'source-manifest.json',before)
    write(directory/'cases.json',rows)
    baseline=ROOT/'outputs/evaluation/fault-boundaries-20261114/observations.json'
    write(directory/'historical-boundary-reference.json',json.loads(baseline.read_text('utf-8')) if baseline.exists() else {'status':'not_available'})
    lines=['# Simon四批故障注入评测','',f'独立场景 {summary["unique_cases"]} 个，各重复 {args.repetitions} 轮，共 {len(rows)} 次检查，未通过 {summary["failed"]} 次。',
           '','这是限定故障场景下的工程断言检查，不是生产错误率或真实模型效果评测。','',
           '| 批次 | 场景 | 执行 | 未通过 |','| --- | ---: | ---: | ---: |']
    lines += [f'| {row["name"]} | {row["unique_cases"]} | {row["evaluations"]} | {row["failed"]} |' for row in phase_rows]
    lines += ['','## 时间传播与提交边界','',
              '- 单次请求超时：仅在依赖剩余预算允许时重试；依赖总预算不刷新。',
              '- 依赖超时：父角色仍有预算时可切换备用依赖；角色/任务超时禁止借备用源延长执行。',
              '- 单工具或工具批次局部超时：保留已完成项，反馈缺失，其他工具在剩余预算内继续。',
              '- 必需领域失败/超时：保留其他草稿，阻断候选；辅助复盘失败可明确降级。',
              '- 全任务超时/取消：停止后续协调与提交；不能强杀的线程保留并发名额，迟到业务写入回滚。',
              '- 租约回收：旧代次不能进入handler或修改新代次状态；进程退出后依赖持久回执与幂等恢复。',
              '- 已在取消/超时之前完成的提交不会被虚构为回滚；结果回执单独核对。',
              '','## 检查方式','',
              '`cases.json` 保存逐例观察与断言结果；`traces/` 保存Scope、请求、退避和熔断事件。',
              '`source-manifest.json` 固定本轮源码；`historical-boundary-reference.json` 保留改造前边界观察。',
              '历史探针与本轮扩展场景并非统一统计样本，不计算一个前后混合错误率。','',
              '真实API调用为0；没有据此证明真实备用模型质量、天气准确率或健康效果。']
    (directory/'report.md').write_text('\n'.join(lines)+'\n',encoding='utf-8')
    print(json.dumps({'output':str(directory),'evaluations':len(rows),'failed':summary['failed'],'phases':phase_rows},ensure_ascii=False),flush=True)
    return 0 if summary['failed']==0 and summary['source_unchanged_during_evaluation'] else 1


if __name__=='__main__':raise SystemExit(main())
