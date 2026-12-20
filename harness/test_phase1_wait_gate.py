import unittest
from dataclasses import replace
from cross_layer_wait import sample, chronological, Case
from phase1_resource_revision import PROTOCOL, SCOPE
from phase1_wait_gate import Action, Epoch, Evidence, check, demo


class GateTests(unittest.TestCase):
    def setUp(self):
        self.a=Action("notice-B","B","execution")
        self.s=dict(protocol=PROTOCOL,scope=SCOPE,active_plan_rev=0,active_plan_hash="a"*64,
                    active_starts={"B":[0,2]})
        self.e=Evidence(Epoch(self.a,0,"a"*64,1,0),sample().contract,"unknown",frozenset({1,2,3}),True)
    def d(self,e=None,old=None,**ctx):
        opts=dict(snapshot=self.s,action=self.a,tick=1,generation=0,evidence=e or self.e,previous=old)
        return check(**dict(opts,**ctx))
    def test_ledger_transition(self):
        d=demo()
        self.assertEqual(d["physical_actions"],0)
        r=d["rows"]
        self.assertEqual([(k,v["status"]) for k,v in r.items()],[
            ("pairwise_trap","NO_ROBUST_SLOT"),("add_common_t2","WAIT"),
            ("updated_evidence_missing","UNKNOWN"),("fresh_t2_removed","NO_ROBUST_SLOT"),
            ("staged_not_active","WAIT"),("new_tick_stale_read","UNKNOWN"),
            ("new_tick_fresh_now_only","NOW_ONLY"),("active_rev_changed_old_evidence","UNKNOWN"),
            ("rebound_active_rev","NOW_ONLY")])
        self.assertFalse(r["staged_not_active"]["previous_wait_invalidated"])
        self.assertTrue(r["active_rev_changed_old_evidence"]["previous_wait_invalidated"])
        self.assertEqual(r["add_common_t2"]["witness"],2)
    def test_missing_or_wrong_binding(self):
        p=self.d()
        for ctx in [dict(action=replace(self.a,logical_id="other")),dict(action=replace(self.a,stage="review")),
                    dict(tick=0),dict(tick=2),dict(generation=1),dict(evidence=None),
                    dict(snapshot=dict(self.s,active_plan_hash="b"*64)),dict(snapshot=dict(self.s,active_plan_rev=1)),
                    dict(snapshot=dict(self.s,active_starts={})),dict(snapshot=None)]:
            with self.subTest(ctx=ctx):
                q=self.d(old=p,**ctx)
                self.assertEqual(q.status,"UNKNOWN")
                self.assertTrue(q.previous_wait_invalidated)
    def test_evidence_fail_closed(self):
        for e in (replace(self.e,complete=False),replace(self.e,obs="partial"),
                  replace(self.e,slots=frozenset({-1})),replace(self.e,contract=replace(self.e.contract,now=0))):
            self.assertEqual(self.d(e).status,"UNKNOWN")
        self.assertEqual(self.d(replace(self.e,slots=frozenset())).status,"NO_ROBUST_SLOT")
        for attr,boolean in (("now",True),("rev",False),("generation",False)):
            bad=replace(self.e,epoch=replace(self.e.epoch,**{attr:boolean}))
            self.assertEqual(self.d(bad).status,"UNKNOWN")
    def test_same_result_changed_evidence_new_proof(self):
        old=self.d()
        for e in (replace(self.e,obs="complete_empty"),replace(self.e,slots=frozenset({2})),
                  replace(self.e,contract=replace(self.e.contract,deadline=6))):
            q=self.d(e,old)
            self.assertEqual((q.status,q.witness),("WAIT",2))
            self.assertTrue(q.previous_wait_invalidated)
            self.assertNotEqual(q.token,old.token)
    def test_future_rule_against_chronological_replay(self):
        for tick in (1,2,3):
            ts=tuple(range(tick,6))
            for mask in range(1<<len(ts)):
                for obs in ("unknown","complete_empty"):
                    e=replace(self.e,epoch=replace(self.e.epoch,now=tick),
                              contract=replace(self.e.contract,now=tick),obs=obs,
                              slots=frozenset(s for i,s in enumerate(ts) if mask>>i&1))
                    truth=chronological(Case(e.contract,2,e.slots,obs))
                    future=sorted(s for s in truth if s>tick)
                    want=("WAIT",future[0]) if future else ("NOW_ONLY",tick) if tick in truth else ("NO_ROBUST_SLOT",None)
                    q=self.d(e,tick=tick)
                    self.assertEqual((q.status,q.witness),want)
