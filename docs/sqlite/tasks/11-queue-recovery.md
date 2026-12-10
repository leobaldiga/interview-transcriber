# SQLite task 11: queue-recovery
Status: task scaffold only; implementation not started.
Supersedes: docs/sqlite/tasks/11-queue-recovery.md as written at c082af7 (pre-contract-rewrite).
Integration base for this proposal: feature/sqlite @ ef1fb74 (PR #17 merged).
Task branch: task/sqlite-11-queue-recovery   PR: #27   (branch and PR numbers retained)
Depends on: 04, 09     Blocks: — (12 is terminal)

## Scope

- Durable queue and transitions per contracts.md §9: accepted pending work and immutable submitted settings persisted before acceptance is acknowledged (§9.2 atomic acceptance — note that the composing surface is `docs/sqlite/ownership-matrix.md` §6.6 open decision A and is not resolved; do not assert atomicity until it is approved), and the §9.1 transition matrix enforced exactly — anything not listed is rejected.
- Startup recovery per §9.3: reconcile every open run (`ended_at_us IS NULL`) before serving requests, deciding from recorded process facts (`worker_pid`, `cancel_requested_at_us`, `ended_at_us`) plus a liveness probe of the recorded PID and its descendants. Task 11 owns the orchestration of the declared `JobService.recover_startup()` entry point, which is a `JobService` method and NOT task 04's command, and decides per run whether a closure runs. Task 04 implements the per-run transaction-writing portion as a private helper in `storage/repository.py`: it opens its own `BEGIN IMMEDIATE` for that single run and appends `run_recovered` per §9.3. The exact callable boundary between task 11's orchestration and task 04's per-run transaction is NOT specified by the merged contracts; it is recorded as an open design decision in `docs/sqlite/ownership-matrix.md` §8 and is not resolved here. The helper is not a declared public interface, and task 11 opens no transaction of its own.
- `cleanup_blocked` handling per §9.5: a derived report label, not a stored column; when liveness cannot be proven, the run becomes `interrupted` with `worker_stopped_at_us` left NULL — that durable fact is the block, and it blocks both retry and deletion until §9.5 resolves it.
- All three §9.3 outcomes reach task 04's per-run committing operation: a never-launched run, a proven-stopped run, and an unresolved-liveness run that is closed as `interrupted` with `worker_stopped_at_us` left NULL. The unresolved-liveness case is a deliberate safe blocked state, not a failure of recovery, and no text may restrict this operation to proven-dead results only.
- The one-process guard: one app process per database and one GPU-consuming queue worker (§9.2); SQLite does not coordinate multiple in-memory schedulers, and unsupported configurations fail clearly rather than adding distributed scheduling.
- Recovery-policy tests running against task 09's probe interface (injected), covering the §9.3 determination table, including `provenance='legacy_import'` rows, which recovery never touches.
- Queued-job restart policy is operator-visible and bounded: until Q5 is decided, running jobs become `interrupted`, queued work is reported, and §9.2 enqueue failure leaves a durable reportable job (no silent loss, no automatic successful completion).

## Ownership and exclusions

Task 11 owns recovery POLICY only: which runs to close, when, and with what outcome; the one-process guard policy; recovery drills (startup-recovery rehearsals over synthetic run rows). Backup/restore validation and the lock/read-only/full-disk drills are task 12's, not 11's. It consumes task 09's probe interface and implements NO OS probing of its own — spawn, PID recording, reap and probe implementation belong to task 09. Task 04 owns the DB gate that calls an injected probe; database/repository tests may use a fake probe and must not claim OS process-lifecycle validation.

Also excluded: the pipeline/worker integration itself (task 09), every transaction-spanning command — `create_run`, `claim_worker`, `authorize_deletion`, `mark_worker_stopped` (task 04; retry after recovery is a separate `create_run` transaction that re-evaluates the §3.7 predicate, not something recovery unlocks by itself), transcript/export work (task 10), importer/cutover (tasks 07/12). No distributed processing, no checkpoint-based audio resume, no automatic live deployment recovery.

## Boundaries inherited from the contracts

- §3.7 and §9.4: the "may still write" predicate and the worker-stop confirmation gate. Referenced by section only; canonical form lives in contracts.md §3.7. No competing formula, no simplification to `current_run_id` or latest-run, and the open-run and non-queued terms are never dropped.
- §9.1: `worker_stopped_at_us` is per run, never bulk-set, inherited, or copied when a new attempt is created; a `failed`/`interrupted` row with `worker_stopped_at_us IS NULL` is a legal, safe state on purpose.
- §9.4: confirmation is obtained only by an affirmative act — terminate descendants, wait until reaped and probe the recorded set dead, then `mark_worker_stopped` (provided by task 04) in one BEGIN IMMEDIATE; files are cleaned only after that commit (§4.2).
- §9.5: the contract does not degrade to "assume it stopped"; clearing the block means recording an operator confirmation through the already-declared `OperatorConfirmation | None = None` `confirmation=` keyword parameter of task 04's `Repository.mark_worker_stopped` — not a separate method — and who may assert it is Q11. Task 11 owns the gate and the refusal path, not the commit.
- §5.2: recovery writes through task 04's repository transactions only; no nested or independent commits.

## Acceptance

- Synthetic restart tests prove the documented queued-work policy and honest interruption of active attempts per the §9.3 determination table; accepted work/settings survive restart, and failed acceptance is not reported as durable success.
- Recovery-policy tests run against task 09's probe interface with a controllable fake for policy branches; they test policy, not OS probing, and make no OS process-lifecycle claim — a test that used a fake or injected probe must never be described as OS process-lifecycle evidence. Adapter tests in task 09 and later integration tests may exercise real OS processes and may claim OS process-lifecycle validation.
- With Q11 unresolved, recovery correctly leaves `worker_stopped_at_us` NULL and the run stays blocked — that is the correct safe state, not a defect, and tests must assert it as such rather than "fixing" it.
- Duplicate scheduling, stale completion, retry and cancellation races cannot silently corrupt authoritative state; recovery never writes to a run whose `ended_at_us` is already set, so an older unresolved block survives any number of later recoveries and attempts.
- Single-host execution serialization and the supported process count are documented; database unavailability/contention and dispatch failures produce bounded, explicit outcomes with no fallback JSON authority; tests use temporary databases/files and fake workers.

## Open decisions affecting this task

- Q5 — approved queued-job restart policy (restore / pause / operator action): gates whether startup recovery re-enqueues durable `queued` rows or reports them; until decided, the conservative behavior above applies.
- Q11 — who may clear `cleanup_blocked` when liveness cannot be proven (§9.5): gates this task's recovery path and the clearing path; with Q11 unresolved the run stays blocked with `worker_stopped_at_us` NULL.

## Handoff

Not started. At completion report: head SHA recorded on draft PR #27; transition and restart policies; the probe-interface consumption contract; integration points; actual test commands/results/skips; limitations and cutover blockers. Keep the PR draft. Do not merge, deploy, migrate live data, restart services, access real interviews, or claim real GPU/deployment validation from mocked tests.
