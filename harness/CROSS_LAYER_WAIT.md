# A wait decision needs a shared time witness

Offline cross-layer counterexample, 2026-12-17 22:30 round. This is a feasibility counterexample and contract test, not an improved policy score or a claim about the running scheduler.

## Minimal counterexample

At tick 1 an acknowledgement for **one immutable logical notification** is missing. The first send can be lost or be admitted at tick 2 or 3. A single replay incurs zero transit time here. The receiver rejects after tick 5 and deduplicates ages **up to and including one tick** from actual commitment, without refreshing on a duplicate. A reserved stage must have its notification by tick 2 inclusive. The revised plan preserves that stage and payload, but the **sender** has dispatch opportunities only at ticks 1 and 3 (tick 2 is already occupied). This sender constraint does not stop admission of an already-sent original. No new observation or unscheduled action can be counted on.

| Same-clock requirement | Allowed replay send ticks |
| --- | --- |
| Preserve the stage even when the original is lost | 1, 2 |
| Current compatible revision's available sender slots | 1, 3 |
| Guarantee exactly one receiver effect through the hard deadline | 2, 3 |

Every **pair** has a witness. All three together have none. At tick 1 an original arriving at 3 can produce two effects (1, 3). Tick 2 has no sender slot. At tick 3 an originally lost message leaves the only effect too late for the stage. Merely replacing actual availability {1,3} by its span [1,3] invents the unavailable tick. Add the single missing slot 2 and the same receiver and reservation admit exactly one safe send time, 2.

**Waiting itself can be destructive:** change the original to 1 or 2 or lost and TTL to 2, keeping the other constraints. At time 1 the only shared send time is 1. Wait until 2 with no new evidence: each independent requirement still has a future option, but there is no common option. Thus existence of three local certificates is not a certificate that waiting preserves the fallback.

## Checks against the same-information comparator

Both checkers choose one send time using the same public bounds, active schedule, deadline and observed read level. Neither knows the realized transit delay or whether the original was lost. The proposed join intersects the exact integer sets including the existing simulated receiver certificate from handoff_cert.py. A separate replay enumerates original omission/admission and each transit delay; orders admissions, applies TTL and hard rejection, then checks effect count and the first-stage deadline. The valid send set must match, not just success/failure. This replay is finite and deliberately offline.

| Deterministically enumerated, horizon = ticks 0..5 | Count |
| --- | ---: |
| Contract / schedule / deadline combinations | 44,640 |
| Feasible with one replay | 8,329 |
| Full join vs. chronology, unequal valid-send sets | 0 |
| False accepts from checking just three nonempty sets | 6,050 |
| False accepts even after all three pairwise checks | 110 |
| False accepts from joining using the sender slot min–max hull | 730 |

Sets are enumerated over now {1,2,3}, five fixed original arrival bands, three transit bands, TTL {0,1,2}, inclusive/exclusive TTL, unknown/complete-empty current read, stage start up to 5 and every remaining sender-slot subset. Counts are topology diagnostics on this finite grid, not incidence rates or p-values. Chronology is cached per contract and stage before masking independent sender availability; the named fixtures also compare unfactored full chronological execution including slots. Eight regression cases passed, including nonzero transit delay, same-tick reads, TTL equality and the positive repair.

## Scope and integration advice

One clock; one notification; same logical ID, intent and receiver-enforced immutable version; no change to effects when plans are revised; no new information before the chosen send; at least one admissible guaranteed replay if chosen; original loss always possible; no new competing reservations after evidence capture. The stage only needs the notification, not a second independent end-to-end physical effect. Completion by 2 is inclusive; the receiver remains live until 5. This is **not** a replay of the production scheduler, a transaction across databases, a general impossibility under replanning or a proof with arbitrary clock skew. The sender slot set on the active revision is an explicit synthetic input; no statement that the existing revision kernel exports it today.

Do not authorize WAIT from independent green flags. For this contract require a witness strictly after waiting: bind actual send slot, current immutable intent/revision evidence, stage cutoff, receiver bounds and observation tick, then revalidate if any changes. An empty intersection means **no certified one-replay continuation under the stated facts**, not that no alternate schedule or new observation could rescue it. The exact join is elementary; the contribution is the reproducible failure and its boundary, not a new scheduling algorithm.

Run from the project directory (no writes):
- `python -B -X utf8 cross_layer_wait.py`
- `python -B -X utf8 -m unittest -v test_cross_layer_wait`