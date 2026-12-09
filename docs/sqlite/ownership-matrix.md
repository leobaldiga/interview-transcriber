# SQLite ownership / dependency / acceptance matrix

This file is the single canonical ownership, dependency and acceptance matrix for
tasks 02–12 of the SQLite migration. It supersedes the table in
`docs/sqlite/contracts.md` §14 ("Ownership / dependency plan", file lines
1469–1483) as the current ownership authority; §14 is retained for historical
review only. Baseline: `feature/sqlite` @ `ef1fb741eb924626a531cf860c9470836b6577ed`
(PR #17 merged). Authority for behavior remains `docs/sqlite/contracts.md` and
`docs/sqlite/records.md` as merged at that commit. This matrix changes ownership
labels only; it does not change signatures, record shapes, schema semantics,
error codes, predicates, or product policy.

## Numbering collision and scope change

The collision (root cause): the §14 table publishes row numbers that do not match
the branch/PR numbering that is authoritative for task identity. §14 says
`03 — importer` and `07 — exports`, while the actual branches make task 03 the
artifact-storage task and task 07 the importer; exports belong to task 10. The
smallest explicit scope change is therefore: §14 rows 02, 05 and 06 are SPLIT
across the branch numbering (02 → 02+04; 05 → 09+11; 06 → 05+10), and §14 rows
03/04/07 are RELABELLED to branches 07/03/10. This is stated openly as a scope
change, not hidden as a renumbering. §14's table is superseded as the current
ownership authority; this file becomes the single current matrix.

## Mapping between contracts §14 rows and task branches

| §14 row | §14 label | Carried by (canonical branch task) | Relation |
|---|---|---|---|
| 02 | schema/repository | 02 db-foundation + 04 job-repositories | split (02 → 02+04) |
| 03 | importer | 07 importer | relabel (03 → 07) |
| 04 | media roots/files | 03 artifact-storage | relabel (04 → 03) |
| 05 | jobs/queue | 09 job-integration + 11 queue-recovery | split (05 → 09+11) |
| 06 | transcript revisions | 05 transcript-repositories + 10 transcript-integration | split (06 → 05+10) |
| 07 | exports | 10 transcript-integration | relabel (07 → 10) |
| 08 | groups/dictionaries | dictionary scope repositories → 05 transcript-repositories; group membership/lifecycle repositories → 04 job-repositories (origin brief line 24 and PR #20 body both assign the group repository layer there); only the `services/catalog.py`-style presentation surface stays with 08 | resolved: group persistence → 04, dictionary persistence → 05, catalog surface → 08 |
| 09 | browser/API parity | 10 transcript-integration (route/API adaptation, `api/` fixtures green) | carried within 10 |
| 10 | MCP parity | 10 transcript-integration (MCP/API parity validation incl. text-only vs timed behavior, §10.1) | carried within 10 |
| 11 | operations | 12 cutover-operations | consolidated into 12 |
| 12 | validation/cutover | 12 cutover-operations | consolidated into 12 |

## Precedence of ownership authorities

1. `docs/sqlite/ownership-matrix.md` (this file) is the ONLY current ownership
   authority.
2. The merged `contracts.md` / `records.md` text is authority for BEHAVIOR:
   record shapes, signatures, schema semantics, error codes, predicates,
   product policy.
3. Every task-number label embedded in `contracts.md` §6 class comments, the
   §9.4 owner table, the §14 table, `records.md` §7, and the
   `tasks/01-contracts.md` "Downstream" list is HISTORICAL (§14's
   pre-reconciliation numbering) and must carry a visible historical banner
   naming this matrix, with its canonical mapping shown.

Canonical mapping of §14 rows to current tasks:

| §14 row | Canonical task(s) |
|---|---|
| 02 | 02 + 04 |
| 03 | 07 |
| 04 | 03 |
| 05 | 09 + 11 |
| 06 | 05 + 10 |
| 07 | 10 |
| 08 | 04 (groups) + 05 (dictionaries) + 08 (catalog surface) |
| 09 | 10 |
| 10 | 10 |
| 11 | 12 |
| 12 | 12 |

## Canonical task matrix

| Task | Branch | PR | Owns | Excludes | Depends on | Blocks | Acceptance summary |
|---|---|---|---|---|---|---|---|
| 02 db-foundation | `task/sqlite-02-db-foundation` | #18 | `storage/database.py`, `storage/schema.py`, `storage/errors.py` (database-level error taxonomy ONLY: unavailable, locked, read-only, corrupt, unsupported-schema); constraint and migration tests; connection management; versioned schema creation/migrations; `foreign_keys` ON for every connection; agreed indexes; the explicit transaction primitive (BEGIN IMMEDIATE unit-of-work context manager); bounded busy handling; journal/WAL policy; deterministic `initialize()` (importing a module must not create a DB or migrate); thread/async-safe connection ownership | every repository/entity command, typed record modules, application endpoints, importer, artifact files, process handling | task 01 contracts (merged) | 03, 06, 04 | Tests prove versioned migrations, FK enforcement, the transaction primitive, bounded busy handling and deterministic `initialize()`. Task 02 owns the TRANSACTION PRIMITIVE only; it owns no transaction that spans tables (those belong to 04). |
| 03 artifact-storage | `task/sqlite-03-artifact-storage` | #19 | `storage/paths.py`, `storage/files.py`, `ArtifactService.prepare` (filesystem only, commits nothing); staging with `O_EXCL`; fsync; no-clobber publication; hashing; report-only orphan detection helpers; physical-cleanup FILE primitives | drives NO repository command; performs NO authorization; physical cleanup means "delete these paths when a caller that holds authorization asks" — it must never decide that deletion is allowed | 02 | 04 | Tests prove `O_EXCL` staging, fsync, no-clobber publication, hashing and report-only orphan detection; no row is ever written and no deletion decision is made here. |
| 04 job-repositories | `task/sqlite-04-job-repositories` | #20 | `storage/records.py` (typed record declarations from records.md — single owner for shared records); `storage/repository.py`; EVERY transaction-spanning command: `finalize_success` (§3.5), `create_run`, `claim_worker`, `authorize_deletion`, `mark_worker_stopped`, `attach_artifacts` (§3.4c), `resolve_artifact` (§5.5), `commit_edit_revision` (§3.4a), `select_revision` (§3.4b); the database-level gates `create_run`, `claim_worker`, `authorize_deletion` and their implementation tests (all evaluate the §3.7 predicate; `claim_worker` evaluates the global form); group membership/event repositories (`groups`, `jobs.group_id`, `deletion_log.entity_kind='group'`; records.md §1 "Catalog: jobs, runs, groups"), with group changes never relocating artifacts; **minimal PRIVATE in-transaction insertion primitives in `storage/repository.py`** (`_insert_revision_row`, `_insert_segment_rows`, `_insert_speaker_rows`) — required by `finalize_success` (§3.5) and `commit_edit_revision` (§3.4a); take already-validated drafts, execute INSERTs inside the caller's BEGIN IMMEDIATE, never open or commit a transaction, and are not public commands | transcript domain logic ONLY (narrowed exclusion): no revision/segment/speaker ROW CONSTRUCTION, no edit-precondition semantics, no speaker merge/rename semantics; no nested or independently committing repository calls (§5.2); does NOT own the insertion primitives' domain behavior (that is 05); does NOT own recovery closure or clearing as declared interfaces (those are the declared `recover_startup()` command and the declared `confirmation=` parameter of `mark_worker_stopped`, respectively) | 02, 03 (PreparedArtifact type for attach_artifacts/publication) | 05, 07, 08, 09, 11, 12 | `finalize_success` is ONE atomic repository transaction covering job/run state, revision/segments/speakers rows, artifact rows, pointers, `row_version`, and the event; gate tests cover all-runs and fail-closed claim cases per §3.7; the private insertion primitives are tested only within 04's own commands, never opened or committed independently. |
| 05 transcript-repositories | `task/sqlite-05-transcript-repositories` | #21 | `storage/repository_transcripts.py` — the LATER domain behavior that is not required for 04's commands to be complete and testable: speaker rename/merge semantics; dictionary scope repositories; the three-state `stale_revision` / `expected_current_revision` precondition verdict functions; richer/standalone revision construction used by task 10's integration; reuse/extension of 04's private primitives | does NOT own `commit_edit_revision`, `select_revision`, or `finalize_success` as COMMANDS (those entry points and their transactions belong to 04); explicitly does NOT open a transaction or commit; does NOT own the minimal insertion primitives (those are 04's, because 04's own commands require them) | 04 — 05 consumes 04's private primitive interface (`_insert_revision_row`, `_insert_segment_rows`, `_insert_speaker_rows`); 04 does not consume 05 (and 02 for record declarations) | 10 | Tests prove row construction, precondition verdicts, rename/merge semantics and dictionary scope repositories as non-committing domain behavior callable only inside 04's transaction; no test may open or commit a transaction through these helpers. |
| 06 legacy-scanner | `task/sqlite-06-legacy-scanner` | #22 | `storage/legacy_scan.py` — read-only traversal of `jobs.json` plus per-job directories including unindexed jobs; conflict classification; the normalized scan/report model that the importer consumes | non-destructive: no app-state writes, no deletion, no migration; report-only | 02 | 07 | Tests prove read-only traversal (including unindexed jobs), conflict classification and the normalized report model; no write, deletion or migration occurs. |
| 07 importer | `task/sqlite-07-importer` | #23 | `storage/legacy_import.py` — idempotent import from 06's scan; `provenance='legacy_import'` run rows; dry-run/report mode; resume/repeat behavior; validation reporting | does NOT own exports, export rendering, export preparation or export repair (§14 row "07 — exports" is superseded; exports belong to task 10); also excluded: worker adapter, `finalize_success`, repository commands | 06 (and 02, 04 for records) | 12 | Tests prove idempotent import, dry-run/report mode, resume/repeat behavior and validation reporting against 06's scan model. |
| 08 app-storage-seam | `task/sqlite-08-app-storage-seam` | #24 | `storage/adapter.py` — the transitional legacy-compatibility seam letting existing app paths read/write through the declarative storage interface while legacy files remain authoritative; caller-precondition enforcement at the seam | does not rewire routes (that is 09); does not activate SQLite as the system of record | 02, 04 | 09 | Tests prove the seam preserves split plaintext/timed authorities and no-clobber publication, and enforces caller preconditions at the seam. |
| 09 job-integration | `task/sqlite-09-job-integration` | #25 | job audio/pipeline integration (app pipeline calls `finalize_success` through 04); the OS PROCESS LIFECYCLE ADAPTER: worker spawn, PID recording, reap → wait → probe, `kill(pid,0)`/process-table probe implementation, plus the tests that assert real OS process behavior | recovery POLICY (task 11 owns it and consumes 09's probe interface; 09 does not implement policy); the DB gate (04 owns it and calls an injected probe) | 04, 08 | 10, 11 | Tests assert real OS process behavior for spawn/PID/reap/probe; they are the only tests that may claim OS process-lifecycle validation. |
| 10 transcript-integration | `task/sqlite-10-transcript-integration` | #26 | route/API adaptation for `select_revision` and historical revision selection; `ExportService.render` (revision → PreparedArtifacts); `prepare_exports` (write-free); `repair_exports` (drives exactly ONE `Repository.attach_artifacts` in 04); MCP/API parity validation including text-only vs timed behavior (§10.1) | export rendering/preparation/repair are assigned HERE, individually, and only here; owns no transaction of its own (`repair_exports` drives 04's single commit) | 05, 09 | 12 | Tests prove selection routes, write-free `prepare_exports`, `repair_exports` driving exactly one `attach_artifacts`, and §10.1 parity (text-only vs timed). |
| 11 queue-recovery | `task/sqlite-11-queue-recovery` | #27 | durable queue and transitions (§9); startup recovery; interrupted-run closure; `cleanup_blocked` handling; the one-process guard; recovery-policy tests | does not implement OS probing — consumes 09's probe interface | 04, 09 | 12 | Recovery-policy tests run against 09's probe interface. With Q11 unresolved, recovery leaves `worker_stopped_at_us` NULL and the run stays blocked — that is the correct safe state, not a defect. |
| 12 cutover-operations | `task/sqlite-12-cutover-operations` | #28 | backup/restore; integrity/FK checks; report-only reconciliation; retention EXECUTION (Q9); lock/read-only/full-disk drills; rollback runbook; dry-run then operator-approved cutover on synthetic data | — | 02–11 | — | Cutover is gated on Q1, Q6, Q7, Q9 and explicit operator approval; drills and the rollback runbook are acceptance artifacts. |

## Transaction-spanning command ownership

Exactly one owner per command:

| Command | Owner | Note |
|---|---|---|
| finalize_success | 04 | one atomic TX: job/run state, revision+segments+speakers, artifacts, pointers, version, event |
| create_run | 04 | DB gate, NOT may_still_write(:job) |
| claim_worker | 04 | DB gate, GLOBAL §3.7 form |
| authorize_deletion | 04 | DB gate, NOT may_still_write(:job) |
| mark_worker_stopped | 04 | records liveness proof only |
| commit_edit_revision | 04 | TX + pointer + row_version + event; rows inserted by 04's private in-transaction primitives; 05 owns the precondition verdict functions |
| select_revision | 04 | TX + pointer + row_version + event |
| attach_artifacts | 04 | one TX, generation=max+1, state='published' |
| resolve_artifact | 04 | read path per §5.5 |
| recover_startup — recovery closure (the `close_interrupted_run` helper; NOT a declared method) | 04 | one `BEGIN IMMEDIATE` per open run, appends `run_recovered` (`contracts.md` line 995; §9.3 line 1226); task 11 decides *when* |
| mark_worker_stopped — §9.5 clearing via the declared `confirmation=` parameter (the name `record_operator_confirmation` is NOT a declared method) | 04 | one `BEGIN IMMEDIATE` writing the `operator_confirmation` row and setting `worker_stopped_at_us` + `confirmed_by`/`confirmed_at_us` (`contracts.md` line 985); who may assert it is Q11; task 11 decides *when* |

Nine declared commands (eight transactional commands plus the §5.5 read path
`resolve_artifact`), plus two transaction paths that ride on
declared interfaces rather than new ones (recovery closure inside the declared
`JobService.recover_startup()` command, and §9.5 clearing through the declared
`confirmation=` parameter of `mark_worker_stopped`), one owner each. They are
listed explicitly because an earlier draft carried only nine commands and left
those two transactions ownerless: task 11 decides policy and *when* to call
them, task 04 commits them.

### Interface status of recovery and clearing

- `close_interrupted_run` is NOT a declared method. It is an internal helper
  inside the declared public command `JobService.recover_startup()`
  (`contracts.md` line 995). The transaction behavior is fixed by §9.3
  (line 1226): recovery writes exactly one transaction per run and appends
  `run_recovered` — one `BEGIN IMMEDIATE` per open run inside the command's
  loop, never a nested or independent transaction. No new signature is added;
  the observable interface is unchanged: `recover_startup() -> RecoveryReport`.
- `record_operator_confirmation` is NOT a declared method and NOT a new public
  interface. The §9.5 clearing path is the already-declared confirmation: the
  `confirmation: OperatorConfirmation | None` parameter of
  `Repository.mark_worker_stopped` (`contracts.md` line 985). The
  `confirmation=` path writes the `operator_confirmation` row and sets that
  run's `worker_stopped_at_us` + `confirmed_by`/`confirmed_at_us` in one
  `BEGIN IMMEDIATE`. Who may assert it is OPEN DECISION Q11.
- Task 11 decides WHEN both are called; task 04 commits them. No
  ownership-only framing may hide that these are one declared command and one
  declared parameter. Neither may ever be described as a new method.

Non-committing helpers never open a transaction and never commit: 04's private
in-transaction insertion primitives (`_insert_revision_row`,
`_insert_segment_rows`, `_insert_speaker_rows`) and 05's non-committing row
builders; 03 `ArtifactService.prepare` and orphan reporting; 09 process
adapter; 10 `render` and `prepare_exports` (write-free). This follows
`contracts.md` §5.2 (lines 800–802): "Two layers, one owner per layer.
`ArtifactService.prepare` (task 04) does all file work and **commits nothing**;
`Repository` (task 02) does the only commit. Nested or independent commits are
prohibited." (Task numbers in that quotation are §14's pre-reconciliation
numbering; in canonical numbering the prepare layer is 03 and the sole committing
repository layer is 04.)

## Delivery dependency between tasks 04 and 05

Task 04 owns the single atomic transaction over job/run state,
revision/segments/speakers rows, artifact rows, pointers, `row_version` and the
event (`contracts.md` §3.5; the SQL is not restated here). Task 04 also owns
the minimal insertion primitives its own complete atomic commands require, as
PRIVATE in-transaction helpers in `storage/repository.py`
(`_insert_revision_row`, `_insert_segment_rows`, `_insert_speaker_rows`). They
take already-validated drafts, execute INSERTs inside the caller's BEGIN
IMMEDIATE, never open or commit a transaction, and are not public commands.
They are required by `finalize_success` (§3.5) and `commit_edit_revision`
(§3.4a, child revision + segment/speaker rows).

Task 05 owns the LATER domain behavior that is not required for 04's commands
to be complete and testable: speaker rename/merge semantics, dictionary scope
repositories, the caller-facing three-state `stale_revision` /
`expected_current_revision` verdict FUNCTIONS (pure, non-writing, returning
`UNSET` / explicit `None` / id verdicts), richer/standalone revision construction
used by task 10's integration, and reuse/extension of 04's primitives.

The precondition split is what keeps this edge one-way and each task independently
acceptable: task 04 ENFORCES an injected expectation inside its own
`BEGIN IMMEDIATE` (rejecting a stale update with `Conflict{code:'stale_revision',
current}`), so `commit_edit_revision` is atomic and testable with a supplied
expectation; task 05 OWNS the verdict functions and the three-state contract a
caller uses to compute that expectation before opening the transaction. 04 takes
the expectation as an argument and never imports 05.

The previous wording of this section — task 04 obtaining revision/segment/
speaker rows "by calling task 05's non-committing builders/inserters" while
task 05 depends on task 04 — described a DELIVERY CYCLE: 04 could not be
accepted before 05, and 05 could not be accepted before 04. That wording is
withdrawn. The edge is 04 → 05 (05 depends on 04): 05 consumes 04's primitive
interface; 04 does not consume 05. The graph is acyclic and each task is
independently acceptable in dependency order.

The historical transcript exclusion on task 04 is narrowed to transcript domain
logic only: 04 must not implement transcript construction POLICY — which rows a
revision/merge/rename should produce, edit-precondition semantics, or speaker
merge/rename semantics. It does own the mechanical insertion primitives that
write already-validated drafts inside its own BEGIN IMMEDIATE. Where
`contracts.md`
§3.5 names tasks under §14's old numbering, this matrix's assignment (04 owns
the transaction and the insertion primitives; 05 owns the later domain behavior)
governs ownership.

## Process lifecycle ownership

- Task 09 owns spawn, PID recording, reap, probe and the OS-level tests that
  assert real process behavior.
- Task 11 owns recovery policy and consumes 09's probe interface; it does not
  implement OS probing.
- Task 04 owns the database gate that calls an injected probe interface.
- Database/repository tests may use a fake probe and MUST NOT claim to validate
  OS process lifecycle. Only task 09's tests may make that claim.

## Dependency graph

```
02 -> 03, 06, 08
03 -> 04        (04 also depends on 02)
04 -> 05, 08
06 -> 07        (07 also needs 02, 04)
04, 08 -> 09
05, 09 -> 10
04, 09 -> 11
02..11 -> 12
```

Acyclicity check — walking every edge (dependency → dependent): 02→03, 02→06,
02→04, 02→08, 03→04, 04→05, 04→08, 04→07, 06→07, 04→09, 08→09, 05→10, 09→10,
04→11, 09→11, and every task 02..11 → 12. The ordering 02, 03, 06, 04, 05, 08,
07, 09, 10, 11, 12 places every edge forward (each dependency appears before its
dependent in that ordering), so no edge can close a cycle. The graph is acyclic.
Task 12 is terminal and lists no `Blocks:` successors; its inbound edges are
recorded once, in its own `Depends on:` line, not repeated in every brief.

Prerequisite edges recorded explicitly: the only 04/05 edge is 04 → 05. Task 05
reuses task 04's private in-transaction primitives `_insert_revision_row`,
`_insert_segment_rows` and `_insert_speaker_rows` (they never open or commit a
transaction, and 04 consumes nothing from 05). The earlier draft wording, in
which 04 called 05's builders/inserters while 05 depended on 04, described a
delivery cycle and is withdrawn; with that reverse edge removed, the ordering
proof above is unchanged and remains valid.

## Preserved boundaries

These boundaries must survive verbatim elsewhere and are never re-stated or
re-derived in a brief:

- The §3.7 "may still write" predicate and the §9.4 global claim gate: briefs
  and the matrix must REFERENCE these sections. Never reproduce a competing
  formula, never simplify to `current_run_id` or latest-run, never drop the
  open-run or non-queued terms. The canonical form lives only in
  `contracts.md` §3.7 (lines 484–549). The open-run and non-queued terms of the
  claim gate must never be simplified or re-derived in a brief.
- Split plaintext/timed authorities: preserved; no claim of segment-level
  correspondence between edited plaintext and preserved timings.
- No-clobber publication: staging → O_EXCL → fsync → no-clobber move.
- Report-only orphans: leftovers are reported and reconciled, never deleted.
- No deletion authority derived from supersession (Q9): promotion authorizes
  nothing.
- Caller preconditions: every command's preconditions are stated by its caller.
- Every brief must keep an explicit "Open decisions affecting this task" line
  naming the real gates: Q1, Q2 (policy change only), Q3/Q4, Q5, Q6, Q7, Q9
  retention, Q10, Q11.

## Open decisions and their gates

| Decision | What it blocks |
|---|---|
| Q1 — conflicting legacy TXT/JSON/SRT authority | Policy for setting a current revision on conflicting imports; blocks 12 (cutover). The importer preserves and reports all until decided. |
| Q2 — text-only vs structured editor after cutover | Blocks only the §10.1 policy change, not the migration. Any change to that policy is blocked on this decision and must be announced. |
| Q3/Q4 — max audio size / retention period; deployment storage roots | Affects staging, artifact limits, job-event retention, and root mapping in deployment. |
| Q5 — queued-job restart policy | Until decided, running jobs become `interrupted`, queued work is reported, and §9.2 enqueue failure leaves a durable reportable job. |
| Q6 — same-name upload and index/per-job conflict resolution | Blocks 12 (cutover); no heuristic may silently merge records. |
| Q7 — no tested backup/restore procedure | Blocks cutover until a consistent DB + media/export snapshot and restore are validated. |
| Q9 — retention policy for superseded artifact generations | Blocks retention execution (canonical task 12; §15's "task 11" is §14's old numbering) and any UI that offers "delete old exports". Until decided, §5.4 retains them and promotion authorizes nothing. |
| Q10 — recording-deletion UI surface | §4.4 defines the protocol; exposure is undecided. |
| Q11 — who may clear `cleanup_blocked` when liveness cannot be proven | Gates task 11's recovery path and §9.5's clearing path. With Q11 unresolved, recovery leaves `worker_stopped_at_us` NULL and the run stays blocked — the correct safe state, not a defect. |

## Evidence categories

The 23 tests in `tests/test_sqlite_contracts.py` and
`tests/test_sqlite_record_declarations.py` characterize current routes and
fixtures and materialize the record declarations. They do NOT validate this
matrix, the dependency graph, or any task brief. Manual document checks
(grep/read) are a separate evidence category from executable tests: they can
confirm citations, line numbers and declared names, but passing tests cannot
prove ownership allocations, dependency edges, or brief correctness. Evidence
claims about this document must name which category they belong to. No tests
were rerun for this revision.

## Synchronization

Two ordered, separate steps — no blanket rebase advice:

1. Land this reviewed documentation proposal on `feature/sqlite` first.
2. Only after it lands and is reviewed, separately authorize
   history-preserving task-branch updates based on the resulting integration
   head (rebase/merge is a LATER, separately approved action).

No branch update is performed in this proposal.

## Superseded numbering

Historical note: the task briefs on the branches were written from `c082af7`,
before the contract rewrite. Their original numbering matches §14's table and is
preserved in git history; those briefs are marked superseded by this matrix
rather than rewritten, so the historical record and the canonical numbering stay
distinguishable.
