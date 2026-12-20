from dataclasses import replace
from tempfile import TemporaryDirectory
from unittest import TestCase
from handoff_cert import Contract, audit, certificate, contrary, effects, manual, misspecification, original_knowledge, safe_sends, worlds
from handoff_remote import Intent, Lab


class RetryCertificateTests(TestCase):
    def test_wait_to_reenter_safe_window_with_real_simulated_sink(self):
        # Same real SQLite receiver as round 2: inclusive TTL 6, deadline 8.
        # Exhaust 10 original states (0..8 or omitted) and 9 send instants.
        spec=Contract(0,8,0,0,0,6,8)
        self.assertEqual(certificate(spec,"unknown"),(2,6))
        self.assertEqual(safe_sends(spec,"unknown"),list(range(2,7)))
        with TemporaryDirectory(prefix="simon_cert_") as root:
            lab=Lab(root)
            for sent in range(9):
                confident=True
                for original in worlds(spec,"unknown"):
                    a=Intent(f"world-{original}-{sent}",1); lab.arm(a)
                    for t in sorted(v for v in (original,sent) if v is not None):
                        lab.send(a,t,True)
                    actual=lab.truth(a)
                    self.assertEqual(tuple(actual),effects(spec,original,sent))
                    confident &= len(actual)==1
                self.assertEqual(confident,2<=sent<=6)

    def test_unknown_and_empty_lookup_do_not_oracle_peek(self):
        p=Contract(0,8,4,0,0,2,8)
        self.assertIsNone(certificate(p,"unknown"))
        self.assertEqual(original_knowledge(p,"unknown"),"UNKNOWN")
        self.assertIn(None,worlds(p,"unknown"))
        self.assertIn(0,worlds(p,"unknown"))
        self.assertEqual(certificate(p,"complete_empty"),(6,6))
        self.assertIn(4,worlds(p,"complete_empty"))  # same tick AFTER observation
        self.assertEqual(original_knowledge(p,"complete_empty"),"UNKNOWN")
        self.assertEqual(original_knowledge(replace(p,now=8,latest=7),"complete_empty"),"NOT_COMMITTED")
        with self.assertRaises(ValueError):
            certificate(p,"late_stale_empty")

    def test_contract_edge_conventions_and_strict_clock(self):
        p=Contract(0,8,0,0,0,6,8)
        self.assertEqual(certificate(replace(p,inclusive=False),"unknown"),(3,5))
        self.assertEqual(certificate(replace(p,delay_min=1,delay_max=2),"unknown"),(1,4))
        self.assertEqual(contrary(p,"unknown",0),(7,0,0,(0,7)))
        self.assertIsNone(certificate(replace(p,ttl=3),"unknown"))
        self.assertIsNone(certificate(replace(p,now=7,delay_min=1,delay_max=2),"unknown"))
        with self.assertRaises(ValueError):
            Contract(0,8,0.5,0,0,6,8)
        self.assertEqual(len(misspecification()),5)

    def test_enumeration_agrees_with_manual_and_closed_form(self):
        for a in audit().values():
            self.assertEqual(a["certificate_disagree"],0)
            self.assertEqual(a["manual_disagree"],0)
            self.assertEqual(a["false_original_certainty"],0)
            self.assertEqual(a["avoidable_unknown"],0)
            self.assertGreater(a["safe_only_after_wait"],0)
            self.assertGreater(a["excluded_sends_with_witness"],0)