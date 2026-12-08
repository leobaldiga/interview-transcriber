# SQLite task 01: persistence audit and contracts

Status: audit, contracts, typed record declarations, fixtures and route
characterization tests delivered; **revised to close contract-review findings
1–5** (deletion protocol, publication safety, ownership/concurrency invariants,
typed shared records, real route characterization). Focused and full suites
executed and passing. Remains draft pending renewed contract review.
Integration branch: feature/sqlite
Task branch: task/sqlite-01-contracts
PR base: feature/sqlite
Dependencies: none. This task must be reviewed before dependent implementation
begins. Task 02 is blocked on that review, not on missing definitions.

## Agent instructions

Read docs/sqlite-migration-plan.md and inspect the latest repository state. Complete this narrowly scoped task on this branch and update its draft PR. Do not merge, deploy, migrate live data, restart services, assign other agents, or alter unrelated model-loading work.

## Scope

Audit all persistence reads/writes: uploads and conversions; job metadata, queue, status, cancellation, retries and deletion; transcript generation and human edits; speaker operations; exports; groups; dictionaries; any existing chat/analysis data; MCP search and retrieval; temporary files and cleanup. Identify actual current behavior, not assumed features.

Document each data type's location, reader/writer functions, authoritative representation, duplication/conflict risks, retention/deletion semantics, API/MCP consumers, and proposed migration destination. Trace editor persistence in particular so original machine content and later edits are not confused.

Define the shared contracts for subsequent independent agents:
- schema and entity relationships, keys, constraints, indexes, timestamp precision and revision semantics;
- repository method signatures, record types, pagination and error contracts;
- connection and transaction ownership and blocking/async boundaries;
- root-identifier plus relative-path representation and external-root mapping;
- file publication/deletion lifecycle interfaces;
- durable job/run state transitions and supported process count;
- normalized legacy import records, provenance/checkpoint format, conflict rules and report schema;
- public API/MCP compatibility fixtures and authority/cutover rules.

Choose concrete proposed module/file ownership for subsequent tasks. Keep this PR limited to documentation, dependency-free contract declarations if useful, synthetic fixtures, and characterization tests. Do not implement SQLite repositories or rewire production behavior.

## Deliverables

- docs/sqlite/persistence-audit.md with source references.
- docs/sqlite/contracts.md with schema, signatures, relationships and decisions.
- Synthetic legacy fixtures and representative API-response examples in an appropriately named test fixture directory.
- Explicit unresolved questions/blockers and dependency/ownership notes for tasks 02-12.

## Acceptance

- Every persisted data type has an identified owner and migration destination.
- Canonical transcript/edit representation is established from source.
- Subsequent tasks have exact compatible interfaces, not independent competing designs.
- Conflicting or ambiguous legacy records have an explicit reporting/resolution policy.
- No production behavior changes or sensitive data are introduced.
- Existing relevant tests and new characterization tests run; report actual results and limitations.

## Handoff

Head SHA: recorded on draft PR #17 (branch `task/sqlite-01-contracts`); the task
branch head is the deliverable, and the exact SHA is quoted in the PR body rather
than here so this file cannot disagree with the commit that contains it.

### Contract-review resolution

| Finding | Resolution | Where |
|---|---|---|
| 1 — deletion vs. cleanup contract incompatible; cascade destroys retained paths; recordings have no deletion lifecycle | Cascading metadata deletion removed entirely. Chosen protocol: **durable tombstones** (`jobs.deletion_state='cleanup_pending'`, artifacts `delete_pending` → `deleted` with paths retained). Explicit ordering authorization → physical cleanup → final metadata removal; per-artifact idempotent retry; already-missing files count as success; crash table for every stage; separate recording-deletion protocol with reference re-check inside `BEGIN IMMEDIATE` as the race boundary; terminal worker confirmation before cleanup; report-first reconciliation (no deletion on mere absence of references); explicit FK deletion-rule table. | `contracts.md` §2.2, §4.1–4.6 |
| 2 — “atomic replace then commit” can leave old metadata pointing at new bytes | Unique immutable destination per generation (`jobs/<public_id>/<revision_id>/<kind>-<artifact_id>.<ext>`, `UQ(root_id,relative_path)`); bytes staged/renamed outside the transaction; single `BEGIN IMMEDIATE` promotion of artifact rows + `current_revision_id`; failure table for staging, partial multi-file rename, DB commit, and post-commit cleanup; referenced-vs-orphan distinction; metadata-based resolution for preview/download so durable files need not use mutable legacy names. | `contracts.md` §5.1–5.5 |
| 3 — ownership and optimistic edit concurrency undefined | Invariant/enforcement table (which rules are SQL composite FKs vs. repository validation); parent revisions may cross runs within one job, never across jobs; `current_run_id`/`current_revision_id` decoupled so failed newer attempts do not steal selection; three-state precondition (`UNSET` vs. explicit `None` vs. id); `Conflict{code:'stale_revision', current}`; conflicting child revision rolled back, not retained; whole edit in one short transaction. | `contracts.md` §3.1–3.4 |
| 4 — shared record/service contracts incomplete | Dependency-free typed declarations for jobs/runs/revisions/segments/speakers/artifacts/dictionary/import/paging/errors plus explicit allowed-transition matrix, atomic acceptance operation, and enqueue-failure behavior; service interfaces with per-task ownership for tasks 02–10. | `docs/sqlite/records.md`; `contracts.md` §6, §9.1–9.2, §14 |
| 5 — fixture consistency test did not prove real API behavior | Tests split into explicitly labelled `SYNTHETIC FIXTURE SHAPE` and `ROUTE CHARACTERIZATION` scopes; route tests drive job detail, words, manual save, speaker rename, speaker merge, preview/download and recorded 400/404 bodies through `TestClient` with storage redirected to a temp root before startup; no persistence mocking; Thai text, word order, speaker labels and full float timing preserved; drift proven to fail by mutation. | `tests/test_sqlite_contracts.py`; `tests/fixtures/sqlite_contracts/api/`; `contracts.md` §13 |

Additional discrepancies reconciled while revising: dictionary `scope_key`
uniqueness replaced with `scope_kind`+`group_id` and two partial indexes (a
single nullable composite key cannot make global rows unique in SQLite);
`current_*` pointer FKs are `NO ACTION DEFERRABLE` rather than
`SET NULL` (a composite `SET NULL` would try to null `public_id`); `artifacts.job_id` is
constrained to equal its run's job; at most one open attempt per job is a partial
unique index; a **genuinely TXT-only** job keeps `GET /api/words/{id}` at today's
`404 "Word data not found"` instead of inventing an empty-words payload, while a
timed job that receives a plaintext edit keeps serving its timed data (§10.1).

### Second contract-review resolution (this revision)

| Finding | Resolution | Where |
|---|---|---|
| 1 — success finalization was circular (select ⇒ run terminal; complete ⇒ promoted revision) | One atomic `Repository.finalize_success` performs: validate ownership and `row_version`, insert revision + segments + speakers, insert artifact rows from already-published files, mark the run terminal, select the revision, set job status/pointers/version, append the event — in one `BEGIN IMMEDIATE`. Preconditions are evaluated against the transaction's **final** state, and no step requires a pre-existing selection, so `building_outputs → complete` is legal on the first attempt. Documented: stale version, cancellation, tombstoned job, failed commit (nothing half-finalized; bytes stay unreferenced), repeated invocation. `RunResult` no longer admits `complete`; `finalize_success` is the only path, `finish_run` is non-success only. Every other transcript write is one of the three commands in the third-review row below (superseded since this row was written: `commit_revision` no longer exists as a single method). | `contracts.md` §3.4, §3.5, §9.1, §17 W1; `records.md` `FinalizeSuccess`/`FinalizeOutcome`/`RunResult` |
| 2 — plaintext edits were justified by TXT-only 404s | Two situations are separated: (a) a genuinely TXT-only job (`timed_revision_id IS NULL`) keeps today's words/SRT 404s; (b) a **timed** job receiving a plaintext edit keeps words/JSON/SRT fully served from the unchanged `timed_revision_id`, because `current_revision_id` (plaintext authority) and `timed_revision_id` (timed authority) are separate pointers. Preserved timings are identified as the structured source's, explicitly **not** an alignment of the edited text; changing that policy is unapproved and blocked on Q2. The route characterization test now retrieves words and SRT after a manual save and asserts they are byte-identical to before. | `contracts.md` §3.6, §5.5, §10.1, §17 W3; `tests/test_sqlite_contracts.py` |
| 3 — `cancel_requested` had no `interrupted` path; startup recovery contradicted the matrix | Startup recovery is specified per durable process fact (worker pid alive/dead/unknowable, cancelling or not) with an explicit transition row for each; queued cancellation with no launched worker is distinguished from active cancellation; `cancel_requested → interrupted` added; `worker_stopped_at_us` is defined as affirmative proof that no process can still write, obtained by reap→wait→probe, and is the gate evaluated *inside* the deletion transaction. When liveness cannot be proven, the run becomes `interrupted`, deletion returns `409 worker_unconfirmed`, and an auditable `operator_confirmation` row is required to clear it. | `contracts.md` §2.1 (`runs`, `operator_confirmation`), §4.2–4.3, §9.1, §9.3–9.5, §17 W4/W5 |
| 4 — filesystem preparation and DB commitment did not compose | Two layers, one owner per layer: `ArtifactService.prepare` writes bytes and commits nothing, returning `PreparedArtifact` (id allocated before writing, no `generation` in the path); exactly one `Repository` unit of work (`finalize_success` or one of `commit_edit_revision`/`select_revision`/`attach_artifacts`) inserts rows + pointers + run/job state. `ArtifactService.publish` is removed because it could not express whether it committed. Artifact id allocation, generation assignment, and path fixing are each placed explicitly; nested commits are prohibited; no-clobber rename is the overwrite protection, with `UQ(root_id,relative_path)` demoted to an after-the-fact check. | `contracts.md` §5.1–5.2, §6; `records.md` `PreparedArtifact`, `ArtifactRole` |
| 5 — promotion silently authorized deleting superseded exports while retention was undecided | Promotion authorizes nothing: it inserts published rows and moves pointers, never sets `delete_pending` and never unlinks. Superseded and older-generation artifacts are **retained** by default while Q9 is open; cleanup requires an explicit recorded authorization. Artifact resolution is one query with a total order (`generation DESC, created_at_us DESC, id DESC`), so historical replay is deterministic; missing/deleted exports are regenerated from immutable revision data via `ensure_exports`, conditional on the pointer not having moved; genuinely unreferenced leftovers stay report-only. | `contracts.md` §5.4–5.5, §15 Q9, §17 W6/W7 |

### Third contract-review resolution (this revision)

| Finding | Resolution | Where |
|---|---|---|
| 1 — retry could bypass an unresolved-worker block | One named predicate, `may_still_write(job) = EXISTS(run WHERE ended_at_us IS NOT NULL AND worker_stopped_at_us IS NULL)`, evaluated over **every** run of a job and never narrowed to `current_run_id`/the latest attempt. Enforced in three transactions: `create_run` (retry) rejects with `Conflict{code:'worker_still_running'}`, `claim_worker` evaluates it globally plus a PID probe and fails closed, `authorize_deletion` requires it to be false before writing the tombstone. Confirmation is per run and never copied, so completing a newer Run 2 cannot clear Run 1's NULL. Classification: `provenance='legacy_import'` cannot still write (no process was ever launched by this app), a never-launched `queued` run is closed with `worker_stopped_at_us` set, and a runtime run closed while liveness is unprovable keeps `NULL` and blocks retry **and** deletion until an audited `operator_confirmation` (Q11). | `contracts.md` §3.7, §4.2–4.3, §9.1, §9.3–9.5, §17 W8; `records.md` `Run.provenance` |
| 2 — edit creation, historical selection and export repair were one conflated command | Split into three atomic commands with distinct input records and preconditions: `commit_edit_revision` (`EditRevision`: creates a revision, optionally selects it), `select_revision` (`SelectRevision`: existing revision only, pointer changes), `attach_artifacts` (`ArtifactAttachment`: no revision, no pointer change, repair only). Repair validates the **role's own** pointer — `timed_revision_id` for JSON/SRT, `current_revision_id` for TXT — so repairing R1's SRT after a plaintext save (`current_revision_id=R2`) succeeds and never reselects plaintext. Filesystem preparation stays outside the transaction; one repository call per user action; conflicts (`stale_job`, `stale_revision`, `artifact_target_mismatch`) roll back and leave rendered files as report-only orphans. `ensure_exports` now takes an explicit `role` and dispatches to exactly one of those commands. | `contracts.md` §3.4a–3.4d, §5.5, §6, §17 W7/W9/W10; `records.md` `EditRevision`/`SelectRevision`/`ArtifactAttachment`/`RevisionOutcome` |
| 3 — typed records lacked the identifiers the workflow needs | `timed_revision_id` carried on `JobDetail`, `JobSummary` and `RevisionOutcome` so split pointers are detectable without a detail read; `PreparedArtifact` names its `job_id`/`run_id`/`revision_id` and the commit validates that ownership transactionally; revision ids are allocated by `allocate_revision_id()` **before** filesystem preparation and carried through draft → preparation → commit so paths and rows cannot disagree; `FinalizeSuccess.expected_version` is required (no `= 0` default); `Unset` is a concrete single-instance `UnsetType` in `str | None | UnsetType` (`RevisionPrecondition`), never `object`. | `records.md`; `contracts.md` §5–6 |
| 4A — row-version and status contradictions | `row_version` increments exactly once per successful logical mutation; an idempotent no-op returns the row unchanged without incrementing and writes no event. | `contracts.md` §3.1, §3.4d |
| 4B — attempt status vs transcript selection | Transcript selection is not a status transition: `jobs.status` follows the latest attempt's execution state and the three commands never change it, so a `failed` job with an older revision selected stays `failed`. The matrix row permitting `failed/interrupted → complete` on edit is removed. | `contracts.md` §3.4d, §9.1 |
| 4C — task ownership drift | Task 03 is the legacy importer only (writes `provenance='legacy_import'`, no worker adapter, no `finalize_success`); artifact preparation is 04; runtime worker adapter, claim, reaping and recovery are 05; export render/repair is 07. Prose, ownership tables, signatures and handoffs reconcile. | `contracts.md` §6, §12, §14; `records.md` import table |
| 4D — claimed `revision_id` in words responses | The characterized fixture has no `revision_id`; the claim is removed. Current behavior is characterized as unchanged, and adding such a field is recorded as a separate additive API proposal requiring approval with Q2 — not implemented, not assumed, no route modified. | `contracts.md` §10.1, §17 W3; `tests/fixtures/sqlite_contracts/api/words-response.json` |

Design walkthroughs for the ten scenarios are in `contracts.md` §17 and are
design checks only — no process was killed, no disk filled, no SQLite database
created, and no fault was injected.

### Tests run

```
cd /opt/data/repos/interview-transcriber
.venv/bin/python -m pytest tests/test_sqlite_contracts.py -v   # 8 passed, 3 warnings, 0.24s
.venv/bin/python -m pytest tests/ -q                          # 261 passed, 0 skipped, 4 warnings, 4.02s
```

Python 3.14.7, pytest 9.2.0, FastAPI 0.165.2, Linux. Warnings are pre-existing
deprecations (`on_event`, `starlette.testclient`/`httpx2`,
`pydantic_settings`). No base-branch baseline was re-captured in this revision;
the earlier `feature/sqlite` measurement (253 passed with venv; 252 + 1 skip for
`no worker interpreter in sandbox` without it) stands as prior evidence only.
These runs validate source-level contracts and route behavior; they say nothing
about migration correctness, crash safety, filesystem durability, backup/restore,
or deployment regression-freedom.

### Still requires operator/product decisions

Q1 conflicting legacy transcript authority; Q2 text-only vs. structured editor
after cutover (blocks any change to §10.1's preserved-timed-data policy, not the
migration); Q3 size/retention limits; Q4 deployment storage roots; Q5 queued-job
restart policy; Q6 same-name upload and index/per-job conflict resolution; Q7 no
tested backup/restore procedure (blocks cutover); Q8 WAL/NFS validation; Q9
superseded-artifact retention and who authorizes cleanup (blocks task 11's
retention job); Q10 recording-deletion UI surface; Q11 who may assert
`worker_stopped` when liveness cannot be proven (blocks §9.5's clearing path).
See `contracts.md` §15.

### Downstream

"Unblocked" here means only "may begin against a declared contract", not "will
work" — this document defines interfaces, it does not validate an implementation.

- **02 (schema/repository)** — may start once this revision is reviewed. Owns
  `finalize_success`, the three §3.4a–c commands, `create_run`/`claim_worker`/
  `authorize_deletion` with the §3.7 predicate, `resolve_artifact`,
  `mark_worker_stopped`, and must ship the §3.7 implementation-stage test.
- **03 (importer)** — needs 02. Importer only; no worker adapter, no
  `finalize_success`.
- **04 (media roots/files)** — needs 02. `prepare` only, never commits.
- **05 (jobs/queue)** — needs 02+04. Runtime worker adapter, transitions, claim,
  cancel/reap and startup recovery.
- **06 (transcript revisions)** — needs 02+04.
- **07 (exports)** — needs 04+06.
- **08 (groups/dictionaries)** — needs 02.
- **09 (browser/API parity)** — needs 05–08.
- **10 (MCP parity)** — needs 09.
- **11 (operations)** — needs 02–10 **and** Q9/Q11; with Q11 unresolved its
  recovery path cannot clear a liveness-unproven run.
- **12 (cutover)** — needs everything, plus Q1/Q6/Q7 and explicit operator
  approval.

This task makes no claim of migration correctness, crash safety, process-lifecycle
safety, filesystem durability, backup/restore validation, or deployment
regression-freedom; no fault was injected and no SQLite database was created.
Keep PR #17 draft until renewed contract review. Do not mark the audit complete
merely because this task brief exists.
