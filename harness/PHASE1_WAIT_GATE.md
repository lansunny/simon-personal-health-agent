# Phase 1: is it safe to keep waiting?

Local advisory replay, not a live timer, dispatch permission or a production policy change.

Run from this directory:

    python -B phase1_wait_gate.py
    python -B -m unittest -v test_phase1_wait_gate

The demonstration seeds a temporary SQLite Phase 1 resource ledger and uses its real
admit/activate and committed head projection. B's execution stage starts at tick 2;
each tick here is five virtual minutes. The sender calendar and receiver timing
bounds are declared fixture inputs, not measurements obtained from the ledger.

At tick 1, plan slots {1,2}, sender slots {1,3} and receiver-safe retries {2,3}
each overlap pairwise but share no three-way witness. The result is NO_ROBUST_SLOT.
Add sender slot 2: the result becomes WAIT(2). Stage a new revision: the old head
remains active. Advance to tick 2: the prior read does not authorize waiting;
refreshing it returns NOW_ONLY(2). Activate the staged plan: old revision evidence
is UNKNOWN even though B's own time is unchanged. Only freshly bound evidence is
accepted. A fresh read dropping the only shared slot revokes WAIT at the SAME tick.

A caller supplies an authoritative current action, head, virtual tick and evidence
generation at every decision. check() always recomputes, binding the logical ID,
job/stage, active revision and plan hash, stage time, read tick, evidence generation
and full observed contents. The prior result is only used to signal invalidation,
never to skip checks. WAIT means an admissible strictly future witness exists
under that snapshot. NOW_ONLY calls for separate present-time review, not sending.
NO_ROBUST_SLOT means no single slot works across all worlds in the stated complete
contract, not that a real reminder can never work. Missing/incomplete/stale inputs
yield UNKNOWN. An explicit receiver observation of 'unknown' is different: its
uncertainty is represented in the solver; it still permits universal proofs.

The test suite checks the local ledger lifecycle, missing/changed bindings,
freshness, unchanged decisions requiring new proof, and 112 complete snapshots
against independent chronological receiver replay. There is no persisted WAIT, timer
scheduling, concurrent check-and-use transaction, or external effect. Freshness/head
acquisition at time of use is a caller obligation; this does not make a cached
snapshot current. The evidence producer and clock are trusted local fixtures.
