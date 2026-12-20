"""Offline scoring of public Natural Plan calendar prompts and cached DeepSeek outputs."""
from math import comb
from benchmark.evaluate_calendar_scheduling import compute_solve_rate
from calendar_tool import parse
from deepseek_calendar import ROOT, read, responses, sample
from harness import verify
from rolling_replay import save


def predict():
    questions,first=sample()
    parsed={k:parse(q["prompt"]) for k,q in questions.items()}
    failures={k for k in first if parsed[k].issue(first[k]["answer"])}
    initial_model=next(iter(first.values()))
    model=(initial_model["requested"],initial_model["model"])
    generic=responses("results/calendar_generic.jsonl",failures,model)
    specific=responses("results/calendar_conflict.jsonl",failures,model)
    answer=[]
    for k,tool in parsed.items():
        baseline=next(tool.candidates(),"")
        answer.append(dict(key=k,method="solver_all",value=baseline,source="solver",issue=""))
        if k not in first:
            continue
        initial=first[k]["answer"]
        reason=tool.issue(initial)
        for name,retry in (("raw",{}),("generic",generic),("conflict",specific)):
            candidate=retry[k]["answer"] if k in retry else initial
            answer.append(dict(key=k,method=name,value=candidate,source="retry" if k in retry else "initial",
                               issue=tool.issue(candidate)))
        for name,retry in (("verify_repair",None),("full",lambda old,why:specific[k]["answer"])):
            decision=verify(tool,initial,retry)
            answer.append(dict(key=k,method=name,value=decision.value,source=decision.source,issue=reason))
        answer.append(dict(key=k,method="solver_sample",value=baseline,source="solver",issue=""))
    return answer


def main():
    rows=predict()
    gold=read("benchmark/answers.jsonl")
    if gold.keys() != {r["key"] for r in rows}:
        raise ValueError("reference keys differ from the prediction set")
    for r in rows:
        target=gold[r["key"]]["gold"]
        r["correct"]=int(compute_solve_rate([r["value"]],[target]))
        r["days"]=gold[r["key"]]["days"]
    save("calendar_scores.csv",rows)
    lines=["# Natural Plan · Calendar Scheduling","","每题使用公开零样本题面，按原始评测脚本比对星期和起止时间。前六行使用相同 100 题。最后一行仅跑模板约束求解器。","",
           "| 方法 | 命中 | 单天 | 多天 | API 响应数 | 输入 Token | 输出 Token | 规则生成答案 |",
           "|---|---:|---:|---:|---:|---:|---:|---:|"]
    scores={}
    for name in ("raw","generic","conflict","verify_repair","full","solver_sample","solver_all"):
        rs=[r for r in rows if r["method"]==name]
        scores[name]={r["key"]:r["correct"] for r in rs}
        calls=[] if name.startswith("solver") else list(read("results/calendar_deepseek.jsonl").values())
        if name in ("generic","conflict","full"):
            calls.extend(read("results/calendar_"+("generic" if name=="generic" else "conflict")+".jsonl").values())
        def hits(group):
            return f"{sum(r['correct'] for r in group)}/{len(group)}"
        a,b=[sum(r["usage"][k] for r in calls) for k in ("prompt_tokens","completion_tokens")]
        lines.append(f"| {name} | {hits(rs)} | {hits([r for r in rs if r['days']=='1'])} | {hits([r for r in rs if r['days']!='1'])} | {len(calls)} | {a} | {b} | {sum(r['source']=='solver' for r in rs)} |")
    lines.extend(["","同一批首轮结果在各方法间复用。重试只针对被题面约束检查拒绝的回答。Token 按单独运行该方法所需的成功响应累加。",""])
    for left,right in (("raw","conflict"),("generic","conflict"),("raw","verify_repair"),
                       ("solver_sample","verify_repair")):
        a,b=scores[left],scores[right]
        gain=sum(a[k]<b[k] for k in a)
        loss=sum(a[k]>b[k] for k in a)
        n=gain+loss
        p=min(1.,2*sum(comb(n,i) for i in range(min(gain,loss)+1))/2**n)
        lines.append(f"- {left} → {right}，改对 {gain}，改错 {loss}，配对双侧精确检验 p = {p:.4g}。")
    report="\n".join(lines)+"\n"
    (ROOT/"results/calendar_report.md").write_text(report,encoding="utf-8")
    print(report)


if __name__=="__main__":
    main()
