# Phase 1: one simulated stage start per logical stage

This isolated experiment answers **whether accepting a schedule and then activating it can make a local simulation count the same stage twice**. It does not dispatch a job, infer physical completion, send a reminder, approve an action, or change the executable harness. There is no polling process.

**Reproduce** from this directory, with normal permission to create disposable databases in the system temp directory:

```powershell
python -B -X utf8 -m unittest -v test_phase1_stage_start test_phase1_resource_revision
```

Observed: 8 new tests + 6 original resource-revision tests = **14 passed**. All fixtures run in temporary directories. The new class always uses its own `stage_start_v1` state subdirectory; no existing state was migrated.

| Evidence | Observation |
|---|---|
| Hard process exit during SQLite transaction | At the pre-commit cut: 0 starts, 0 start receipts, inbox pending. At the post-commit/pre-projection cut: 1 start, 1 receipt, inbox still pending. Reopen drains without adding either. This tests process termination, not power failure. |
| Replan + fresh IDs + lost projected outcomes | B's execution was recorded on head 0 at tick 2. After valid activation of a new head at tick 2, a new ID pointing to it resolves to the original B execution; a fresh ID naming the stale head is rejected. Clearing all projected outcomes and replaying does not change starts or receipts. |
| Two processes | Two competing drain processes, two request IDs, one logical A/review row; second receipt links to the original start. |
| Shared resource | A then C use the same review lane at [0,3), [3,4); C then A use the same execution lane at [4,6), [6,8). A and B start together on independent review lanes. Injecting a conflicting historical interval causes denial, not a second booking. |
| Invalid evidence | Candidate that was accepted but not activated, mismatched active hash, missing observation, missing predecessor, off-slot tick, unknown task, and receiver-clock rewind all fail closed. |

A request binds scope + operation + task + stage + virtual tick + revision + canonical plan hash + lane observation. Historical identical receipts are returned before checking the current revision. New requests must match the active head **at receipt time**. One transaction checks the head, reads fixture resource evidence, checks exact reservation time, checks a deterministic simulation predecessor, checks lane overlap, inserts the logical start, and writes the request receipt. The receiver's unique logical key is **(scope, task, stage)**, not (revision, task, stage). This portfolio forbids reusing a task key for a different task incarnation. A future system with cancellation, multiple attempts or repeated tasks must introduce explicit generation semantics.

**Limits:** Virtual durations are deterministic; elapsed simulated review is not actual review completion. Lane identity comes from declared fixtures, not real worker availability. A missing inbox is not automatically reconstructed: known receipts remain replayable and backwards mutations are rejected, but a stale item can block draining; repair is operator work. The experiment makes no external exactly-once claim. Real completion/overrun/release evidence, ownership or leases would be a separate protocol.
