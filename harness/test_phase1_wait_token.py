import json, os, subprocess, sys, tempfile, unittest
from dataclasses import asdict, replace
from pathlib import Path
from phase1_resource_revision import OBS, declared_jobs
from phase1_wait_token import WaitStore, fixture, CRASH
from cross_layer_wait import chronological, Case

HERE=Path(__file__).resolve().parent
class WaitTokenTests(unittest.TestCase):
    def setUp(self):
        self.tmp=tempfile.TemporaryDirectory(); self.addCleanup(self.tmp.cleanup)
        self.s=WaitStore(self.tmp.name,seed=True)
        self.e=fixture(self.s,1)
        self.s.observe(self.e)
        st,self.token=self.s.arm(self.e.epoch.action,1);self.assertEqual(st,'ARMED')
    def notes(self): return len(self.s.report()['simulated_notes'])
    def worker(self,fail=None):
        args=[sys.executable,'-B',str(HERE/'phase1_wait_token.py'),'worker','--state',self.tmp.name,
              '--tick','2','--token',self.token]
        if fail: args+=['--fail',fail]
        return subprocess.Popen(args,stdout=subprocess.PIPE,stderr=subprocess.PIPE,text=True,
                                creationflags=getattr(subprocess,'CREATE_NO_WINDOW',0))
    def observe2(self): self.s.observe(fixture(self.s,2))
    def test_fresh_read_then_once(self):
        self.assertEqual(self.s.arm(self.e.epoch.action,1),('ARMED',self.token))
        self.assertEqual(self.s.wake(self.token,1),'NOT_DUE')
        self.assertEqual(self.s.wake(self.token,2),'FRESH_OBSERVATION_REQUIRED')
        self.assertEqual(self.notes(),0)
        self.observe2()
        self.assertEqual(self.s.wake(self.token,2),'LOCAL_NOTE')
        self.assertEqual(WaitStore(self.tmp.name).wake(self.token,2),'LOCAL_NOTE')
        self.assertEqual(self.notes(),1)
        self.assertEqual(self.s.arm(self.e.epoch.action,2),('ALREADY_NOTED',None))
    def test_witness_grounded_by_other_simulator(self):
        e=fixture(self.s,2)
        self.assertIn(2,chronological(Case(e.contract,2,e.slots,e.obs)))
        self.assertEqual(self.s.report()['tokens'][0][1],2)
    def test_cancel_and_no_resurrection(self):
        self.assertEqual(self.s.cancel(self.token,1),'CANCELLED')
        self.assertEqual(self.s.arm(self.e.epoch.action,1),('CANCELLED',self.token))
        self.observe2()
        self.assertEqual(self.s.wake(self.token,2),'CANCELLED')
        self.assertEqual(self.notes(),0)
    def test_expiry_and_backdated_attempt(self):
        self.assertEqual(self.s.wake(self.token,3),'EXPIRED')
        with self.assertRaises(ValueError): self.s.wake(self.token,2)
        self.assertEqual(self.notes(),0)
    def test_stale_and_conflicting_source_facts(self):
        with self.assertRaises(ValueError): self.s.observe(fixture(self.s,1,0,slots=(2,)))
        self.s.observe(fixture(self.s,1,1,slots=(2,)))
        with self.assertRaises(ValueError): self.s.observe(self.e)
        self.assertEqual(self.s.wake(self.token,1),'STALE_EVIDENCE')
        self.assertEqual(self.notes(),0)
    def test_replacement_does_not_fire_from_old_callback(self):
        self.s.observe(fixture(self.s,1,1,slots=(2,)))
        st,new=self.s.arm(self.e.epoch.action,1)
        self.assertEqual(st,'ARMED'); self.assertNotEqual(new,self.token)
        self.s.observe(fixture(self.s,2,1,slots=(2,)))
        self.assertEqual(self.s.wake(self.token,2),'SUPERSEDED')
        self.assertEqual(self.s.wake(new,2),'LOCAL_NOTE')
        self.assertEqual(self.notes(),1)
    def test_accepted_not_active_then_real_head_change(self):
        j=next(j for j in declared_jobs() if j.key=='C')
        seq=self.s.post('add','resource_admit',1,dict(job=asdict(j),base_rev=0,observation_id=OBS))
        self.s.drain()
        self.assertEqual(self.s.wake(self.token,1),'NOT_DUE')
        self.s.post('activate','resource_activate',2,dict(candidate_rev=seq,observation_id=OBS))
        self.s.drain()
        self.assertEqual(self.s.inspect()['active_plan_rev'],seq)
        with self.assertRaises(ValueError): self.observe2()  # head changed: new generation mandatory
        self.assertEqual(self.s.wake(self.token,2),'STALE_PLAN')
        self.assertEqual(self.notes(),0)
    def test_crash_before_commit(self):
        self.observe2(); p=self.worker('before'); p.communicate(timeout=20)
        self.assertEqual(p.returncode,CRASH); self.assertEqual(self.notes(),0)
        self.assertEqual(self.s.report()['tokens'][0][-1],'ARMED')
        self.assertEqual(self.s.wake(self.token,2),'LOCAL_NOTE'); self.assertEqual(self.notes(),1)
    def test_crash_after_commit(self):
        self.observe2(); p=self.worker('after'); p.communicate(timeout=20)
        self.assertEqual(p.returncode,CRASH); self.assertEqual(self.notes(),1)
        self.assertEqual(self.s.wake(self.token,2),'LOCAL_NOTE'); self.assertEqual(self.notes(),1)
    def test_two_processes_one_durable_note(self):
        self.observe2()
        processes=[self.worker(),self.worker()]
        for p in processes:
            out,err=p.communicate(timeout=20)
            self.assertEqual(p.returncode,0,err)
            self.assertEqual(json.loads(out)['receipt'],'LOCAL_NOTE')
        self.assertEqual(self.notes(),1)
    def test_promised_slot_can_coexist_with_future_witness(self):
        # Gate's headline is WAIT even though both 2 and 3 remain possible.
        e=replace(self.e,epoch=replace(self.e.epoch,action=replace(self.e.epoch.action,
                  logical_id='notice-A',job='A')),slots=frozenset({2,3}),
                  contract=replace(self.e.contract,ttl=3))
        self.s.observe(e);st,t=self.s.arm(e.epoch.action,1)
        self.assertEqual(st,'ARMED')
        new=replace(e,epoch=replace(e.epoch,now=2),contract=replace(e.contract,now=2))
        self.assertEqual(self.s.observe(new),'WAIT')
        self.assertEqual(chronological(Case(new.contract,5,new.slots,new.obs)),frozenset({2,3}))
        self.assertEqual(self.s.wake(t,2),'LOCAL_NOTE')
        self.assertEqual(self.notes(),1)
    def test_future_only_does_not_authorize_now(self):
        from phase1_wait_token import includes_now
        from phase1_wait_gate import check
        e=replace(self.e,slots=frozenset({2}))
        s=self.s.inspect();a=e.epoch.action
        d=check(s,a,1,0,e)
        self.assertEqual(d.status,'WAIT')
        self.assertFalse(includes_now(s,a,1,e,d))
    def test_aba_observation_does_not_resurrect_old_token(self):
        self.s.observe(fixture(self.s,1,1,slots=(2,)))
        self.s.observe(fixture(self.s,2,2,slots=(1,2,3)))
        self.assertEqual(self.s.wake(self.token,2),'STALE_EVIDENCE')
        self.assertEqual(self.notes(),0)
    def test_due_inbox_takes_precedence_no_backdated_poison(self):
        j=next(j for j in declared_jobs() if j.key=='C')
        p=dict(job=asdict(j),base_rev=0,observation_id=OBS)
        seq=self.s.post('add','resource_admit',1,p)
        with self.assertRaisesRegex(RuntimeError,'drain due'): self.s.wake(self.token,2)
        self.s.drain()
        self.s.post('activate','resource_activate',2,dict(candidate_rev=seq,observation_id=OBS))
        with self.assertRaisesRegex(RuntimeError,'drain due'): self.s.wake(self.token,2)
        self.s.drain()
        self.assertEqual(self.s.wake(self.token,2),'STALE_PLAN')
        self.assertEqual(self.s.post('add','resource_admit',1,p),seq)
        with self.assertRaises(ValueError): self.s.post('old-new','resource_admit',1,p)
        self.assertFalse(self.s.inspect()['pending_projection'])
        self.assertEqual(self.notes(),0)
if __name__=='__main__': unittest.main()
