from itertools import product
from tempfile import TemporaryDirectory
from unittest import TestCase

from autonomy import (Case, PROFILES, RULES, run, feasible, GENERIC, CLOSED)
from autonomy_replay import cases, sweep
from autonomy_faults import initialize, commit, inject, warn, CHANGES


class AutonomyTests(TestCase):
    def test_independent_reachability(self):
        for c in cases():
            local,notice,online=PROFILES[c.profile]
            # Enumerate starts, confirmation and submission instead of the closed form.
            def possible():
                if c.truth in CLOSED:
                    return False
                for n in range(0,60,5):
                    if c.truth=="pending" and not (notice and online and c.reaction):
                        continue
                    sign = n+c.reaction if c.truth=="pending" else 0
                    for prep in range(0,45,5):
                        if not local and (prep<sign or prep<c.authority_at):
                            continue
                        for send in range(prep+15,60,5):
                            if send>=sign and send>=c.authority_at and send>=c.service_at:
                                return True
                return False
            self.assertEqual(feasible(c),possible(),c)
            r=run(c,RULES["staged20"])
            self.assertEqual(bool(r["completed"]),possible(),c)

    def test_unobservable_worlds(self):
        histories=[]
        for truth in ("pending","approved","done","revoked","replaced"):
            trace=[]
            result=run(Case(truth,65,0,10,"both"),RULES["staged20"],trace)
            self.assertEqual(result["message"],GENERIC)
            self.assertFalse(result["completed"])
            histories.append(trace)
        self.assertTrue(all(x==histories[0] for x in histories))

    def test_permissions_silence_and_cleanup(self):
        for c,method in product(cases(),RULES):
            r=run(c,RULES[method])
            local,notice,online=PROFILES[c.profile]
            self.assertFalse(r["blocked_attempts"])
            if not local:
                self.assertFalse(r["speculative"])
            if not (notice and online):
                self.assertIsNone(r["delivered"])
            if c.truth in CLOSED or (c.truth=="pending" and c.reaction is None):
                self.assertFalse(r["completed"])
            if r["prepared"] is not None:
                self.assertLessEqual(r["purged"],60)

    def test_bound_and_latest_confirmation(self):
        for profile,n in (("both",35),("notice",20)):
            c=Case("pending",40,50,20,profile)
            r=run(c,RULES["staged20"])
            self.assertEqual((r["delivered"],r["committed"]),(n,60))
            self.assertFalse(run(c,RULES["staged"])["completed"])

    def test_veto_cannot_create_new_authority(self):
        for c in cases():
            original=run(c,RULES["staged20"])
            veto=run(c,RULES["staged20"],veto_at=20)
            self.assertLessEqual(veto["completed"],original["completed"])
            self.assertIsNone(veto["notified"])

    def test_thresholds(self):
        result=sweep()
        self.assertEqual(len(result),216)
        self.assertEqual({(r["bound"],r["prepare"],r["notify"]) for r in result
                          if r["efficient_full"]}, {(10,40,40),(10,40,45),(20,40,35)})

    def test_primary_outage_and_reconciliation(self):
        for change,prior in product(CHANGES,(False,True)):
            r=inject(change,"available",prior)
            self.assertEqual((r["during"],r["warning"],r["duplicate"]),("unknown","sent",0))
            self.assertEqual(r["accepted_new"],int(change=="valid" and not prior))

    def test_isolated_grants_and_deadline(self):
        with TemporaryDirectory() as root:
            main,local=initialize(root,"valid","available",False)
            self.assertEqual(warn(local,40,"wrong"),"blocked")
            self.assertEqual(warn(local,55),"blocked")
            self.assertEqual(commit(main,50,"another"),"blocked")
            self.assertEqual(commit(main,56),"blocked")
        for channel in ("denied","expired","revoked","locked"):
            self.assertEqual(inject("revoked",channel,False)["prompts"],0)
