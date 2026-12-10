# SQLite task 01: persistence audit and contracts

Status: audit, contracts, typed record declarations, fixtures and route
characterization tests delivered; revised across six contract-review rounds
(deletion protocol, publication safety, ownership/concurrency invariants, typed
shared records, real route characterization, all-runs worker safety, split
repair-vs-selection interfaces, a mechanically validated declaration set, the
domain-error construction scheme, and a full-source completion pass). Focused,
declaration-validation and full suites executed fresh for this revision.
Contract review of this task is closed at the head recorded in the PR; the
remaining gates are the product decisions below, not missing definitions.
Integration branch: feature/sqlite
Task branch: task/sqlite-01-contracts
PR base: feature/sqlite
Dependencies: none. Task 02 reads this contract as its input; it is not blocked
on further definition work here.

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
| 5 — promotion silently authorized deleting superseded exports while retention was undecided | Promotion authorizes nothing: it inserts published rows and moves pointers, never sets `delete_pending` and never unlinks. Superseded and older-generation artifacts are **retained** by default while Q9 is open; cleanup requires an explicit recorded authorization. Artifact resolution is one query with a total order (`generation DESC, created_at_us DESC, id DESC`), so historical replay is deterministic; missing/deleted exports are regenerated from immutable revision data by `ExportService.prepare_exports` (write-free) followed by exactly one repository write, conditional on the pointer not having moved; genuinely unreferenced leftovers stay report-only. | `contracts.md` §5.4–5.5, §15 Q9, §17 W6/W7 |

### Third contract-review resolution (this revision)

| Finding | Resolution | Where |
|---|---|---|
| 1 — retry could bypass an unresolved-worker block | The earlier one-line fragment that stood here was incomplete (no `provenance`, no `status <> 'queued'`, nothing about open runs) and is **superseded — do not implement it.** The one canonical definition is `contracts.md` §3.7, with the executable SQL for each of the three enforcement points in §3.7 points 1–2 and §9.4; this table keeps no second copy of it. Preserve these distinctions when implementing: (a) **per-job** retry (`create_run`) and deletion (`authorize_deletion`) evaluate the predicate over that job's runs, while the **global** worker-slot claim (`claim_worker`) evaluates a wider gate over all jobs that also covers open runs; (b) **open** runs block the claim by that open-run term and block retry because the job is already in flight — they are not what the per-job predicate reports; (c) a **terminal-but-unconfirmed runtime** run is what the per-job predicate reports, and it blocks retry, deletion, *and* the global claim; (d) `provenance='legacy_import'` can never still write and a never-launched `queued` run is closed with `worker_stopped_at_us` set, so legacy jobs stay deletable without asserting that an unknown historical worker stopped; (e) **positive** PID evidence is `Conflict{code:'worker_still_running'}` and is raised only on the claim path, while **unproven** liveness is `Conflict{code:'worker_unconfirmed'}` (`records.md` §6.2) — the predicate itself is database-only and can never assert a live process. Enforced in three transactions: `create_run` (retry) rejects with `worker_unconfirmed`, `claim_worker` evaluates the global gate plus a PID probe and fails closed, `authorize_deletion` requires the per-job predicate false before writing the tombstone. Confirmation is per run and never copied, so completing a newer Run 2 cannot clear Run 1's NULL; an audited `operator_confirmation` (Q11) is the only other way out. | `contracts.md` §3.7, §4.2–4.3, §9.1, §9.3–9.5, §17 W8; `records.md` `Run.provenance`, §6.2 |
| 2 — edit creation, historical selection and export repair were one conflated command | Split into three atomic commands with distinct input records and preconditions: `commit_edit_revision` (`EditRevision`: creates a revision, optionally selects it), `select_revision` (`SelectRevision`: existing revision only, pointer changes), `attach_artifacts` (`ArtifactAttachment`: no revision, no pointer change, repair only). Repair validates the **role's own** pointer — `timed_revision_id` for JSON/SRT, `current_revision_id` for TXT — so repairing R1's SRT after a plaintext save (`current_revision_id=R2`) succeeds and never reselects plaintext. Filesystem preparation stays outside the transaction; one repository call per user action; conflicts (`stale_job`, `stale_revision`, `artifact_target_mismatch`) roll back and leave rendered files as report-only orphans. `ExportService.prepare_exports` prepares without writing; only the explicitly chosen command moves a pointer (superseded in the fourth-review row below by the repair/selection split). | `contracts.md` §3.4a–3.4d, §5.5, §6, §17 W7/W9/W10; `records.md` `EditRevision`/`SelectRevision`/`ArtifactAttachment`/`RevisionOutcome` |
| 3 — typed records lacked the identifiers the workflow needs | `timed_revision_id` carried on `JobDetail`, `JobSummary` and `RevisionOutcome` so split pointers are detectable without a detail read; `PreparedArtifact` names its `job_id`/`run_id`/`revision_id` and the commit validates that ownership transactionally; revision ids are allocated by `allocate_revision_id()` **before** filesystem preparation and carried through draft → preparation → commit so paths and rows cannot disagree; `FinalizeSuccess.expected_version` is required (no `= 0` default); `Unset` is a concrete single-instance `UnsetType` in `str | None | UnsetType` (`RevisionPrecondition`), never `object`. | `records.md`; `contracts.md` §5–6 |
| 4A — row-version and status contradictions | `row_version` increments exactly once per successful logical mutation; an idempotent no-op returns the row unchanged without incrementing and writes no event. | `contracts.md` §3.1, §3.4d |
| 4B — attempt status vs transcript selection | Transcript selection is not a status transition: `jobs.status` follows the latest attempt's execution state and the three commands never change it, so a `failed` job with an older revision selected stays `failed`. The matrix row permitting `failed/interrupted → complete` on edit is removed. | `contracts.md` §3.4d, §9.1 |
| 4C — task ownership drift | Task 03 is the legacy importer only (writes `provenance='legacy_import'`, no worker adapter, no `finalize_success`); artifact preparation is 04; runtime worker adapter, claim, reaping and recovery are 05; export render/repair is 07. Prose, ownership tables, signatures and handoffs reconcile. | `contracts.md` §6, §12, §14; `records.md` import table |
| 4D — claimed `revision_id` in words responses | The characterized fixture has no `revision_id`; the claim is removed. Current behavior is characterized as unchanged, and adding such a field is recorded as a separate additive API proposal requiring approval with Q2 — not implemented, not assumed, no route modified. | `contracts.md` §10.1, §17 W3; `tests/fixtures/sqlite_contracts/api/words-response.json` |

Design walkthroughs for the ten scenarios are in `contracts.md` §17 and are
design checks only — no process was killed, no disk filled, no SQLite database
created, and no fault was injected.

### Fourth contract-review resolution (previous revision)

| Finding | Resolution | Where |
|---|---|---|
| 1 — `FinalizeSuccess` could not be constructed (required field after a defaulted one); declarations were never checked as a whole | Field order fixed (`expected_version` before `observed_compute_json`) while keeping it mandatory and keeping every declaration an ordinary frozen dataclass. The file now states its format in-band: its `python` blocks are, in order, one module, header first. New `tests/test_sqlite_record_declarations.py` (`DECLARATION VALIDATION`, a third evidence category) materializes all blocks into a real module, resolves **every** annotation with `typing.get_type_hints` (so an undeclared referenced type cannot hide behind `from __future__ import annotations`), constructs all 48 records from their required fields, asserts `expected_version` is the last required field, and pins `AttachmentRole` vs `ArtifactRole` and the absence of empty-string revision sentinels. Stdlib + pytest only; no application import, no database, no production module added. Mutation-checked by restoring the old field order. | `docs/sqlite/records.md` §0, `FinalizeSuccess`; `tests/test_sqlite_record_declarations.py` |
| 2 — `ensure_exports` meant both "repair" and "select" with identical arguments | Removed. Repair: `ExportService.prepare_exports` (read/render/prepare only — no row, no pointer — returns `PreparedExports` carrying `prepared` (possibly empty) plus the `observed_pointer`/`observed_version` it read) then `ExportService.repair_exports` = prepare + exactly one `Repository.attach_artifacts`. Selection: `TranscriptService.select_revision` takes `prepared_artifacts` and is the **only** pointer-moving command; the caller's `expected_current_revision_id`/`expected_version` are preserved and never re-based on freshly observed values, so a race surfaces as `stale_job`/`stale_revision`. Selection never calls a helper that commits first. W7 (select R1) and W9 (repair R1's timed exports, keep plaintext R2 current) now differ by command, not by arguments. | `contracts.md` §3.4b, §3.4c, §5.5, §6, §8, §17 W7/W9/W10; `records.md` `PreparedExports`, `AttachmentRole` |
| 3 — `ArtifactAttachment` allowed `role='run_audio'` while requiring a revision pointer that audio cannot have | Option A (smallest justified fix): run-audio repair is **explicitly out of scope**. `AttachmentRole = Literal['current_text','timed']` is the attachment surface; `ArtifactRole` keeps `run_audio` for *read resolution* only; `role='run_audio'` is a `ValidationError` in `attach_artifacts`; `PreparedArtifact.revision_id: str | None` with `None` → SQL `NULL`; schema `CHK((kind='audio_conversion') = (revision_id IS NULL))`. Audio rows are attached by `finalize_success` (the run-lifecycle write that produces them) and require no new command. No converted-audio repair feature was added. | `contracts.md` §2.1, §3.4c, §5.5, §6; `records.md` §2b rule 3, `ArtifactRole`/`AttachmentRole`, `PreparedArtifact` |
| 4A — boundary types named but never declared | `WorkerProbe`, `WorkerClaim`, `RecoveryReport`, `OperatorConfirmation` are now typed cross-task records (task 05 owns behaviour, task 02 stores them) and are referenced from §6 signatures and the per-task import table. | `records.md` §6.1, §7; `contracts.md` §6 |
| 4B — `worker_still_running` / `worker_unconfirmed` used interchangeably | One code per condition, tabulated: `worker_unconfirmed` = predicate blocks and liveness is unproven (`create_run`, `authorize_deletion`, inconclusive claim probe); `worker_still_running` = only where a PID probe positively reports a recorded worker alive (claim path). Retry row, transition matrix, §3.7 points 1–3 and W8 reconciled. | `records.md` §6.2; `contracts.md` §3.7, §9.1, §17 W8 |
| 4C — implementation-stage worker-safety tests understated | §3.7 now requires tasks 02/05 to test: open active run blocks a claim globally; terminal-unconfirmed run also blocks claims; claim/spawn/PID-recording crash windows fail closed; imported-run exclusion relies on the quiesced import/cutover boundary; a newer confirmed run cannot hide an older unresolved one. Stated as future acceptance requirements, not simulated here. | `contracts.md` §3.7 |

### Fifth contract-review resolution (this revision)

| Finding | Resolution | Where |
|---|---|---|
| 1 — §6 errors were annotation-only: no `__init__`, so `code`/`message` were never set and the documented keyword form raised `TypeError` | One declared construction scheme, no framework, no dependency: `Type(code, message, **details)` with `code` and `message` required (positional or keyword), every subtype detail keyword-only with a default, the constructor assigning each declared attribute, `str(err) == "<code>: <message>"` and `Exception.args[0]` carrying the message. Details: `ValidationError.field`, `NotFound.entity_kind`/`entity_id`, `Conflict.current`/`detail`, `StorageError.root_id`/`relative_path`, `StorageUnavailable.retryable=False`. Taxonomy and 400/404/409/500/503 mapping unchanged; classes stay plain `Exception` subclasses, not dataclasses. Declaration validation now resolves annotations on the exception declarations too (claim narrowed from "every annotation" to "every record and error annotation" on both sides), constructs all six errors, and asserts attributes/defaults/`str()`/subclassing. Mutation-checked by restoring the annotation-only shape (2 focused tests failed). | `records.md` §0, §6, §6.2; `tests/test_sqlite_record_declarations.py` |
| 2 — the handoff still carried the obsolete `may_still_write` formula | The obsolete fragment is **removed** and marked superseded rather than reproduced; the handoff now **references** the canonical definition (§3.7, SQL §9.4) instead of maintaining a second copy, and spells out the distinctions to preserve: per-job retry/delete checks vs. the global claim; open runs vs. terminal-but-unconfirmed runtime runs; the eligible claim target vs. other blocking runs; `runtime` vs `legacy_import` provenance; positive PID evidence (`worker_still_running`) vs. unproven liveness (`worker_unconfirmed`). No new worker protocol was invented. | `tasks/01-contracts.md` (row 1, both tables); `contracts.md` §3.7, §9.4 |
| 3 — "last required field" was implied, not asserted | The test keeps its name and now asserts both: `expected_version` precedes the first defaulted field **and** is the final field whose default is `MISSING`. Field order and optionality untouched. | `tests/test_sqlite_record_declarations.py` |
| 4 — bounded consistency audit requested | Audited §3.4c/§5.5, §3.7/§9.4, §6 against `records.md`, and §17 W7/W9/W10. Repair never selects; selection never calls a committing repair helper; preparation never re-bases caller expectations; run-audio repair stays out of scope. One stale shape found and fixed: §17 W8's `detail:{runs:['run1']}` (JSON-ish mapping) → `detail=('run1',)` per the declared tuple field. No new architectural decision was required. | `contracts.md` §17 W8; audit narrative in `persistence-audit.md` |

### Sixth — completion review of the full source (this revision)

The earlier reviews saw excerpts of `contracts.md`/`records.md`. This revision
re-read every file in full and re-checked the four remaining areas end to end.

| Area | Result |
|---|---|
| §3.4c / §5.5 — repair vs selection | Consistent: `attach_artifacts` mutates no pointer, selection = write-free `prepare_exports` + one `Repository.select_revision` and never `repair_exports`, empty preparation is a §3.4d no-op that still checks `row_version`, a selecting caller's expectations are never re-based, repair resolves the role's own pointer (split-pointer case W9), run-audio repair is rejected by `AttachmentRole`. No change required. |
| §3.7 / §9.4 — worker claim gate | **One gap, corrected:** the global claim SQL ranged over terminal runs only (`ended_at_us IS NOT NULL`), so an open `transcribing` run in another job — including one that died before recording `worker_pid` — did not block a claim, contradicting §3.7 requirement (d)/(f) and the classification table. The gate is now stated once in §3.7 point 2 and §9.4 as `may_still_write` over all jobs **plus** every open `status<>'queued'` runtime run, with the queued claim target excluded by `status <> 'queued'`. `may_still_write(job)` itself, and the per-job retry/deletion checks, are unchanged. |
| §6 against `records.md` | Types, nullability, defaults and single-owner transaction boundaries agree. **One drift, corrected:** the §14 row for task 04 still said it "drives `attach_artifacts` repairs"; repair belongs to task 07's `ExportService.repair_exports` (§3.4c, §6, `records.md` §7), so the row now says task 04 only prepares bytes and drives no repository command. |
| §17 W7 / W9 / W10 | Follow the declared commands and preconditions; no expectation refresh, no conflation of selection/editing/repair. Design checks only, no functional claim. |

Finishing changes in the same revision: the handoff and audit no longer reproduce
a second "current" worker formula (they cite §3.7/§9.4 and keep the distinctions),
and two negative declaration tests were added —
`test_domain_error_code_and_message_cannot_be_omitted` and
`test_domain_error_details_are_keyword_only` — with a mutation check for each
(defaulting `code`/`message`; dropping `Conflict.__init__`'s `*,` marker). Neither
correction alters a record shape, an interface signature, or a product decision.

### Tests run

```
cd /opt/data/repos/interview-transcriber
.venv/bin/python -m pytest tests/test_sqlite_contracts.py -v              # 8 passed, 3 warnings, 0.24s
.venv/bin/python -m pytest tests/test_sqlite_record_declarations.py -q    # 15 passed, 0 warnings, 0.04s
.venv/bin/python -m pytest tests/ -q                                      # 276 passed, 0 skipped, 4 warnings, 4.12s
git diff --check                                                          # clean
```

Python 3.14.7, pytest 9.2.0, FastAPI 0.165.2, Linux. Warnings are pre-existing
deprecations (`on_event`, `starlette.testclient`/`httpx2`,
`pydantic_settings`). The base-branch baseline (**252 passed / 1 skipped / 0
failed**, skip `tests/test_app_compute.py:344`, no worker interpreter) was
captured with a detached worktree at `feature/sqlite` =
`c082af7b6f0ae5e24e32b5e9b56be857b6826686` in an earlier round; the base has
not moved since (`git ls-remote` re-checked this round), so it is labelled prior
evidence rather than re-run. The branch collects 23 more tests than the base
(8 route characterization + 15 declaration validation); no base test regressed.
Counts quoted in earlier rounds of this document are prior runs, not evidence
for this head.

Three evidence categories are kept distinct and none substitutes for another:
`DECLARATION VALIDATION` (the new file — materializability of
`docs/sqlite/records.md` only), `ROUTE CHARACTERIZATION` (current app behavior,
not future SQLite routes), and `SYNTHETIC FIXTURE SHAPE` (hand-authored JSON).
None of these runs validate migration correctness, crash safety, process
lifecycle, filesystem durability, backup/restore, or deployment
regression-freedom.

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

> **Historical review history.** The task numbers and labels in the first list below are §14's pre-reconciliation numbering, kept as written at merge time for review. They are not the current task branches; the canonical owner/dependency mapping is `docs/sqlite/ownership-matrix.md`, which is the current ownership authority and supersedes this list. Read the first list as history, not as current ownership; the canonical list below states current assignments.

"Unblocked" here means only "may begin against a declared contract", not "will
work" — this document defines interfaces, it does not validate an implementation.

**Historical §14 numbering (pre-reconciliation; review history only — superseded by the canonical mapping below; current ownership per `docs/sqlite/ownership-matrix.md`):**

- **02 (schema/repository)** — may begin; this contract is its input. Owns
  `finalize_success`, the three §3.4a–c commands, `create_run`/`claim_worker`/
  `authorize_deletion` with the §3.7 predicate **and the §3.7 claim gate
  (including open runs)**, `resolve_artifact`,
  `mark_worker_stopped`, and must ship the §3.7 implementation-stage tests
  (including the all-runs and fail-closed claim cases).
- **03 (importer)** — needs 02. Importer only; no worker adapter, no
  `finalize_success`.
- **04 (media roots/files)** — needs 02. `prepare` only, never commits.
- **05 (jobs/queue)** — needs 02+04. Runtime worker adapter, transitions, claim,
  cancel/reap and startup recovery.
- **06 (transcript revisions)** — needs 02+04.
- **07 (exports)** — needs 04+06. Owns `render`, the write-free
  `prepare_exports` and `repair_exports`; run-audio repair is out of scope (§3.4c).
- **08 (groups/dictionaries)** — needs 02.
- **09 (browser/API parity)** — needs 05–08.
- **10 (MCP parity)** — needs 09.
- **11 (operations)** — needs 02–10 **and** Q9/Q11; with Q11 unresolved its
  recovery path cannot clear a liveness-unproven run.
- **12 (cutover)** — needs everything, plus Q1/Q6/Q7 and explicit operator
  approval.

**Canonical task list (current — per `docs/sqlite/ownership-matrix.md`, the current ownership authority):**

- **02 (db-foundation)** — may begin; this contract is its input. Owns `storage/database.py`, `storage/schema.py`, and the `storage/records.py` / `storage/errors.py` declarations: versioned schema/migrations, connection management, the transaction primitive, and every record type declared in `records.md` §1–§6. Owns no entity or business mutation command.
- **03 (artifact-storage)** — needs 02. `storage/paths.py`, `storage/files.py`, and `ArtifactService.prepare`: filesystem-only preparation; commits nothing; uses `PreparedArtifact` imported from 02.
- **04 (job-repositories)** — needs 02. `storage/repository.py` and every committing command (§6, §7) with its transactional validation; the recovery per-run transaction helper (§8); the only commit owner.
- **05 (transcript-repositories)** — needs 02, 04. Transcript content and policy: revision/merge/rename row construction, speaker rename/merge semantics, dictionary precedence per §11; non-committing row builders only.
- **06 (legacy-scanner)** — needs 02, 03. Read-only legacy scan/normalization/report module and `inspect_legacy` dry run; the legacy record types are imported from 02 and used only here. Task 03 supplies the path/root resolution the scan uses.
- **07 (importer)** — needs 02, 04, 06. `storage/legacy_import.py`: `import_legacy` apply with per-record checkpoints, idempotent on `(root_id, source_path, source_sha256)`, written through 04's committing repository commands; not an exports task.
- **08 (app-storage-seam)** — needs 02, 03, 04. Legacy-side adapter seam and `CatalogService` presentation/orchestration calling 04's committing commands; no direct SQL. Task 03 supplies the publication/file primitives its no-clobber acceptance test uses.
- **09 (job-integration)** — needs 03, 04, 08. `JobService` orchestration and the runtime worker adapter (spawn, PID, reap, probe); adapter tests may claim OS process-lifecycle validation.
- **10 (transcript-integration)** — needs 03, 05, 09. Route/API/MCP adaptation, revision selection, `ExportService.render`, `prepare_exports` (write-free) and `repair_exports` with exactly one `attach_artifacts` call per action.
- **11 (queue-recovery)** — needs 04, 09. Durable queue; startup recovery policy — which runs to close, when, and with what outcome; one-process guard policy; recovery drills (startup-recovery rehearsals over synthetic runs; backup/restore and lock/read-only/full-disk drills belong to 12).
- **12 (cutover-operations)** — needs 02–11 plus Q1, Q6, Q7 and explicit operator approval; Q8 gates real-filesystem deployment validation; Q9 gates retention execution only. Terminal.

This task makes no claim of migration correctness, crash safety, process-lifecycle
safety, filesystem durability, backup/restore validation, or deployment
regression-freedom; no fault was injected and no SQLite database was created.
The contract is review-closed at this head; the remaining gates are the product
decisions above (Q1/Q2/Q6/Q7/Q9/Q11), not missing definitions.

## Post-merge reconciliation (documentation only)

The task 01 contracts in this file are unchanged and remain authoritative for
behavior. Only ownership labels were reconciled, against the canonical matrix
at `docs/sqlite/ownership-matrix.md`, which supersedes the §14 table in
`docs/sqlite/contracts.md` (retained for historical review). No behavioral
contract, record shape, signature, schema semantic or product policy was
modified by this reconciliation; the ownership labels here reflect the merged
contracts as of feature/sqlite @ ef1fb74.

Scope of that reconciliation, stated precisely: the historical §14-numbered list in
**Downstream** above was NOT rewritten. It retains §14's pre-reconciliation
numbering under an explicit historical banner, because those entries record what
was unblocked at merge time and rewriting them would destroy that evidence. The
separate **Canonical task list** immediately below it is the current set of
assignments. A statement that "this list" carries current ownership is ambiguous
unless it names which of the two it means; current owner and dependency
assignments — including the corrected task 02 foundation-only scope, task 04's
own private insertion primitives, and the task 04 → task 05 edge — live in
`docs/sqlite/ownership-matrix.md` and the reconciled task briefs.
