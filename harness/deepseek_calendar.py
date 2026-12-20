"""Run only on explicit request. Sends public questions to the official DeepSeek endpoint."""
import argparse
import json
import os
import random
import ssl
import sys
import time
from concurrent.futures import ThreadPoolExecutor
from pathlib import Path
from urllib.error import HTTPError, URLError
from urllib.request import Request, urlopen

ROOT=Path(__file__).resolve().parent
SEED=20261217
SYSTEM="Return one proposed meeting slot only. Use exactly the format Monday, 09:00 - 09:30 with the correct weekday, start and end. No explanation."


def subset():
    return sorted(random.Random(SEED).sample(range(1000),100))


def read(path):
    records = {}
    with (ROOT / path).open(encoding="utf-8") as stream:
        for line in stream:
            row = json.loads(line)
            key = row["key"]
            if not isinstance(key, str) or not key or key in records:
                raise ValueError(f"invalid or duplicate key in {path}")
            records[key] = row
    return records


def responses(path, expected_keys, model=None):
    rows = read(path)
    if rows.keys() != set(expected_keys):
        raise ValueError(f"unexpected evaluation subset in {path}")
    for row in rows.values():
        pair = (row["requested"], row["model"])
        if model is None:
            model = pair
        if (pair != model or row["finish"] != "stop" or not isinstance(row["answer"], str)):
            raise ValueError(f"mixed model or incomplete response in {path}")
    return rows


def sample():
    questions = read("benchmark/questions.jsonl")
    if len(questions) != 1000:
        raise ValueError("expected 1000 public questions")
    keys = list(questions)
    return questions, responses("results/calendar_deepseek.jsonl", [keys[i] for i in subset()])


def config(simon):
    if simon:
        sys.path.insert(0,str(Path(simon).resolve()))
        from app.config import settings
        key,model,base=settings.deepseek_api_key,settings.deepseek_model,settings.deepseek_base_url
    else:
        key=os.environ.get("DEEPSEEK_API_KEY")
        model=os.environ.get("DEEPSEEK_MODEL","deepseek-flash")
        base="https://api.deepseek.com"
    if not key or base.rstrip("/") not in ("https://api.deepseek.com","https://api.deepseek.com/v1"):
        raise RuntimeError("Check official endpoint and local credentials")
    return key,model,base.rstrip("/")+"/chat/completions"


def main():
    parser=argparse.ArgumentParser()
    parser.add_argument("--simon",help="Local Simon root, alternatively use DEEPSEEK_API_KEY")
    parser.add_argument("--limit",type=int,default=1,choices=range(1,101))
    parser.add_argument("--run",action="store_true",help="Allow billed requests")
    parser.add_argument("--retry",choices=["generic","conflict"])
    args=parser.parse_args()
    if not args.run:
        parser.error("Use --run to enable API requests")
    key,model,url=config(args.simon)
    raw=ROOT/"results/calendar_deepseek.jsonl"
    out=raw if not args.retry else ROOT/("results/calendar_"+args.retry+".jsonl")
    out.parent.mkdir(exist_ok=True)
    questions=[json.loads(x) for x in (ROOT/"benchmark/questions.jsonl").read_text(encoding="utf-8").splitlines()]
    done=set()
    if out.exists():
        for line in out.read_text(encoding="utf-8").splitlines():
            record=json.loads(line)
            if record["requested"]!=model:
                raise ValueError("different cached model")
            done.add(record["key"])
    todo=[questions[i] for i in subset()[:args.limit] if questions[i]["key"] not in done]
    if args.retry:
        from calendar_tool import parse
        first={r["key"]:r["answer"] for r in map(json.loads,raw.read_text(encoding="utf-8").splitlines())}
        todo=[q for q in todo if parse(q["prompt"]).issue(first[q["key"]])]
    ctx=ssl.create_default_context()
    def infer(q):
        payload=dict(model=model,temperature=0,thinking={"type":"disabled"},max_tokens=512,stream=False,
            messages=[dict(role="system",content=SYSTEM),dict(role="user",content=q["prompt"]+
                "\nRespond with ONLY the final time slot, in the form 'Weekday, HH:MM - HH:MM'. No reasoning or other text.")])
        if args.retry:
            previous=first[q["key"]]
            issue="The proposed slot violates the constraints."
            if args.retry=="conflict":
                issue=parse(q["prompt"]).issue(previous)
            payload["messages"].extend([dict(role="assistant",content=previous),
                dict(role="user",content=issue+" Recheck the full calendar. Return only one corrected slot in the same format.")])
        request=Request(url,data=json.dumps(payload).encode(),headers={"Content-Type":"application/json",
                         "Authorization":"Bearer "+key})
        start=time.perf_counter()
        try:
            with urlopen(request,timeout=45,context=ctx) as r:
                data=json.load(r)
            choice=data["choices"][0]
            return dict(key=q["key"],requested=model,model=data["model"],answer=choice["message"]["content"],
                    finish=choice["finish_reason"],usage=data["usage"],seconds=round(time.perf_counter()-start,3))
        except HTTPError as e:
            return dict(key=q["key"],error="HTTP "+str(e.code))
        except URLError as e:
            return dict(key=q["key"],error=type(e.reason).__name__)
        except Exception as e:
            return dict(key=q["key"],error=type(e).__name__)
    errors=0
    with ThreadPoolExecutor(max_workers=4) as pool,out.open("a",encoding="utf-8") as f:
        for i,row in enumerate(pool.map(infer,todo),1):
            if "error" in row:
                errors+=1
                print(row,flush=True)
            else:
                f.write(json.dumps(row,ensure_ascii=False)+"\n")
                f.flush()
                if i%10==0 or i==1:
                    print(i,len(todo),row["model"],row["answer"][:90],flush=True)
    if errors:
        raise SystemExit(f"{errors} requests did not finish")


if __name__=="__main__":
    main()
