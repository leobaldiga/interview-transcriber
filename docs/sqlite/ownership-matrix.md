# SQLite ownership / dependency / acceptance matrix

Status: **revision 6 — documentation proposal, not approved; no implementation
authorization.** This file is the single current ownership, dependency and
acceptance matrix for tasks 02–12 of the SQLite migration.

Original behavioral baseline: `feature/sqlite` @
`ef1fb741eb924626a531cf860c9470836b6577ed` (PR #17 merged). Behavior authority
remains `docs/sqlite/contracts.md` and `docs/sqlite/records.md` as merged at that
commit. Revisions 3 and 4 reallocated ownership and delivery boundaries. Revisions
5 and 6 are documentation corrections only — evidence and presentation of the
dependency graph, prerequisite prose, completeness wording, and seam/declaration
status — and make no further ownership allocation changes. Across revisions 3–6,
this document changes no signatures, record shapes, schema semantics, error codes,
predicates, column sets, or product policy. Revision 5 changed no dependency edge,
only how the edges are counted and stated.

## 1. Precedence of ownership authorities

1. **This file is the only current ownership authority.** Where any other current
   document labels a task as owner, that label is either already canonical or is
   superseded by this file.
2. `contracts.md` and `records.md` merged text is authority for **behavior**:
   interfaces, predicates, error codes, column sets, ordering rules, and policy.
3. Explicitly historical tables and quotations — `contracts.md` §14, the §9.4
   entry-point table's `(§14 "NN")` suffixes, `records.md` §7's historical table,
   and the `tasks/01-contracts.md` "Downstream" list — are **review history, not
   current assignments**. Their §14 numbers are not task identities.
4. Task briefs under `docs/sqlite/tasks/` state scope and acceptance for one task
   each and must agree with this file; where a brief and this file disagree about
   *ownership*, this file wins and the brief is defective.

Current interface and procedure sections of `contracts.md` carry **canonical**
owner labels — for example the §6 class comments and the §9.4 entry-point table.
Historical numbering appears in the explicitly historical tables listed in (3), and
also in explicitly marked historical *prose* passages elsewhere — for example the
"Downstream status" paragraph in `contracts.md` §15, which says in the text itself
that its numbering is §14's pre-reconciliation numbering. Every such passage
labels itself as historical in its own words or by an adjacent marker; no passage
carries both a canonical and a historical label without stating which it is.

## 2. Numbering collision and the scope changes it forces

The §14 table publishes row numbers that do not match the branch/PR numbering that
is authoritative for task identity: §14 says `03 — importer` and `07 — exports`,
while the real branches make task 03 artifact storage, task 07 the importer, and
exports part of task 10.

Three scope changes follow, stated openly rather than hidden as renumbering:

- **Split (§14 02 → 02 + 04).** §14 row 02 bundled foundation, typed records,
  every repository command and the gates. Canonical **02 is foundation and shared
  declarations only**; **04 is repository behavior and every committing command**.
- **Splits (§14 05 → 09 + 11; §14 06 → 05 + 10).** Runtime worker adapter and
  pipeline orchestration to 09; durable queue, recovery policy and recovery
  drills to 11; backup/restore, lock/read-only/full-disk drills and cutover
  operations to 12. Transcript revision construction to 05; route/API/MCP
  integration and exports to 10.
- **Relabels (§14 03 → 07; §14 04 → 03; §14 07 → 10).** Importer, media/files and
  exports respectively.

Two further scope changes are made **in this revision**, and are called out
because they are not pure renumbering:

- **Shared declarations move from 04 to 02** (§4). Revision 2 gave
  `storage/records.py` to 04 while 04 depended on 03, and 03 returns
  `PreparedArtifact` — a 03 → 04 → 03 delivery cycle. Declarations now ship in 02,
  and **04 no longer depends on 03**.
- **Dictionary persistence moves from 05 to 04** (§6.2). Revision 2 gave dictionary
  scope repositories to 05 while forbidding 05 from opening or committing a
  transaction, which left no deliverable write path. The committing commands are
  now 04's; 05 keeps the §11 precedence and content policy; `CatalogService`
  orchestration stays with 08.

## 3. §14 rows and where their work actually lives (history)

| §14 row | §14 label | Canonical owner | Relation |
|---|---|---|---|
| 02 | schema/repository | 02 db-foundation + 04 job-repositories | split |
| 03 | importer | 07 importer | relabel |
| 04 | media roots/files | 03 artifact-storage | relabel |
| 05 | jobs/queue | 09 job-integration + 11 queue-recovery | split |
| 06 | transcript revisions | 05 transcript-repositories + 10 transcript-integration | split |
| 07 | exports | 10 transcript-integration | relabel |
| 08 | groups/dictionaries | group/dictionary **transactions** → 04; `CatalogService` orchestration → 08; dictionary precedence policy → 05 | split |
| 09 | browser/API parity | 10 transcript-integration | carried within 10 |
| 10 | MCP parity | 10 transcript-integration | carried within 10 |
| 11 | operations | 12 cutover-operations | consolidated |
| 12 | validation/cutover | 12 cutover-operations | consolidated |

## 4. Shared declarations, errors, and the cycle they close

**Task 02 owns the dependency-free declaration layer**, in addition to database
foundation:

- `storage/records.py` — the dataclasses, enums and type aliases declared in
  `records.md` §1–§6: `Page`, `Cursor`, `UnsetType`/`UNSET`, `VersionPrecondition`,
  `RevisionPrecondition`, `JobDraft`, `RunDraft`, `EditRevision`,
  `SelectRevision`, `ArtifactAttachment`, `PreparedArtifact`, `WorkerProbe`,
  `WorkerClaim`, `RecoveryReport`, `OperatorConfirmation`, `DictionaryScope`,
  `DictionaryEntryDraft`, the legacy record types of `records.md` §5, and the
  remaining declared records. Declarations are data types only: no query, no
  connection, no transaction, no file I/O.
- `storage/errors.py` — the **single domain-error hierarchy** declared in
  `records.md` §6: `DomainError`, `ValidationError`, `NotFound`, `Conflict`,
  `StorageError`, `StorageUnavailable`, and the declared error-code constants.

**One defining location per class.** Every declared record and exception class is
defined exactly once, in the modules above. No second definition may exist with a
different identity; a module that needs a class imports it. Task 02's earlier
"database-level error taxonomy ONLY (unavailable, locked, read-only, corrupt,
unsupported-schema)" scope is **withdrawn as an ownership label**: those are
`StorageError`/`StorageUnavailable` **codes** of the one hierarchy, not a second
hierarchy. `storage/errors.py` holds one module-level definition set;
`storage/database.py` raises instances of those classes and defines no competing
classes.

**How appendix materialization relates to implemented modules.** `records.md`'s
python blocks are the normative *declaration* text, not the implementation. Task
02's `storage/records.py` and `storage/errors.py` must materialize those blocks with
the declared constructors, field names, field order, defaults, `Optional`/`| None`
optionality, `frozen`/`slots` characteristics where declared, and error codes.
Where a declaration carries an annotation the appendix expresses in prose — for
example `RevisionPrecondition`'s three-state meaning — the annotation is preserved
as a type alias or docstring, not invented as a runtime class. The appendix's
declaration format is unchanged by this revision.

**Consequence for the graph.** 03 returns `PreparedArtifact` and 04 consumes it;
both now import the type from 02. **The 03 → 04 edge is removed** and the
03 → 04 → 03 cycle cannot exist. 06 needs `records.md` §5's scan/report records and
also imports them from 02; 06 is therefore added to the canonical import mapping in
`records.md` §7.

Materializing declarations does **not** make 02 a repository task. 02 owns no
entity or business mutation command (§6, §7).

## 5. Task allocation

| Task | Branch | PR | Owns | Explicitly does not own | Depends on | Blocks | Acceptance evidence |
|---|---|---|---|---|---|---|---|
| 02 db-foundation | `task/sqlite-02-db-foundation` | #18 | `storage/database.py` (connection management, thread/async-safe connection ownership, `BEGIN IMMEDIATE` unit-of-work primitive, bounded busy handling, journal/WAL policy); `storage/schema.py` (versioned creation and migrations, agreed indexes and constraints, `foreign_keys` ON); `storage/records.py` and `storage/errors.py` **declarations** (§4); deterministic `initialize()`; constraint, migration and declaration-materialization tests | every entity/business mutation command; entity repositories; application endpoints; artifact files; process handling; importer | task 01 (merged) | 03, 04, 05, 06, 07, 08 | Versioned migrations and upgrades tested for rollback and repeat invocation; unsupported versions fail without destructive change; FK enforcement per connection; transaction-primitive rollback and bounded busy handling under lock contention; `initialize()` deterministic with import side-effect free; every record/exception declared in `records.md` §1–§6 materializes importable with unchanged shapes. Tests may claim schema, constraint, migration, transaction-primitive and declaration behavior only |
| 03 artifact-storage | `task/sqlite-03-artifact-storage` | #19 | `storage/paths.py`, `storage/files.py`; `ArtifactService.prepare` (filesystem only, commits nothing); staging → `O_EXCL` → `fsync` → no-clobber publication; hashing; report-only orphan inventory; physical file cleanup of already-committed deletions (§4.2 ordering) | any database write or pointer; deletion authority; `attach_artifacts` | 02 | 06, 08, 09, 10 | Path allocation, no-clobber behaviour, staging/fsync durability, hashing, report-only orphan inventory and cleanup-after-commit ordering; uses `PreparedArtifact` imported from 02. No claim of repository-command behaviour |
| 04 job-repositories | `task/sqlite-04-job-repositories` | #20 | `storage/repository.py` and **every committing command** with its complete transactional validation (§6, §7); database-level gates `create_run`/`claim_worker`/`authorize_deletion`; group and dictionary committing paths; recovery's per-run transaction helper (§8); private in-transaction insertion primitives | shared declarations (02); artifact bytes and publication (03); transcript content policy and speaker rename/merge semantics (05); route/API/MCP integration (10); process adapter (09); recovery *timing* policy (11); importer (07) | 02 | 05, 07, 08, 09, 11 | Every committing command declared in §6.2 atomic — decisions A, B and C (§6.6, §8) may add or re-surface a committing surface and are not claimed here; gates evaluate §3.7 / §9.4 by reference; all §3.4 preconditions and conflicts enforced in-transaction; rollback, retry and conflict cases tested against synthetic temporary databases |
| 05 transcript-repositories | `task/sqlite-05-transcript-repositories` | #21 | transcript **content and policy**: which rows a revision/merge/rename produces; text and edit draft preparation from caller input; speaker rename/merge semantics; dictionary **precedence** resolution per §11; richer/standalone revision construction for 10; non-committing row builders | any committing command; every transaction; §3.4 precondition and conflict validation (04's); dictionary persistence (04's); shared declarations (02) | 02, 04 | 10 | Row construction, rename/merge semantics and dictionary precedence proven through 04's declared commands; no test opens or commits a transaction through a 05 helper |
| 06 legacy-scanner | `task/sqlite-06-legacy-scanner` | #22 | read-only legacy reader/normalization/report module; `inspect_legacy` dry-run scan (read-only); `LegacyJobRecord`/`LegacyRunRecord`/`LegacyTranscriptCandidate`/`LegacyDictionaryRecord`/`LegacyArtifactRecord`/`LegacyIssue` **used only, imported from 02**; synthetic fixtures | any write; any checkpoint; import application | 02, 03 | 07 | Scan and report output over synthetic legacy trees; read-only proven; malformed and conflicting inputs reported, never merged |
| 07 importer | `task/sqlite-07-importer` | #23 | `storage/legacy_import.py`; normalized records and import report; `import_legacy` apply orchestration with per-record checkpoints and `provenance='legacy_import'` run rows, written through 04's commands | exports, rendering, preparation or repair (10); any direct transaction; any schema change; worker adapter | 02, 04, 06 | — (12 is terminal) | Idempotence on `(root_id, source_path, source_sha256)`; checkpoint resumability; apply writes only through 04's committing commands; conflicts reported not merged. **Not an exports task.** |
| 08 app-storage-seam | `task/sqlite-08-app-storage-seam` | #24 | legacy-side adapter seam; `CatalogService` presentation/orchestration surface (`create_group`, `delete_group`, `upsert_dictionary`, `resolve_dictionary`) calling 04's committing commands; no direct SQL | group/dictionary transaction implementation (04); dictionary precedence policy (05); route/API/MCP integration (10) | 02, 03, 04 | 09 | Seam calls only declared service/repository surfaces; one unit-of-work call per user action; no nested commit |
| 09 job-integration | `task/sqlite-09-job-integration` | #25 | `JobService` job/run orchestration (`accept_job`, `request_cancel`, `retry_job`, `delete_job`, `run_cleanup`); runtime worker adapter: spawn, PID recording, `waitpid` reap, `kill(pid,0)`/process-table probe; pipeline staging and artifact hand-off through 03 → 04 | committing transactions (04); recovery timing policy (11); export rendering, preparation or repair (10) | 03, 04, 08 | 10, 11 | Atomic acceptance of job and initial run as one unit-of-work — a target, currently blocked on §6.6 open decision A and therefore not a satisfied requirement; spawn/reap/probe order asserted; adapter tests may exercise real OS processes and may claim OS process-lifecycle validation. Orchestration tests may use supplied prepared artifacts; they do **not** establish completed end-to-end export behaviour |
| 10 transcript-integration | `task/sqlite-10-transcript-integration` | #26 | routes and API adaptation to the repository/service commands; historical revision selection; MCP/API parity including text-only vs timed behaviour (§10.1); `ExportService.render`, `prepare_exports` (write-free) and `repair_exports`, with exactly one `attach_artifacts` call per action | committing transactions (04); transcript row policy (05); physical file publication (03) | 03, 05, 09 | — (12 is terminal) | Route/API behaviour preserved against characterization fixtures; exactly one commit per user action; export preparation writes bytes and no rows or pointers, asserted separately from 04's commit |
| 11 queue-recovery | `task/sqlite-11-queue-recovery` | #27 | durable queue; startup recovery **policy** — which runs to close, when, and with what outcome; one-process guard policy; recovery drills (startup-recovery rehearsals over synthetic runs — backup/restore and lock/read-only/full-disk drills are 12's) | the per-run recovery transaction (04's internal helper, §8); OS probing (09); committing any transaction | 04, 09 | — (12 is terminal) | Policy branches tested against controllable fakes for probe and time; asserts the decision, and that the database write is delegated to 04's internal per-run operation (§8; the callable boundary is an open design decision). No OS-lifecycle claim and no direct commit |
| 12 cutover-operations | `task/sqlite-12-cutover-operations` | #28 | backup/restore; integrity/FK checks; report-only reconciliation; retention **execution** of an approved Q9 policy; lock/read-only/full-disk drills; rollback runbook; dry-run then operator-approved cutover | creating deletion authority from supersession; deciding Q1/Q6/Q7/Q9/Q11; autonomous cutover | 02–11 | — (terminal) | Drills, restore validation, integrity reports, rollback runbook, operator-approved cutover record |

Task 12 is terminal: it has no successors and lists no `Blocks:` successors, and
its ten inbound edges (02…11→12) are recorded once — in its own `Depends on:` line
and in the §11 range expression — never repeated in another task's `Blocks:` cell.

> **Amendment (approved 2026-12-22, task 04).** With decisions A, B and C
> resolved (§6.6, §8), the affected cells above read as follows: task 04's
> evidence cell now includes the three new committing commands; task 09's
> "currently blocked on §6.6 open decision A" qualification is lifted —
> atomic acceptance is satisfiable by delegating to `Repository.accept_job`;
> task 07's per-record checkpoints are satisfiable through
> `Repository.import_legacy_record`; task 11's boundary is the public
> `Repository.close_interrupted_run`. The task rows themselves are unchanged;
> this note governs.

## 6. Write-path inventory (complete only up to §6.6's and §8's open gaps)

Every write path a **declared** command can express is listed. "Declared" cites
`contracts.md` §6 by class and method; `records.md` §7 carries the canonical import
mapping. A path is never assumed to be a public method merely because the behavior
exists.

This inventory does **not** claim completeness over all intended behavior. Two
required writes — atomic job-plus-initial-run acceptance (`contracts.md` §9.2) and
atomic imported-record-plus-checkpoint (§12) — have no owning declared command, and
recovery's per-run closure has no settled callable boundary between 11 and 04.
They are recorded as open decisions A and B in §6.6 and C in §8, not omitted here.
"Every write path is listed" therefore holds only for behavior the current
declarations can express.

### 6.1 Foundation writes (owner 02)

| Write path | Declared interface | Owner | Transaction | Module |
|---|---|---|---|---|
| create schema at a version; apply ordered migrations; set `PRAGMA`/journal policy | internal path; no public command declared — the entry point is deterministic `initialize()` | 02 | 02's unit-of-work primitive; **may span multiple tables** | `storage/schema.py`, `storage/database.py` |

Schema and migration transactions are 02's, including multi-table ones. The
one-transaction-owner rule below concerns **entity and business mutation
commands**, not migrations.

### 6.2 Committing commands (transaction implementation owner 04)

Rows below are declared on `Repository` or `CatalogService` in `contracts.md` §6.
Each is exactly one `BEGIN IMMEDIATE`, never nested, never independently committed.

| Write path | Content/policy owner | Orchestration owner | Acceptance evidence |
|---|---|---|---|
| `create_job` | 04 | 09 (`accept_job`, with `create_run`) | row and `row_version` initialised; FK to `recordings` respected |
| `transition_job` | 04 | 09 | status, event and `row_version` in one transaction; illegal transition rejected |
| `create_run` | 04 (gate) | 09 (`accept_job`, `retry_job`) | §3.7 point 1 predicate by reference; `worker_unconfirmed` conflict; new run row only |
| `finish_run` | 04 | 09 | non-success terminal writes in one transaction; the success path is forbidden here (§3.5) |
| `finalize_success` | 04 | 09 | one atomic transaction over job/run state, revision/segments/speakers, artifacts, pointers, `row_version`, event |
| `commit_edit_revision` | 04 validates; 05 prepares the draft | 10 | in-transaction precondition enforcement; single commit |
| `select_revision` | 04 validates; 05 prepares the draft | 10 | pointer move, `row_version`, event; one commit |
| `attach_artifacts` | 04 | 10 | generation `max+1`, `state='published'`, one commit |
| `claim_worker` | 04 (gate) | 09 | global §9.4 form by reference; fails closed |
| `authorize_deletion` | 04 (gate) | 09 (`delete_job`) | §3.7 per-job predicate false before the tombstone |
| `mark_worker_stopped` | 04 | 09 (cancel path), 11 (recovery) | per-run `worker_stopped_at_us`; never bulk-set |
| `mark_worker_stopped(..., confirmation=)` | 04 | 11 | audit row and the run's proof in one transaction; gated by Q11 |
| `set_group` | 04 | 08 (`CatalogService`) | `group_id` set or cleared; never relocates artifacts |
| `accept_job` (decision A(i), approved 2026-12-22) | 04 | 09 (`JobService.accept_job` delegates) | job row + run row + `accepted` event + `current_run_id` in one transaction (§9.2) |
| `import_legacy_record` (decision B(i), approved 2026-12-22) | 04 | 07 (per record, with mapping policy) | one normalized record + `import_checkpoints` row in one transaction; idempotent replay on a done checkpoint |
| `close_interrupted_run` (decision C(i) option (a), approved 2026-12-22) | 04 | 11 (`recover_startup` decides which runs) | one transaction per open run, appends `run_recovered`; no file or process work |
| `register_storage_root` (added with task 04, flagged for review in PR #20) | 04 | 03 (before any artifact insert) | idempotent `storage_roots` upsert so artifact FKs have targets |
| `create_group` (via `CatalogService.create_group`) | 04 | 08 | group row; unique name constraint |
| `delete_group` (via `CatalogService.delete_group`) | 04 | 08 | refused while referenced (`ON DELETE RESTRICT`, `records.md` §1) |
| `upsert_dictionary` (via `CatalogService.upsert_dictionary`) | 04 persistence; 05 precedence policy | 08 | §11 partial unique indexes enforced; one commit |
| recovery closure, inside declared `JobService.recover_startup()` | 11 decides; 04 writes | 11 | one transaction per open run, appends `run_recovered` (§8) |
| `delete_job` cleanup completion and final metadata removal | 04 | 09 (`delete_job`, `run_cleanup`) | tombstone, then committed removal metadata; files cleaned after the commit, never before (§4.2) |

`rename_speaker` and `merge_speakers` are transcript-service actions whose row
policy is 05's; they write through exactly one of 04's §3.4a committing commands
and open no transaction of their own.

### 6.3 Read paths (not writes; listed to prevent misclassification)

`get_job`, `list_jobs`, `get_transcript`, `list_segments`, `resolve_artifact`
(§5.5 total order), `resolve_dictionary`, `inspect_legacy` dry-run, and the 06 scan
report. These commit nothing and are not transaction entry points.
`resolve_artifact` is a query despite living on `Repository`.

### 6.4 Internal helpers and the one internal transaction operation (never public commands)

**Non-committing insertion helpers.** These execute inside the caller's
`BEGIN IMMEDIATE`, never open or commit, take already-validated input, and are
**not stable cross-task interfaces**: 04's `_insert_revision_row`,
`_insert_segment_rows`, `_insert_speaker_rows`, `_insert_group_row`,
`_insert_dictionary_rows`. 05's row builders are likewise non-committing and
reachable only through 04's commands.

**The one internal operation that owns a transaction.** `_close_interrupted_run`
(§8) is *not* in the list above and is *not* non-committing: it is 04's internal
operation that opens and commits its **own** `BEGIN IMMEDIATE` for exactly one
open run, appending `run_recovered`. It is still not a public command and not a
stable cross-task interface, and it is invoked once per run, never nested inside
another transaction. Revision 2 listed it among the never-committing helpers;
that was wrong and is corrected here.

### 6.5 Transaction-ownership summary

Every committing command in §6.2 has exactly one transaction implementation
owner, 04, except the foundation migration writes in §6.1, which are 02's. No
command has committing implementations in two different tasks, and no task other
than 02 and 04 opens a transaction. 03, 05, 06, 07, 08, 09, 10 and 11 orchestrate,
prepare, or decide; they do not commit.

### 6.6 Composition gaps: operations the declared commands cannot express

Two inventory entries are **not** settled by any declared command. They are
recorded here as open design decisions rather than as owned write paths, because
closing them would require an interface or composition choice that is not mine to
make. Revision 3's review record claimed the inventory was complete; that claim
was too strong and is withdrawn. A third composition question — recovery's
orchestration-to-repository callable boundary — is of the same kind and is decision
C in §8; it concerns the internal operation already recorded in §6.4 rather than a
missing inventory row.

**Open decision A — atomic job acceptance (§9.2).** *Resolved 2026-12-22:
option (i) approved.* `Repository.accept_job(draft, run)` is the single
committing command; 09's `JobService.accept_job` delegates to it, so §9.2's
one-transaction acceptance holds without nesting. The original decision text
is retained below for history.

`contracts.md` §9.2 requires
acceptance of a job **and** its initial run as one atomic unit (job row, run row,
event, `current_run_id` pointer). But `accept_job` is declared on `JobService`
(09/11's class) while `create_job` and `create_run` are separate `Repository`
commands, each **its own** `BEGIN IMMEDIATE` (§6.2). Calling both from
`accept_job` therefore yields two transactions, which contradicts §9.2; nesting
them is prohibited (§5.2). Bounded options, for approval: **(i)** 04 exposes one
committing `accept_job`-shaped command that performs the whole acceptance in a
single transaction, with 09's `JobService` delegating to it — recommended, because
it satisfies §9.2 without nesting; **(ii)** §9.2 is relaxed to accept
job-then-run as two committed steps with a documented crash window — a behavioral
change requiring explicit approval, which this proposal does not make.

**Open decision B — import checkpoint atomicity (§12 / `import_checkpoints`).**
*Resolved 2026-12-22: option (i) approved.* `Repository.import_legacy_record`
writes one normalized record plus its checkpoint in a single transaction; task
07 calls it per record and owns mapping policy. Task 07's atomic-checkpoint
assertion is therefore satisfiable as written. The original decision text is
retained below for history.

`contracts.md` §12 and `records.md` require the importer to "checkpoint after each
record" with the checkpoint committing atomically with the corresponding imported
data, and the `import_checkpoints` table is declared. No declared `Repository`
command writes a checkpoint, and §6.2 has no import row, so the checkpoint write
has **no owning transaction** in the current inventory. Bounded options, for
approval: **(i)** 04 adds one narrow committing command that writes one imported
record plus its checkpoint in a single transaction, which 07 calls per record —
recommended; **(ii)** checkpoints are declared non-atomic bookkeeping written
after each record's commit, with the durability caveat documented — a behavioral
weakening that needs approval.

## 7. Task 04 validation boundary

Task 04 implements **all validation its commands require to be complete and
independently testable**. `records.md` already declares the inputs it validates
against; no new type, callback, or verdict parameter is introduced.

- `row_version` and the three-state pointer precondition, using the declared
  `VersionPrecondition` and `RevisionPrecondition`, distinguishing omitted
  (`UNSET`), explicit `None`, and a revision id. These are **expectations supplied
  by the caller** — `EditRevision` and `SelectRevision` already carry them — not
  verdicts computed before the transaction.
- Conflict behaviour: `Conflict{code:'stale_revision', current}` for a stale
  pointer expectation and `Conflict{code:'stale_job', current}` for a stale
  `row_version`, as declared in `records.md`. (`version_mismatch` appeared in
  revision 3 of this matrix and does not exist in the declarations; corrected.)
- Ownership checks (artifact, row, job and group ownership;
  `artifact_target_mismatch`).
- Terminal-run requirements for success finalization (§3.5).
- Parent ordering and acyclicity, and the timing and segment invariants of
  `records.md`.
- Transactional rechecking against current state inside the same
  `BEGIN IMMEDIATE`, never re-basing a stale expectation on fresher values.

Task 05 does **not** own precondition verdicts, a three-state contract, or any
validation hook. Revision 2's "precondition verdict functions" split is
**withdrawn**: it invented a task-05 surface that `records.md` does not declare,
and it made 04 depend on 05. 05 owns later content construction and
transformation — speaker rename/merge semantics, text and edit draft preparation,
dictionary precedence, richer revision construction — and calls 04's complete
commands.

## 8. Recovery and operator confirmation: interface status and boundary

Neither path is a new public interface. `close_interrupted_run` and
`record_operator_confirmation` are **not declared methods**; grep over
`contracts.md` finds no such declarations. Where revision 2's brief and matrix used
those names, they were misdescriptions and are withdrawn, not added.

> **Amendment (approved 2026-12-22, task 04, decision C(i) option (a)).** The
> first sentence above is superseded for recovery only: `close_interrupted_run`
> **is now a declared public `Repository` command** (contracts.md §6 and §9.3
> amendment). It is exactly the per-run transaction described below — one
> `BEGIN IMMEDIATE` per open run, appending the caller-supplied `run_recovered`
> event, performing no file or process work — now public instead of the internal
> `_close_interrupted_run` helper. Decision C is resolved as option (a); the
> option text is retained below for history.

- **Recovery.** Declared public interface:
  `JobService.recover_startup() -> RecoveryReport` (`contracts.md` §6). Behavior is
  fixed by §9.3: one `BEGIN IMMEDIATE` per open run, appending `run_recovered`.
  - **11** computes the decision — which runs are open, which are closable, the
    terminal outcome, and the moment to act — against 09's probe interface and a
    controllable fake. 11 owns `recover_startup`'s orchestration and its tests, and
    opens no transaction.
  - **04** implements the per-run transaction-writing portion as the **internal
    helper `_close_interrupted_run`** in `storage/repository.py`. It is a
    design-time *internal implementation choice*, proposed here, and **not** a
    declared interface. It takes the run id, the decided outcome and the
    `run_recovered` event draft; it opens its own `BEGIN IMMEDIATE` for that single
    run and performs no file or process work.
  - **04 remains independently acceptable before 11 exists** because the helper is
    exercised directly in 04's tests against synthetic open-run rows, asserting one
    commit per run and the appended `run_recovered` event. 11's later tests assert
    the decision that selects which runs to pass in.
  - External process actions (terminate, `waitpid`, probe) happen **outside** the
    database transaction, before it: 09 performs them, 11 sequences them.
    **All three §9.3 outcomes reach the committing operation** — a never-launched
    run, a proven-stopped run, and an unresolved-liveness run that is closed as
    `interrupted` with `worker_stopped_at_us` left NULL. Revision 3 said only a
    proven-dead result reached it; that contradicted §9.3/§9.5 and is corrected.
  - **Open design decision C — the callable boundary between 11 and 04.**
    *Resolved 2026-12-22: option (a) approved — see the amendment above;
    `close_interrupted_run` is the declared public boundary.* The original
    option text is retained below for history.
    `recover_startup()` is declared on `JobService`, whose note in `contracts.md`
    §6 assigns it to 09's adapter plus 11's recovery policy; it is **not** a
    `Repository` command and **not** 04's declared command. 04 supplies the per-run
    transaction. The merged contracts do **not** specify the callable surface
    between 11's orchestration and 04's per-run transaction, and this proposal does
    not invent one: declaring a new `Repository` command would be a public-interface
    change, and having 11 call a private helper would make that helper a stable
    cross-task interface, which §6.4 forbids. Bounded options, for approval:
    **(a)** 04 declares one narrow public `Repository` command for per-run
    interruption closure — an interface addition, not a behavior change;
    **(b)** 11's `JobService.recover_startup()` calls 04's internal operation
    directly, accepting a deliberate, documented intra-application dependency on a
    non-public name. Option (a) is recommended because it keeps the boundary
    checkable. Neither is approved here, which is why revision 3's flat claim
    "11 does not call it directly" is withdrawn: no settled answer exists to state.
- **Operator confirmation.** The §9.5 clearing path is the **already-declared
  keyword parameter** `confirmation: OperatorConfirmation | None = None` on
  `Repository.mark_worker_stopped` (`contracts.md` §6). 11 decides *when* to call
  it, 04 commits it, and **Q11** decides *who may assert it*.
- **Field mapping.** No schema field is added. The declared `OperatorConfirmation`
  record carries `confirmed_by` and `confirmed_at_us`; it is written to the
  `operator_confirmation` audit table as that table's declared columns `actor` and
  `asserted_at_us`, alongside `run_id`, `kind='worker_stopped'` and the optional
  `note`. The **only** `runs`-column updates are the run's `worker_stopped_at_us`,
  its `ended_at_us` and its terminal `status`. `runs` has no `confirmed_by` or
  `confirmed_at_us` column, and none is added. §13 records the baseline wording
  that made this ambiguous.

## 9. Process lifecycle ownership

- **09** owns spawn, PID recording, `waitpid`/reap and probe
  (`kill(pid,0)`/process-table) behaviour, and the adapter tests that exercise real
  OS processes. Those tests may claim OS process-lifecycle validation.
- **Later integration tests may also exercise real processes.** No rule reserves
  that claim to 09 alone. The rule is only that a test must not be presented as OS
  evidence when it used a fake probe.
- **11** owns recovery policy and consumes 09's probe interface; it implements no
  OS probing and makes no OS claim for its policy tests.
- **04** owns the database gate, which calls an **injected** probe interface. Gate
  tests use a fake probe and **must not be described as OS process-lifecycle
  evidence**.
- 02's schema tests assert no OS behaviour at all.

## 10. Delivery dependency: 04 before 05

Task 04 owns the single atomic transaction and every committing command (§6.2).
Task 05 owns later content and policy (§5). The edge is **04 → 05** and only that
way: 05 imports 04's declared commands; 04 imports nothing from 05 and takes
expectations, drafts and content as arguments or already-validated inputs.

04 is acceptable first because its commands are complete with 02's declarations
alone: it validates expectations itself (§7) and writes already-validated drafts
through its own private primitives (§6.4). 05 is acceptable second because its
policy is observable through 04's declared commands.

The earlier 03 → 04 edge is removed by §4, and revision 1's 05 → 04 edge stays
withdrawn, so neither task waits on a dependent.

## 11. Dependency graph

```
02 -> 03, 04, 05, 06, 07, 08
03 -> 06, 08, 09, 10
04 -> 05, 07, 08, 09, 11
05 -> 10
06 -> 07
08 -> 09
09 -> 10, 11
02..11 -> 12
```

Every edge, dependency → dependent: 02→03, 02→04, 02→05, 02→06, 02→07, 02→08,
03→06, 03→08, 03→09, 03→10, 04→05, 04→07, 04→08, 04→09, 04→11, 05→10, 06→07,
08→09, 09→10, 09→11 — 20 individual non-terminal edges — plus the ten edges that
the range expression 02…11→12 stands for: **30 expanded edges** in total. Valid
ordering: **02, 03, 04, 05, 06, 08, 07, 09, 10, 11, 12** — every edge points
forward, so the graph is acyclic.

Convention, stated once: an edge **X → Y** means Y's *acceptance tests cannot
pass* without X's delivered artifacts. It is a real deliverable prerequisite, not
a number ordering. Revision 3's diagram omitted 03→07 (which no brief supported)
while its prose asserted it, and both omitted 05→10 and 08→09, which the briefs
declare. The set above is the single agreed set: the diagram, this paragraph, §5's
`Depends on` cells, §12 and every brief's `Depends on:` header expand to it once
the normalization below is applied.

Terminal convention, applied before any comparison: a range expression (`02…11→12`,
`02–11`) is expanded into its individual edges, so the ten edges into 12 count as
ten, not one. Task 12 is terminal — it has no successors — and its ten inbound
edges are recorded once, in 12's `Depends on:` line, in the diagram's
`02..11 -> 12` line and here; they are never repeated in another task's `Blocks:`
cell. `Blocks:` cells therefore list non-terminal successors only, and a `Blocks:`
cell naming 12 is a defect, not an extra edge. A `Blocks:`-derived set and a
`Depends on`-derived set are comparable only after those ten terminal edges are
dropped from the latter; reporting the two as equal without that normalization
would be wrong.

Corrections in this revision: 03→07 removed; 03→06, 03→08, 02→05 and 02→07 added
(each brief already *uses* task 02's declarations or task 03's path/publication
primitives); 05→10 and 08→09 added to the prose and diagram; 12 removed from the
`Blocks` cells of §5 rows 07, 10 and 11 and of brief headers 02, 04, 07, 10 and
11, where the terminal task had been listed inconsistently.

Acyclicity is necessary but not sufficient. The real prerequisite check — "what
types, modules, helpers and behaviour must already exist for this task's
acceptance tests to pass?" — is in §12.

## 12. Real delivery prerequisites per task

| Task | Must already exist for its acceptance tests to pass |
|---|---|
| 02 | merged contracts; `records.md` declaration text. Nothing else. |
| 03 | 02's schema and the `PreparedArtifact` declaration, imported. |
| 04 | 02's schema plus every record and exception it returns or raises, imported. Nothing from 03 or 05. |
| 05 | 04's declared committing commands and 02's declarations. |
| 06 | 02's legacy record declarations, and 03's path/root utilities (its scan resolves roots through task 03). |
| 07 | 04's committing commands, 06's scan output, 02's declarations; an atomic checkpoint path is blocked on §6.6 open decision B. |
| 08 | 04's group and dictionary committing commands, 02's declarations, and 03's publication/file primitives (its no-clobber acceptance test uses them). |
| 09 | 04's job/run commands, 03's `prepare`, 08's seam. |
| 10 | 04's commands, 05's policy, 09's routes and pipeline, 03's publication. |
| 11 | 04's declared committing commands, 09's probe interface, and 04's per-run recovery operation behind the callable boundary recorded as open in §8 (this is not a declared interface and 11's orchestration surface is `JobService.recover_startup()`). |
| 12 | 02–11 complete. |

No task's acceptance requires a deliverable owned by a task it does not depend on.
In particular 04 requires nothing from 03, 05 or 09; 05 requires nothing from 06,
07, 08, 09 or 10; and 11 requires nothing from 05, 06, 07, 08, 10 or 12.

This table, the §5 `Depends on`/`Blocks` cells, the diagram and edge list in §11,
and every brief header are the same edge set; a disagreement in any one of them is
a defect in that document, not a second convention. The set is verified by the
mechanical check recorded in `docs/sqlite/reviews/ownership-reconciliation.md`.

## 13. Preserved boundaries

These survive unchanged and are referenced, never re-derived, in any brief:

- The §3.7 "may still write" predicate and the §9.4 global claim gate: **by
  section only**. No competing formula, no simplification to `current_run_id` or
  latest-run, and the open-run and non-queued/terminal-unconfirmed terms are never
  dropped.
- Split plaintext and timed authorities (`jobs.current_revision_id` vs
  `jobs.timed_revision_id`); no claim of segment-level correspondence.
- Caller-captured preconditions: every command's expectations come from the read
  that motivated the action and are never re-based.
- Atomic success finalization (§3.5).
- No-clobber publication: staging → `O_EXCL` → `fsync` → no-clobber move.
- Report-only orphans: leftovers are reported and reconciled, never deleted.
- No deletion authority derived from supersession (Q9): promotion authorizes
  nothing.
- Filesystem writes and database writes are distinct: export preparation may
  produce bytes while writing no rows or pointers; only 04 commits.
- Two layers, one owner per layer (§5.2): `prepare` commits nothing; `Repository`
  is the only commit; nested or independent commits are prohibited.
- No record shape, signature, error code, column set, schema semantic or policy is
  altered by this revision to make ownership fit.

**Decision D — baseline operator-confirmation wording; clarification subject to approval, not decided here.**
`contracts.md` §9.4 (the Writes cell of the operator-confirmation row) and §3.4's
`mark_worker_stopped` prose both say the confirmation sets `confirmed_by` /
`confirmed_at_us` **on the run**. `records.md` declares those fields on
`OperatorConfirmation` and gives `runs` no such columns. §8 above states the mapping
the declarations actually support. Rewording those two baseline sentences would be
a **behavioral clarification, not a renumbering**, and is left for explicit
approval.

## 14. Open decisions and their gates

Every decision in `contracts.md` §15 is retained with its actual gate.

| Decision | What it blocks | What it does not block |
|---|---|---|
| Q1 — conflicting legacy TXT/JSON/SRT authority | policy for setting a current revision on conflicting imports; cutover (12) | an import that preserves and reports all candidates |
| Q2 — text-only vs structured editor after cutover | only the §10.1 **policy change** | the migration |
| Q3/Q4 — max audio size / retention period; deployment storage roots | staging limits, artifact limits, job-event retention, root mapping | task 02 acceptance |
| Q5 — queued-job restart policy | how queued work is resumed | recovery reporting an interrupted run |
| Q6 — same-name upload and index/per-job conflict resolution; import conflict policy | cutover (12); no heuristic may silently merge records | scan and report |
| Q7 — no tested production backup/restore procedure | cutover (12) until 12 validates a consistent database plus media/export snapshot and restore | 11's recovery policy and its recovery drills. Backup/restore validation and the backup/restore drills themselves are 12's own acceptance work (`task/sqlite-12-cutover-operations`), not a prerequisite another task waits on |
| Q8 — WAL validation on the real local filesystem; NFS/SMB database placement unsupported; Windows-safe publication and locking | deployment validation and cutover on a real filesystem; CI/operator validation of locking and publication | development and test work on a local temporary filesystem |
| Q9 — retention policy for superseded artifact generations | retention **execution** (12) and any UI offering "delete old exports" | cutover work unrelated to retention, and every task's acceptance. It is **not** a cutover gate |
| Q10 — recording-deletion UI surface | the UI surface only (§4.4 fixes the protocol) | the deletion protocol and its gates |
| Q11 — who may clear `cleanup_blocked` when liveness cannot be proven | 11's §9.5 clearing path | recovery reaching the safe blocked state: with Q11 unresolved `worker_stopped_at_us` stays NULL and the run stays blocked, which is correct |

Revision 2 wrongly made Q9 a task-12 cutover gate (it is a retention-execution
gate) and omitted Q8. Both are corrected here. **Explicit operator approval remains
required for cutover, independently of these questions.**

Four open **design** decisions are recorded; none is a product decision.
**A — atomic job acceptance composition** (`accept_job` on `JobService` versus two
single-transaction `Repository` commands, §6.6), **B — import checkpoint atomicity**
(no declared command writes `import_checkpoints`, §6.6), **C — the callable boundary
between 11's recovery orchestration and 04's per-run transaction (§8)** and
**D — the wording of the baseline operator-confirmation sentences** that name run
columns `records.md` does not declare (§13). They gate, respectively, task 09's
atomic-acceptance acceptance claim, task 07's atomic-checkpoint claim, task 11's
recovery-delegation claim (with 09's `recover_startup` composition), and nothing
implemented at all: D is a clarification of baseline text, and the declared field
mapping in §8 stands whether or not it is approved. A, B and C also bear on **task
04's** deliverables: each would require either one additional committing command or
a settled callable surface on the transaction-owning side, so task 04's interface is
not fully design-settled while they are open — although the commands it already
declares, and their atomicity requirements, are unchanged. All four are stated as
targets or pending clarifications, not as satisfied requirements, until one bounded
option is approved.

> **Amendment (approved 2026-12-22, task 04).** Decisions A, B and C are now
> resolved — A and B as option (i), C as option (a) — and implemented by
> `Repository.accept_job`, `Repository.import_legacy_record` and
> `Repository.close_interrupted_run` (§6.2 rows above). Decision D remains open
> and gates nothing implemented. Task 04's interface is therefore
> design-settled apart from D's wording clarification.

## 15. Evidence categories

- **Executable**: declaration materialization and the existing route/fixture
  characterization tests. These prove the appendix's declarations materialize and
  that current routes behave as captured. They do **not** validate this matrix, the
  dependency graph, any task brief, or any ownership allocation. Both suites are
  **local** runs over synthetic fixtures: the route tests characterize the **legacy**
  filesystem/`jobs.json` routes, not any SQLite-backed route, and no
  SQLite-integrated route or behavior test exists yet. No GitHub CI or check-run
  result for this branch counts as evidence here, and a supervisor's own re-run is
  self-review, distinct from the external review posted on the pull request. None of
  this is proof of SQLite implementation, ownership completeness, dependency
  completeness, crash safety or deployment readiness.
- **Manual document checks** (`grep`, `read`, `git diff --check`): can confirm
  citations, section references, declared names, label consistency and table shape.
  They cannot prove that a design is correct.
- **Not evidence at all**: an acyclic graph, a passing declaration test, or a clean
  diff.

Claims about this document must name which category they belong to. Revision 3's
own evidence is recorded in `docs/sqlite/reviews/ownership-reconciliation.md`.

## 16. Synchronization

Two ordered, separate steps — no blanket rebase advice:

1. **Land this documentation proposal first**, reviewed, on `feature/sqlite`.
2. **Then separately authorize** history-preserving task-branch updates based on
   the resulting integration head. Rebase or merge of the task branches is a later,
   separately approved action.

No branch update is performed by this proposal, and no task PR is modified.

## 17. Superseded numbering

The task briefs on the branches were written from `c082af7`, before the contract
rewrite, and their numbering follows §14 — including §14's `03 — importer` and
`07 — exports` rows, which do **not** match branch/PR identity (task 03 is artifact
storage, task 07 is the importer, exports belong to task 10). That mismatch is the
collision described in §2. Those briefs are preserved in git history and marked
superseded rather than silently rewritten, so the historical record stays
distinguishable from the canonical allocation in this file.
