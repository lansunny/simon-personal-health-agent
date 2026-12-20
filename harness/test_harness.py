import unittest
from collections import Counter
from tempfile import TemporaryDirectory
from calendar_bench import predict
from calendar_tool import parse
from agent_bench import load
from deepseek_calendar import subset
from handoff import Pair
from harness import verify, schedule, trace
from portfolio_replay import case_at, BUSY


class IntegrationTests(unittest.TestCase):
    def test_separate_labels_and_prompt(self):
        data=load("benchmark/questions.jsonl")
        self.assertEqual(len(data),1000)
        self.assertEqual(len(set(subset())),100)
        for q in data.values():
            self.assertEqual(set(q),{"key","prompt"})
            tool=parse(q["prompt"])
            self.assertTrue(list(tool.candidates()))

    def test_repair_and_abstention(self):
        tool=parse(next(iter(load("benchmark/questions.jsonl").values()))["prompt"])
        self.assertEqual(verify(tool,"not a time",lambda *_:"invalid",False).source,"abstain")
        self.assertEqual(verify(tool,"not a time",lambda *_:"invalid").source,"solver")
        good=next(tool.candidates())
        self.assertEqual(verify(tool,good,lambda *_:self.fail()).source,"initial")
        self.assertEqual(verify(tool,"invalid",lambda *_:good).source,"retry")

    def test_cached_benchmark_groups(self):
        rows=predict()
        self.assertEqual(Counter(r["method"] for r in rows),dict(
            solver_all=1000,raw=100,generic=100,conflict=100,verify_repair=100,full=100,solver_sample=100))
        self.assertEqual(sum(r["source"]=="solver" and r["method"]=="verify_repair" for r in rows),39)

    def test_alert_after_change(self):
        with TemporaryDirectory() as folder, Pair(folder) as p:
            old=schedule(p,"job",1,case_at(50),0)
            new=schedule(p,"job",2,case_at(50,BUSY[1]),10,previous=old.alarm)
            self.assertEqual((old.alarm.target,new.alarm.target),(40,25))
            p.call("tick",25)
            p.call("tick",40)
            self.assertEqual([r[0] for r in trace(p,"job")],[2])

    def test_reject_uncovered_wait(self):
        with TemporaryDirectory() as folder, Pair(folder) as p:
            r=schedule(p,"job",1,case_at(50),0,scope="include_receiver")
            self.assertEqual((r.status,r.alarm.target),("uncovered",0))
            p.call("tick",0)
            p.call("tick",40)
            self.assertEqual([v[0] for v in trace(p,"job")],[2])
