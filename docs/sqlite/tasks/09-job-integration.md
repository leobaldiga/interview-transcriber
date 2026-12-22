# SQLite task 09: job-integration
Status: task scaffold only; implementation not started.
Supersedes: docs/sqlite/tasks/09-job-integration.md as written at c082af7 (pre-contract-rewrite).
Integration base for this proposal: feature/sqlite @ ef1fb74 (PR #17 merged).
Task branch: task/sqlite-09-job-integration   PR: #25   (branch and PR numbers retained)
Depends on: 03, 04, 08     Blocks: 10, 11

## Scope

- Job audio/pipeline integration: the app pipeline calls `finalize_success` through task 04's repository; submission, listing/detail, status, audio playback, worker-result ingestion, cancellation and deletion are wired to the declarative storage interface through task 08's seam.
- THE OS PROCESS LIFECYCLE ADAPTER: worker spawn, PID recording, reap → wait → probe, and the `kill(pid, 0)` / process-table probe implementation, exposed as an interface that tasks 04 and 11 consume by injection.
- The tests that assert real OS process behavior for spawn, PID recording, reap, wait and probe. Adapter tests in task 09 and later integration tests may exercise real OS processes and may claim OS process-lifecycle validation; a test that used a fake or injected probe must never be described as OS process-lifecycle evidence.
- Preserve public response contracts, immutable submitted model/compute settings, actual execution metadata, existing worker isolation/device routing, single-host processing/GPU serialization, playback range requests and safe artifact download resolution (read path provided by task 04 per §5.5).
- Handle worker failure/cancellation and file-publication failures without falsely completed jobs or silent data loss; persist state without enabling automatic restart replay (recovery policy belongs to task 11).

## Ownership and exclusions

The process-ownership split, stated plainly: task 09 owns probe/spawn/PID/reap and the process-level tests; task 11 owns the recovery POLICY that consumes this interface; task 04 owns the DB gate that CALLS an injected probe interface. Database/repository tests may use a fake probe and MUST NOT claim to validate OS process lifecycle.

Excludes: recovery policy and startup reconciliation (task 11); the DB gate itself and every transaction-spanning command including `finalize_success` (task 04); the storage seam (task 08); transcript/editor/export/MCP rewiring (task 10); importer/cutover (tasks 07/12). No automatic queue replay, no physical legacy relocation, no schema redesign, no model/GPU configuration changes, no live deployment operations, and never a fallback to JSON writes after a SQLite failure.

## Boundaries inherited from the contracts

- §3.5: success finalization is task 04's one atomic transaction; the pipeline integration calls it and never reimplements it.
- §9.2 atomic acceptance: `accept_job` is declared on `JobService` while `create_job` and `create_run` are separate single-transaction `Repository` commands, so composing them would yield two commits. The composing surface is `docs/sqlite/ownership-matrix.md` §6.6 open decision A and is not resolved by this task; do not assert atomic acceptance until it is approved.
- §3.7 and §9.4: the "may still write" predicate and the worker-stop confirmation gate. Referenced by section only; canonical form lives in contracts.md §3.7. No competing formula, no simplification to `current_run_id` or latest-run, and the open-run and non-queued terms are never dropped.
- §9.1: allowed transition matrix; anything not listed is rejected; job status and its latest run status move in the same transaction, and every terminal transition that asserts the writer is gone sets `worker_stopped_at_us` per §9.1/§9.4.
- §5.2: two layers, one owner per layer — the process adapter commits nothing; the repository is the only commit.
- Caller preconditions: every command's preconditions are stated by its caller (contracts.md §3.4).

## Acceptance

- Process tests assert real OS behavior: spawn records a PID, reap performs wait and probe in order, and probe semantics (`kill(pid, 0)` / process-table) are exercised against real processes. Adapter tests in task 09 and later integration tests may exercise real OS processes and may claim OS process-lifecycle validation; a test that used a fake or injected probe must never be described as OS process-lifecycle evidence.
- Orchestration tests may use supplied prepared artifacts; they do not establish completed end-to-end export behaviour, which belongs to task 10.
- Agreed legacy/SQLite endpoint contracts pass; intentional differences require explicit documentation/review. Job lists use bounded queries without loading every transcript.
- Worker failures/cancellation cannot produce false completion or overwrite newer terminal state; accepted settings remain unchanged by later defaults; file/DB failure injection leaves recoverable reported states, not fabricated atomicity.
- Playback/range/download references remain valid and root-safe; group moves do not relocate artifacts; shared originals survive deletion of another referencing job (deletion commands provided by task 04).
- Tests use synthetic audio/files and fake workers where process behavior is not under test; no GPU, network or live data required.

## Open decisions affecting this task

- Q3 — supported maximum audio size and retention/backup period: affects staging and artifact limits exercised by the pipeline.
- Q4 — deployment storage roots and mappings: affects root mapping used by playback/download resolution.
- Q5 — queued-job restart policy: gates whether queued work is re-enqueued after restart; task 09 persists state without enabling automatic restart replay until decided.

## Handoff

Not started. At completion report: head SHA recorded on draft PR #25; wired operations and remaining blocked operations; the probe interface contract exposed to tasks 04/11; app.py ownership boundaries; actual test commands/results/skips; limitations and prerequisites for tasks 10–12. Do not merge, deploy, migrate live data, restart services, enable recovery replay, or claim full cutover readiness.
