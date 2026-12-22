# SQLite persistence contracts

Status: **revised after the third contract review; proposed for
implementation.** This is the task-01 design authority for downstream work.
Nothing in this document is implemented: no repository, no schema, no migration,
no rewritten route exists at this head. Where a rule below would change
user-visible product policy, it is marked **OPEN DECISION** instead of being
silently chosen.

> **Ownership labels in this document are mix-sourced; read this note once.**
> Most task-number references in this file — prose, the §14 plan itself, and the
> historical Downstream list — use the pre-reconciliation §14 numbering retained
> so the merged review record stays intact. Two places were **already reconciled to
> canonical task identities and are not §14 labels**: the `# owner NN` /
> `# was §14 "NN"` comments on the `class` blocks in §6, and the Owner cells of the
> §9.4 entry-point table. In both, the canonical task number is primary and any
> `(§14 "NN")` suffix is a preserved historical quote. Everywhere else, a bare
> `task NN` means §14 row NN.
>
> Canonical owner and dependency assignments — including the corrected task 02
> declaration scope, task 04's own private insertion primitives, the task 04 →
> task 05 edge, and the allocation of dictionary persistence to task 04 — live in
> `docs/sqlite/ownership-matrix.md`, which is the current ownership authority, and
> its §3 is the only §14→canonical translation. Do not re-apply §14 numbers to
> canonical task identities: they share digits but denote different work — §14
> `03` is the importer while canonical task 03 is artifact storage. Where a
> canonical owner is needed in a current instruction, cite the matrix rather than
> a §14 label. Behavior, record shapes, signatures, schema semantics, error codes,
> predicates and product policy in this file are unaffected and remain
> authoritative.

First review (findings 1–5) delivered durable deletion tombstones, immutable
artifact destinations, composite ownership constraints, typed records, and route
characterization. The second review found five *internal inconsistencies* between
those pieces, all fixed in this revision:

- **2R1 — success-finalization circularity.** "Selecting a revision needs a
  terminal run" + "completing a run needs a promoted revision" + "completing the
  job needs a selected revision" left a first successful run with no legal path.
  Resolved by one atomic `finalize_success` operation (§3.5) whose prerequisites
  are validated against its own final state, not against an intermediate one.
- **2R2 — manual-edit compatibility.** §10 previously implied a plaintext save
  turns a timed job into a text-only job (and therefore removed words/SRT). Actual
  behavior keeps both. Resolved with a separate `jobs.timed_revision_id`
  (§3.6, §10.1) that keeps the structured revision resolvable; the changed behavior
  is no longer represented as approved.
- **2R3 — cancellation crash recovery.** `cancel_requested` had no recovery path
  and no relationship to "safe to clean up". Resolved with durable worker
  confirmation (`runs.worker_stopped_at_us`) and §9.3–§9.5.
- **2R4 — filesystem preparation vs DB commit.** `ArtifactService.publish` and
  `Repository.add_transcript_revision` each looked transaction-owning. Split into
  `prepare` (no DB) + one unit-of-work commit (§5.2, §6).
- **2R5 — supersession vs deletion authorization.** Promotion used to mark
  superseded artifacts `delete_pending`, which silently authorized destroying
  retained history while Q9 was undecided. Promotion now authorizes nothing;
  cleanup needs an explicit policy (§5.4).

Third review (findings 1–4) found remaining contradictions in three places — the
worker-safety gate, the edit/selection/repair command surface, and the typed
handoff. Fixed in this revision, without new layers:

- **3R1 — retry could bypass an unresolved-worker block.** Worker confirmation was
  checked on the latest run only, so a crash-recovered Run 1 (`ended_at_us` set,
  `worker_stopped_at_us` NULL) could be hidden behind a clean Run 2 — the
  one-open-run index does not help, because Run 1 has already ended. Resolved by
  one predicate over **all** runs of a job, `may_still_write` (§3.7), enforced
  inside the retry, worker-claim and deletion transactions, plus typed run
  provenance so imported/never-launched runs are classified without making legacy
  jobs undeletable (§3.7, §9.3, §12).
- **3R2 — edit creation, selection and repair were one command.** `commit_revision`
  both inserted a new `RevisionDraft` and was described as selecting or repairing
  existing revisions, and repair was gated on `current_revision_id`, which is not
  the authority for SRT/JSON after a plaintext save. Resolved by three commands
  with separate input records and role-scoped preconditions (§3.4a–c, §5.5, §6).
- **3R3 — the typed handoff did not carry the required identifiers.** Split
  pointers were not visible on the returned records, artifact target ownership was
  implicit, revision ids had no allocation point, `Unset` was `object()`, and
  `expected_version` defaulted. Resolved in `records.md` (§2b, `PreparedArtifact`,
  `RevisionPrecondition`, `expected_version`).
- **3R4 — smaller contradictions.** `row_version` double-accounting, a status
  transition that relabelled a failed attempt `complete`, task-ownership drift
  (03/04/05/07), and a claimed `revision_id` field absent from the words fixture
  (§3.1, §3.4d, §9.1, §6/§14, §10.1).

§17 walks ten scenarios end-to-end against this text.

## 1. Authority and compatibility decisions

- SQLite is the sole durable authority after the explicit operator-controlled
  cutover. Before cutover, the JSON implementation remains authoritative. Never
  dual-write JSON and SQLite indefinitely.
- Public job IDs remain unchanged. Internal group, recording, run, revision,
  speaker, and artifact IDs use UUIDs. A recording may be referenced by several
  jobs/runs; do not deduplicate or delete it automatically.
- Jobs retain one assigned group and one recording. A job may have multiple
  attempts/runs. The latest accepted run is not automatically successful; the
  job's `current_run_id`, `current_revision_id` (plaintext authority) and
  `timed_revision_id` (structured authority) are explicit, independent pointers
  (§3.3, §3.6).
- Machine transcript revisions are immutable. Structured editor changes make
  child revisions. Text-only edits remain text-only and unaligned; they are not
  merged with word JSON by guesswork, but a plaintext edit on a previously timed
  job does **not** remove access to that job's timed data (§10.1). Generated
  TXT/SRT are artifacts of an explicitly selected revision.
- MCP remains a thin API client; it must not read the DB or files directly.
  Existing routes and MCP result fields/status mapping remain compatible unless
  a separately reviewed API change is approved.
- Timestamps are UTC ISO-8601 with microseconds at public and import boundaries;
  store an integer UTC epoch in microseconds internally. Preserve original
  strings and precision in import provenance. Do not round word boundaries.
- Text uses UTF-8/SQLite TEXT; preserve Unicode, Thai combining marks, exact
  legacy speaker labels, JSON unknown fields, ordering and float timing values.
- Deletion is a durable state machine over retained rows, never a bare SQL
  `ON DELETE CASCADE` (§4). Export publication writes to unique immutable paths
  and promotes atomically after the bytes are durable (§5). Both are proposals,
  not current behavior.

## 2. Schema and relationships

`schema_migrations(version INTEGER PRIMARY KEY, applied_at_us INTEGER NOT NULL,
checksum TEXT NOT NULL)` tracks ordered, immutable migrations.

Notation: `FK` = foreign key; `DEF` = `DEFERRABLE INITIALLY DEFERRED`;
`CHK` = `CHECK`; `UQ` = unique. All `_us` columns are integer UTC microseconds.

### 2.1 Tables

| Table | Definition and constraints |
|---|---|
| `groups` | `id TEXT PRIMARY KEY`, `name TEXT NOT NULL UNIQUE`, `created_at_us`, `updated_at_us`. Names are presentation values, never path components. Preserve the default display name `Ungrouped`. |
| `storage_roots` | `id TEXT PK`, `kind TEXT NOT NULL CHK(kind IN ('media','artifact','work','legacy'))`, `label TEXT NOT NULL`, `enabled INTEGER NOT NULL DEFAULT 1`. Absolute machine paths are configuration, not persisted references. |
| `recordings` | `id TEXT PK`, `original_filename TEXT NOT NULL`, `root_id TEXT NOT NULL FK storage_roots(id) ON DELETE RESTRICT`, `relative_path TEXT NOT NULL`, `media_type`, `size_bytes`, `sha256`, `created_at_us`, `state TEXT NOT NULL DEFAULT 'active' CHK(state IN ('active','delete_pending'))`, `UQ(root_id,relative_path)`. POSIX relative paths only; no traversal. |
| `jobs` | `public_id TEXT PK`, `recording_id TEXT NULL FK recordings(id) ON DELETE RESTRICT`, `group_id TEXT NULL FK groups(id) ON DELETE RESTRICT`, `status TEXT NOT NULL CHK(status IN ('queued','transcribing','diarizing','merging','building_outputs','complete','failed','interrupted','canceled','cancel_requested'))`, `filename`, `language_code`, `language_probability`, `num_speakers`, `created_at_us NOT NULL`, `completed_at_us`, `error_code`, `error_summary`, `settings_json TEXT NOT NULL`, `settings_schema_version INTEGER NOT NULL`, `row_version INTEGER NOT NULL DEFAULT 0`, `deletion_state TEXT NULL CHK(deletion_state IS NULL OR deletion_state='cleanup_pending')`, `current_run_id TEXT NULL`, `current_revision_id TEXT NULL`, `timed_revision_id TEXT NULL`. `FK (current_run_id, public_id) -> runs(id, job_id) DEF`; `FK (current_revision_id, public_id) -> transcript_revisions(id, job_id) DEF`; `FK (timed_revision_id, public_id) -> transcript_revisions(id, job_id) DEF`. No SQL constraint ties `timed_revision_id` to `current_revision_id`: when the current revision is text-only they legitimately differ (§3.6). Indexes `(created_at_us,public_id)` and `(group_id,created_at_us,public_id)`. |
| `runs` | `id TEXT PK`, `job_id TEXT NOT NULL FK jobs(public_id) ON DELETE RESTRICT`, `attempt INTEGER NOT NULL CHK(attempt>0)`, `status TEXT NOT NULL CHK(status IN ('queued','transcribing','diarizing','merging','building_outputs','complete','failed','interrupted','canceled','cancel_requested'))`, `stage TEXT`, `worker_pid INTEGER NULL`, `worker_stopped_at_us INTEGER NULL`, `cancel_requested_at_us INTEGER NULL`, `provenance TEXT NOT NULL DEFAULT 'runtime' CHK(provenance IN ('runtime','legacy_import'))`, `requested_settings_json`, `settings_schema_version`, `model_snapshot_json`, `model_source`, `model_revision`, `requested_compute_json`, `observed_compute_json`, `started_at_us`, `ended_at_us`, `error_code`, `error_summary`. `UQ(job_id,attempt)`, `UQ(id,job_id)`. A failed run is retained. Partial unique index `ux_runs_one_open ON runs(job_id) WHERE ended_at_us IS NULL` — at most one open attempt per job. `worker_stopped_at_us` is the durable *no process can still write* confirmation (§9.4); `ended_at_us` is the durable *attempt finished* mark. They are deliberately different facts and neither implies the other. Index `(job_id,started_at_us)`. |
| `transcript_revisions` | `id TEXT PK`, `job_id TEXT NOT NULL FK jobs(public_id) ON DELETE RESTRICT`, `run_id TEXT NOT NULL`, `parent_revision_id TEXT NULL`, `origin TEXT NOT NULL CHK(origin IN ('machine','structured_edit','text_only_manual','text_only_import','legacy_unknown'))`, `created_at_us NOT NULL`, `language_code`, `duration_s`, `has_timing INTEGER NOT NULL CHK(has_timing IN (0,1))`, `text_body TEXT NULL`, `source_provenance_json`, `unknown_fields_json`, `num_speakers`. `UQ(id,job_id)`, `UQ(id,run_id)`, `FK (run_id,job_id) -> runs(id,job_id) DEF`, `FK (parent_revision_id,job_id) -> transcript_revisions(id,job_id) DEF`, `CHK(has_timing=1 OR text_body IS NOT NULL)` (text-only carries exact text), `CHK(has_timing=0 OR text_body IS NULL)` (timed revisions derive text from segments). |
| `segments` | `revision_id TEXT NOT NULL FK transcript_revisions(id) ON DELETE RESTRICT`, `ordinal INTEGER NOT NULL CHK(ordinal>=0)`, `start_s REAL NULL`, `end_s REAL NULL`, `speaker_id TEXT NULL`, `text TEXT NOT NULL`, `word_data_json TEXT NULL`, `PK(revision_id,ordinal)`, `CHK((start_s IS NULL AND end_s IS NULL) OR (start_s IS NOT NULL AND end_s IS NOT NULL AND end_s>=start_s))`, `FK (revision_id,speaker_id) -> speakers(revision_id,id) DEF`. Index `(revision_id,start_s,ordinal)`. Retain legacy word timing/probability in `word_data_json`; no row-per-word unless measured queries justify it. |
| `speakers` | `id TEXT PK`, `revision_id TEXT NOT NULL FK transcript_revisions(id) ON DELETE RESTRICT`, `ordinal INTEGER NOT NULL CHK(ordinal>=0)`, `label TEXT NOT NULL`, `UQ(revision_id,label)`, `UQ(revision_id,ordinal)`, `UQ(revision_id,id)`. Speaker identity is revision-local. |
| `artifacts` | `id TEXT PK`, `job_id TEXT NOT NULL`, `run_id TEXT NOT NULL`, `revision_id TEXT NULL`, `kind TEXT NOT NULL CHK(kind IN ('audio_conversion','transcript_txt','subtitle_srt','transcript_json','other'))`, `root_id TEXT NOT NULL FK storage_roots(id) ON DELETE RESTRICT`, `relative_path TEXT NOT NULL`, `media_type`, `size_bytes`, `sha256`, `generation INTEGER NOT NULL CHK(generation>0)`, `state TEXT NOT NULL CHK(state IN ('staged','published','delete_pending','deleted','missing'))`, `created_at_us NOT NULL`, `published_at_us`, `deleted_at_us`. `UQ(root_id,relative_path)`, `UQ(job_id,revision_id,kind,generation)`, `FK (run_id,job_id) -> runs(id, job_id) DEF`, `FK (revision_id,run_id) -> transcript_revisions(id,run_id) DEF`, `CHK((kind='audio_conversion') = (revision_id IS NULL))`. Indexes `(job_id,kind,generation)`, `(revision_id,kind,generation DESC)` and `(revision_id,kind)`. **`generation` is metadata ordering only and never appears in a path** (§5.1): it is assigned inside the commit transaction, while the path is fixed earlier from the pre-allocated `id`, so no ordering value has to be known before bytes are written. |
| `dictionary_entries` | `id TEXT PK`, `scope_kind TEXT NOT NULL CHK(scope_kind IN ('global','group'))`, `group_id TEXT NULL FK groups(id) ON DELETE RESTRICT`, `source_key TEXT NOT NULL`, `replacement TEXT NOT NULL`, `ordinal INTEGER NOT NULL`, `created_at_us`, `updated_at_us`, `CHK((scope_kind='global')=(group_id IS NULL))`. Uniqueness is defined by two partial indexes (§11) — not by a nullable composite key. |
| `job_events` | `id INTEGER PK AUTOINCREMENT`, `job_id TEXT NOT NULL FK jobs(public_id) ON DELETE CASCADE`, `run_id TEXT NULL`, `at_us`, `kind`, `stage`, `message`, `details_json`. Index `(job_id,at_us,id)`. Persist transitions/errors, not each poll or worker log line. Retention is configurable and bounded. |
| `deletion_log` | `id INTEGER PK AUTOINCREMENT`, `entity_kind TEXT NOT NULL CHK(entity_kind IN ('job','recording','group'))`, `entity_id TEXT NOT NULL`, `request_at_us NOT NULL`, `completed_at_us`, `state TEXT NOT NULL CHK(state IN ('pending','complete','abandoned'))`, `detail_json`. **No foreign key, deliberately**: the log must outlive the row it describes. Audit/completion evidence for §4. |
| `operator_confirmation` | `id INTEGER PK AUTOINCREMENT`, `run_id TEXT NOT NULL FK runs(id) ON DELETE CASCADE`, `kind TEXT NOT NULL CHK(kind IN ('worker_stopped'))`, `actor TEXT NOT NULL`, `asserted_at_us INTEGER NOT NULL`, `note TEXT`. Exists only for the case in §9.5 where liveness cannot be proven: it is the auditable assertion that lets `worker_stopped_at_us` be set by an authorized path. Who may write it is **Q11**. |
| `legacy_imports` | `id TEXT PK`, `source_root_id TEXT NOT NULL FK storage_roots(id) ON DELETE RESTRICT`, `source_path TEXT NOT NULL`, `source_sha256 TEXT NOT NULL`, `source_kind`, `state`, `first_seen_at_us`, `last_seen_at_us`, `entity_refs_json`, `report_json`, `UQ(source_root_id,source_path,source_sha256)`. |
| `import_checkpoints` | `import_id TEXT NOT NULL FK legacy_imports(id) ON DELETE CASCADE`, `cursor TEXT NOT NULL`, `status`, `updated_at_us`, `details_json`, `PK(import_id,cursor)`. Checkpoints are import-scoped with no durable path/state, so cascade is safe. |

### 2.2 Foreign-key deletion rules (actual, not prose)

| Parent row deleted | Children | Rule | Why |
|---|---|---|---|
| `jobs` | `runs` | RESTRICT | Runs hold settings/model provenance and are removed explicitly by §4 step 3. |
| `jobs` | `transcript_revisions` | RESTRICT | Revisions are immutable history; ordering is owned by the deletion state machine. |
| `jobs` | `artifacts` | RESTRICT | Artifact rows carry the paths physical cleanup needs; a cascade would destroy them mid-cleanup. |
| `jobs` | `job_events` | CASCADE | Diagnostic only, no path or state; the job row is hard-deleted last, so this cascade is a no-op in practice. |
| `runs` | `transcript_revisions`, `artifacts` | RESTRICT | Same reasoning; explicit ordered removal. |
| `transcript_revisions` | `segments`, `speakers`, `artifacts` | RESTRICT | Explicit ordered removal, never implicit. |
| `recordings` | `jobs` | RESTRICT | Shared media must not vanish under a job. |
| `groups` | `jobs`, `dictionary_entries` | RESTRICT | Group removal is refused while referenced. |
| `storage_roots` | `recordings`, `artifacts` | RESTRICT | Root removal requires re-homing or deletion first. |
| `legacy_imports` | `import_checkpoints` | CASCADE | Import-scoped bookkeeping. |
| `runs`/`transcript_revisions` (current and timed pointers) | `jobs.current_run_id`, `jobs.current_revision_id`, `jobs.timed_revision_id` | **NO ACTION, DEFERRABLE** | Deliberately *not* `SET NULL`: `SET NULL` on a composite FK would try to null `public_id` too. Pointers are cleared explicitly in the deletion transaction (§4.3), and deferral makes insert ordering legal. |

Consequence, stated plainly: **there is no cascading metadata deletion in the
final design.** Review finding 1 flagged that the previous prose promised one
while also relying on retained artifact paths; the resolution is to drop the
cascade entirely and drive deletion through §4.

## 3. Ownership invariants and optimistic edit concurrency

### 3.1 Invariants and their enforcement mechanism

| Invariant | Enforcement |
|---|---|
| `jobs.current_run_id` is a run of *this* job | SQL: `UQ(id,job_id)` on `runs` + `FK (current_run_id, public_id) -> runs(id, job_id)` DEF |
| `jobs.current_revision_id` is a revision of *this* job | SQL: `UQ(id,job_id)` on `transcript_revisions` + `FK (current_revision_id, public_id) -> transcript_revisions(id, job_id)` DEF |
| A revision's run belongs to the same job | SQL: `FK (run_id, job_id) -> runs(id, job_id)` |
| A revision's parent belongs to the same job | SQL: composite self-FK; parent may belong to a *different run of the same job* (§3.2) |
| `parent_revision_id` is older, acyclic, and immutable | Repository validation inside the write transaction (compare `created_at_us`, walk must terminate; revisions are insert-only) |
| `segments.speaker_id` belongs to the segment's revision | SQL: `UQ(revision_id,id)` on `speakers` + `FK (revision_id, speaker_id) -> speakers(revision_id, id)` DEF |
| `artifacts.revision_id` belongs to `artifacts.run_id` | SQL: `UQ(id,run_id)` on `transcript_revisions` + `FK (revision_id, run_id) -> transcript_revisions(id, run_id)` |
| `artifacts.job_id` equals its run's job | SQL: `FK (run_id, job_id) -> runs(id, job_id)` |
| `jobs.timed_revision_id` is a timed revision of this job, if set | SQL composite FK to `transcript_revisions(id, job_id)` enforces ownership; the `has_timing=1` and "never downgraded to NULL while a timed revision exists" parts are repository rules (§3.6) |
| `jobs.current_revision_id = X` implies `X`'s run is terminal | Repository validation against the transaction's final state (§3.5, §3.4) — intentionally *not* a constraint, because a first success makes the run terminal in the same commit that selects it |
| At most one open attempt per job | SQL: partial unique index `ux_runs_one_open` |
| **No run of a job may still write** while a retry is created or its outputs are cleaned up | Repository rule (§3.7, §4.3, §9.4): `NOT EXISTS (SELECT 1 FROM runs r WHERE r.job_id = :job AND may_still_write(r))`, evaluated **inside** the retry-insert and the deletion transactions. Never narrowed to `current_run_id` or to the latest attempt. |
| A newer attempt cannot clear or hide an older attempt's unresolved worker safety | Falls out of the same per-job `NOT EXISTS`: completing Run 2 leaves Run 1's row untouched, and Run 1 keeps satisfying `may_still_write` until `worker_stopped_at_us` is set |
| The single GPU worker slot is not reused while any run's liveness is unresolved | Repository rule inside the claiming transaction: the §3.7 point 2 claim gate, i.e. `may_still_write` over **all** jobs **plus** every open `status<>'queued'` runtime run, excluding the queued run being claimed (§9.4) |
| Execution outcome and transcript selection are independent facts | `jobs.status` follows the latest attempt's execution state (§9.1); a pointer change never rewrites it. A `failed` latest attempt stays `failed` when an older revision is selected. |
| Segment ordinals are contiguous from 0 in a timed revision | Repository validation (gap check on insert batch) |
| Timed revision ⇒ every segment has `start_s`/`end_s`; text-only ⇒ no segments and `text_body` set | SQL `CHK` on `transcript_revisions` + repository validation on segment batch |
| `jobs.row_version` increases exactly once per successful logical mutation | Repository increments in the commit transaction; idempotent no-op responses return the row unchanged **without** incrementing; preconditions compare |
| A `delete_pending`/`cleanup_pending` row accepts no new children | Repository validation: every insert checks `jobs.deletion_state IS NULL` and `recordings.state='active'` |

Everything about *ownership* is a real constraint, so an out-of-job foreign key is
rejected by SQLite, not by a hopeful assertion. Application code is needed only
where SQLite cannot express the rule against the *final* state of a transaction:
parent ordering/acyclicity, ordinal contiguity, the "selected revision's run is
terminal" check, the `timed_revision_id` consistency rule, and the all-runs
`may_still_write` gate (§3.7). Each of those is checked inside the same
transaction that makes the change, never as a separate read-then-write.

### 3.2 Parent revisions and cross-run history

A parent revision MAY belong to a different run of the same job, and MUST NOT
belong to a different job. Rationale: a user can open an older successful
transcript and edit it while a newer attempt exists; the edit is a legitimate
child of that older revision. Provenance requirements for such a child:
`source_provenance_json` records `parent_revision_id`, `parent_run_id`, and the
`selected_at_us` of the base. Cross-job parents are rejected by the composite
FK, not by convention.

### 3.3 `current_run_id`, `current_revision_id`, `timed_revision_id`

- `current_run_id` = the most recent attempt, successful or not. It may point at
  a failed/interrupted run; that is honest history, not an error state.
- `current_revision_id` = the explicitly selected transcript, and specifically
  the revision whose **plaintext authority** TXT preview/download serve. It must
  belong to some run of the same job, but it does **not** have to belong to
  `current_run_id`. A failed newer attempt therefore never steals the selection:
  the last successful revision from an older run stays current until an operator
  or pipeline promotes something else.
- `timed_revision_id` = the revision whose **structured, timed representation**
  words/JSON/SRT serve (§3.6). It is `NULL` only when the job has never had a
  timed revision. Promoting a text-only revision leaves it untouched.
- `current_revision_id` may be `NULL` (job accepted, nothing transcribed yet).
- **The prerequisite is evaluated against the commit's own final state, not
  before it.** The old wording — "setting `current_revision_id` requires the
  target revision's run to be terminal" — was circular: a run becomes terminal
  only in the very operation that first selects its revision. The rule is now
  stated as an invariant of the resulting row set: *after this transaction
  commits, if `current_revision_id` is non-`NULL`, the run owning that revision
  has `ended_at_us IS NOT NULL` and a terminal status*. The first successful run
  satisfies it inside `finalize_success` (§3.5). A promotion to a revision of an
  already-terminal run satisfies it trivially. A promotion to a revision of an
  open run is rejected — but that case never arises in the success path because
  `finalize_success` closes the run and selects its revision together.
- The pointers change only through `finalize_success` (§3.5), promotion of an
  edit (§3.4), or deletion (§4). There is no "latest wins" default.

### 3.4 Preconditions and stale edits

Every mutating method takes an explicit precondition; there is no implicit
read-modify-write. The revision precondition is three-state, using a module
sentinel so the two cases are distinguishable:

| Caller intent | Value | Behavior on mismatch |
|---|---|---|
| "I do not care what is current" | precondition **omitted** (`UNSET` sentinel) | promotion always proceeds; recorded in `job_event` as `unconditional_promote` |
| "I assert nothing is selected yet" | `expected_current_revision_id=None` | if any revision is current → `Conflict{code:'unexpected_current_revision'}` |
| "I assert revision X is current" | `expected_current_revision_id='X'` | if current is `Y` or `NULL` → `Conflict{code:'stale_revision', current: Y}` |

`None` and "omitted" are different Python values (`UNSET` is the single
`UnsetType` instance, not `object()`), so an editor that believes it starts from
a blank transcript cannot silently overwrite an existing selection.

**Conflict behavior (chosen):** the losing writer's child revision is **not**
retained. Compare-pointer, insert-revision, insert-segments, insert-artifacts
and pointer-update happen in one `BEGIN IMMEDIATE` transaction; on mismatch the
transaction rolls back, so no orphan draft history leaks into the revision list
and the caller retries against the new current. Its already-published export
files are left in place as unreferenced orphans (§5.3) — harmless, reported, and
covered by the same "report first" rule (§4.6). Rejected alternative: retaining
the conflicting child would require a selection UI and would make "current"
ambiguous for downstream exports.

**Three distinct commands.** One `commit_revision` used to both insert a new
draft and, in prose, select or repair an existing revision. Those are three
different operations with three different preconditions, so they are three
methods (`records.md` `EditRevision`, `SelectRevision`, `ArtifactAttachment`,
each returning `RevisionOutcome`). Exactly one of them is called per write;
a route never composes two.

#### 3.4a `commit_edit_revision` — create (and optionally select) a new revision

Owner: **task 06**. Creates a revision. `draft.id` must already be allocated
(`allocate_revision_id()`), because that id is already inside the artifact paths
prepared in §5.2. Filesystem work is finished before the transaction starts.

1. `BEGIN IMMEDIATE`; load `jobs`, require `deletion_state IS NULL`.
   If `row_version != expected_version` → `Conflict{code:'stale_job', current}`.
2. Compare `expected_current_revision_id` against `current_revision_id`
   (the three-state table above) **only when `select=True`**.
3. Validate `draft.id` is unused (`UQ(id,job_id)` would otherwise error) and
   parent ownership/ordering (§3.2). The child reuses its parent's `run_id`, so
   that run must be terminal → else `Conflict{code:'run_open'}`.
4. Insert revision + segments + speakers.
5. Insert artifact rows (`state='published'`) for the prepared generations whose
   `PreparedArtifact.job_id/run_id/revision_id` all equal the rows just written;
   any mismatch → `Conflict{code:'artifact_target_mismatch'}`. No I/O here.
6. If `select=True`: set `current_revision_id = draft.id`; set
   `timed_revision_id = draft.id` iff `draft.has_timing` (§3.6). If
   `select=False`, neither pointer moves and the revision is history only.
7. `row_version = row_version + 1` exactly once, and `num_speakers` refreshed.
   **`jobs.status` is not touched here** — see §3.4d.
8. Append `job_event` (`kind='edit'` or `'edit_unselected'`); commit.

#### 3.4b `select_revision` — select an existing revision

Owner: **task 06**. Creates **no** revision, performs **no** edit, and is the only
place a selection happens. Inputs: `public_id`, `revision_id`,
`expected_current_revision_id`, `expected_version`, `prepared_artifacts` (possibly
empty — see step 4).

Required exports for `role='timed'` are rendered and prepared **before** this call
by `ExportService.prepare_exports`, which writes **nothing** (§5.5). This method
then performs exactly **one** write transaction that inserts any prepared artifact
rows and moves the pointers. It never calls `repair_exports`: that helper ends in
an `attach_artifacts` commit, and a selection after it would be a second
transaction — "select R1" is one atomic repository write, not a repair followed by
a pointer move (§5.5).

The caller's `expected_current_revision_id` and `expected_version` are the values
it captured when it read the job for this user action. Preparation does not refresh
them; if the world moved meanwhile the caller gets `stale_job` / `stale_revision`
and must retry. Neither `select_revision` nor `prepare_exports` re-bases a stale
expectation onto a freshly read value.

1. `BEGIN IMMEDIATE`; load `jobs`; `deletion_state IS NULL`;
   `row_version == expected_version` else `Conflict{code:'stale_job'}`.
2. Compare `expected_current_revision_id` (§3.4 table).
3. Load `revision_id`; require it exists, belongs to this job, and that its
   `run_id`'s run is terminal in the **final** state (§3.3) → else
   `NotFound` / `Conflict{code:'run_open'}`.
4. Insert the prepared (`prepared_artifacts`) artifact rows for *that* revision
   with the same ownership validation as 3.4a step 5. When `prepared_artifacts`
   is empty — nothing was missing — the transaction is a pure pointer move and
   still performs its version check exactly once.
5. Set `current_revision_id = revision_id`. Set `timed_revision_id =
   revision_id` iff that revision `has_timing=1`; selecting a text-only
   revision **leaves `timed_revision_id` untouched** (§3.6).
6. `row_version + 1`; append `job_event(kind='select')`; commit.

Concurrency: two selections based on the same `current_revision_id` cannot both
land — the second conflicts. No partial selection is possible because the pointer
update and the artifact inserts share one transaction.

#### 3.4c `attach_artifacts` — attach regenerated artifacts to an existing revision

Owner: **task 07** drives it via `ExportService.repair_exports` (prepare + exactly
this one commit); the commit itself is `Repository.attach_artifacts`, owned by
**task 04**'s caller on task 02's repository. Creates **no** revision, changes
**no** revision pointer, and never selects — this is the repair path (a
missing/wrong SRT or JSON for a revision that is already the authority).

**Scope:** `role` is `current_text` or `timed` only (§`AttachmentRole`). Run-audio
repair is **explicitly out of scope** for task 01: `audio_conversion` rows have no
revision pointer to validate, so they cannot satisfy step 3. They are attached by
the run-lifecycle write that produces them (`finalize_success` with a
`PreparedArtifact` whose `revision_id` is `None` → SQL `NULL`, §3.5) and are read
through resolution role `run_audio` (§5.5). No optional revision id is added here
to smuggle audio in; if audio repair is later needed it becomes its own
run-targeted command, not a wider `attach_artifacts`.

1. `BEGIN IMMEDIATE`; `jobs` loaded; `deletion_state IS NULL`;
   `row_version == expected_version` else `Conflict{code:'stale_job'}`.
2. Resolve the authority pointer from `role`:
   `role='timed'` → `jobs.timed_revision_id`, `role='current_text'` →
   `jobs.current_revision_id`. There is no third role: `role='run_audio'` is a
   `ValidationError` here, not a silent no-pointer branch.
3. Require that pointer `== expected_revision_id` and `== revision_id`; otherwise
   `Conflict{code:'stale_revision', current: <pointer value>}`. **This is the
   fix for the split-pointer case:** repairing R1's SRT checks
   `timed_revision_id` (R1), not `current_revision_id` (R2), so a plaintext save
   cannot make the repair fail, and the repair cannot silently reselect plaintext.
4. Validate every kind in `prepared_artifacts` serves that role
   (`transcript_json`/`subtitle_srt` ⇒ `timed`; `transcript_txt` ⇒
   `current_text`) → else `ValidationError`. `audio_conversion` is rejected:
   `ArtifactRole` still resolves it for reads, `AttachmentRole` does not attach it.
5. Insert artifact rows at `generation = max(generation)+1` for the first new
   kind, with `PreparedArtifact.{job_id,run_id,revision_id}` matching the target
   revision's rows; mismatch → `Conflict{code:'artifact_target_mismatch'}`.
6. `row_version + 1`; append `job_event(kind='artifact_repair')`; commit.
   Both pointers are unchanged — 3.4c has no pointer mutation at all.

#### 3.4d Status rules shared by all three

- Execution outcome lives on the run (§9.1); `jobs.status` mirrors the latest
  attempt's execution state. `commit_edit_revision`, `select_revision` and
  `attach_artifacts` **never** change `jobs.status`, and never relabel a failed
  latest attempt as `complete`. A job whose latest attempt failed stays `failed`
  while an older revision is selected and served — the two facts are orthogonal.
- `row_version` increments **exactly once** per successful logical mutation. A
  request that changes nothing returns the current row with the same
  `row_version` and writes no `job_event`; it does not increment.
- `completed_at_us` is set by `finalize_success` only (§3.5) and is never cleared
  or reset by an edit, a selection or a repair.

Consequence: two edits based on the same current revision cannot both become
current — the second sees the first's pointer and receives `Conflict`.

### 3.5 Atomic success finalization (the one legal first-completion path)

The three old prerequisites formed a cycle: selecting a revision required its run
to be terminal, terminalizing a run required a promoted revision, and completing
the job required both. **The cycle is removed by validating against the
transaction's final state and performing every step in one commit.**

`Repository.finalize_success` — owner: **task 02** (`Repository`), called by the
runtime worker adapter owned by **task 05**. Task 03's legacy importer does not
call it. Bytes are already durable; this method does no file I/O.

```python
def finalize_success(self, public_id: str, run_id: str,
                     attempt: FinalizeSuccess) -> FinalizeOutcome: ...
```

`FinalizeSuccess` (records.md) carries: `run_id`, the revision draft with
`origin='machine'` and a **pre-allocated `id`**, segments+speakers,
`prepared_artifacts: tuple[PreparedArtifact, ...]` (paths/ids/sizes/sha256
already on disk, each naming its `job_id`/`run_id`/`revision_id`), the observed
compute summary, and an explicit `expected_version` with **no default**. The
draft's `id` is the id used in the artifact paths, so the inserted rows and the
files on disk cannot disagree.

One `BEGIN IMMEDIATE` transaction:

1. **Validate ownership against final state.** Job exists, `deletion_state IS
   NULL` (tombstoned ⇒ `Conflict{code:'job_deleted'}`), job status is
   `building_outputs` (or the `transcribing|diarizing|merging` set when timing
   makes `building_outputs` unnecessary), `row_version` matches, run belongs to
   the job, run is open (`ended_at_us IS NULL`, status in
   `queued|transcribing|diarizing|merging|building_outputs`), and every
   `PreparedArtifact` path is unique and not already claimed by a live artifact
   row. **No step checks "a revision is already selected" as a prerequisite** —
   reselecting is a different operation (§3.4).
2. Insert `transcript_revision` (`origin='machine'`, `has_timing` per the
   machine result), all `segments`, all `speakers` (ordinals contiguous).
3. Insert one `artifacts` row per prepared file: `state='published'`,
   `published_at_us`; `generation` assigned as `MAX(generation)+1` for
   `(job_id,kind)` *inside this transaction* — the path does not contain it
   (§5.1), so no such value had to be known before writing.
4. Mark the run terminal: `status='complete'`, `stage=NULL`, `ended_at_us`,
   observed compute. **This satisfies the §3.3 invariant for step 5 in the same
   commit.**
5. Set `jobs.current_run_id=run_id`, `current_revision_id=revision_id`,
   `timed_revision_id=revision_id` when `has_timing=1` (else leave it, §3.6),
   `status='complete'`, `completed_at_us`, clear `error_code`/`error_summary`,
   `row_version+1`.
6. Append `job_event(kind='run_completed')`; commit.

`FinalizeOutcome` = `{job: Job, run: Run, revision: TranscriptRevision,
artifacts: tuple[Artifact, ...]}`.

Edge behavior, all inside the same transaction:

| Situation | Result |
|---|---|
| stale `row_version` or run already terminal | `Conflict{code:'stale_state'}`; nothing written; caller re-reads and decides |
| job tombstoned (`cleanup_pending`) | `Conflict{code:'job_deleted'}`; no rows, files left for cleanup/report |
| cancellation requested before finalize | run is no longer in an open status ⇒ `Conflict{code:'run_canceled'}`; the revision is **not** created; the cancellation path (§9.4) owns the run |
| cancellation requested *during* finalize | impossible to interleave: one writer, one TX. Whichever commits first wins; the loser retries and observes the terminal state |
| DB commit fails | transaction rolls back: no revision, no segments, no artifact rows, run still open, job still `building_outputs`. Prepared files remain at unique paths as unreferenced orphans (§5.3) — never referenced, reported, not deleted |
| invoked twice for the same run | second call sees `ended_at_us IS NOT NULL` ⇒ `Conflict{code:'stale_state'}`; idempotent *outcome* (no duplicate revision, no duplicate artifacts) |
| job had a previous revision from a failed later attempt | `current_revision_id` moves to this run's revision only because this run is now terminal; a *failed* newer attempt still never moves it |

Relationship to the other two operations, stated to remove overlap:

- `finish_run(run_id, RunResult)` — **non-success terminalization only**
  (`failed|interrupted|canceled`). It cannot create revisions or select
  anything. `RunResult` (records.md) is the non-success type; `FinalizeSuccess`
  is separate on purpose so "complete" is unreachable without a revision.
- `Repository.commit_edit_revision` / `select_revision` / `attach_artifacts`
  (§3.4a–c, §6) — the three non-finalize writes. `commit_edit_revision` and
  `select_revision` are the only paths that change `current_revision_id` after
  a run has completed; `attach_artifacts` changes no pointer at all.
- `finalize_success` is the only way a run reaches `complete`, and it always
  selects the revision it just created.

### 3.6 Timed vs plaintext authority (`timed_revision_id`)

The web app's authority is split in two, and the database records that split
instead of collapsing it:

- **Plaintext authority** — `jobs.current_revision_id`. TXT preview/download
  serve this revision's text: `text_body` when `has_timing=0`, or text rendered
  from segments when `has_timing=1`.
- **Structured/timed authority** — `jobs.timed_revision_id`. Words
  (`/api/words`), JSON, SRT and MCP timestamped retrieval serve this revision.

Rules (repository-enforced inside the write transaction):

1. `timed_revision_id IS NULL` ⇒ the job never had a timed revision ⇒ words/JSON/
   SRT return today's `404`.
2. Promoting a revision with `has_timing=1` sets `timed_revision_id` to it.
3. Promoting a revision with `has_timing=0` (`text_only_manual`,
   `text_only_import`) **leaves `timed_revision_id` unchanged**, so an edited
   plaintext on a previously timed job preserves words/SRT access.
4. `timed_revision_id` is never set to a revision with `has_timing=0`, and never
   nulled while a timed revision of the job still exists. Deletion (§4) nulls it
   only when the revision is actually being removed.
5. The two pointers may therefore differ. That is a **normal, expected** state,
   not a violation, and `finalize_success`, `commit_edit_revision` and
   `select_revision` must all be able to produce it.

Crucially: the preserved timings belong to the **structured source revision**.
They are *not* an alignment of the edited plaintext, and nothing claims
segment-level correspondence between the two. §10 spells out the user-visible
consequences and what remains an open product decision.

### 3.7 The "may still write" predicate (all runs, not the latest run)

A run can be terminal in the database and still have a live writer process: a
crashed supervisor marks Run 1 `interrupted` without proving its worker is gone.
Everything downstream that creates a writer or removes bytes must therefore ask
about **every run of the job**, not `current_run_id` and not the latest attempt.

```sql
-- one definition, used by three enforcement points
may_still_write(job) := EXISTS (
    SELECT 1 FROM runs r
     WHERE r.job_id = :job
       AND r.provenance = 'runtime'               -- imported history owns no process
       AND r.ended_at_us IS NOT NULL              -- terminal row, still safety-relevant
       AND r.worker_stopped_at_us IS NULL         -- liveness never proven
       AND r.status <> 'queued'                   -- never handed to a worker (§9.3 row 1)
)
```

`worker_stopped_at_us` is the single proof field (§4.3/§9.5): non-NULL means
"this run's writer is provably gone", and only the reap→wait→probe sequence or
an audited `operator_confirmation` row may set it. A run with `ended_at_us IS
NULL` (still open) is not covered by this predicate because the one-open-run
index already blocks a second open attempt; open runs are blocked separately by
the claim step below.

**Classification, so legacy jobs stay deletable and unknown workers are never
assumed stopped:**

| Run shape | `may_still_write` | Why |
|---|---|---|
| `provenance='runtime'`, terminal, `worker_stopped_at_us` set | false | liveness proven |
| `provenance='runtime'`, terminal, non-`queued`, `worker_stopped_at_us` NULL (crash recovery, §9.3) | **true** | a worker was claimed for it, exit unproven. This includes the anomalous case of a terminal non-`queued` run with `worker_pid IS NULL` (crashed before the PID was recorded): unprovable means blocked, never "assume gone". |
| `provenance='runtime'`, `ended_at_us IS NULL` | true, via the open-run check | it is the live attempt |
| `provenance='legacy_import'` | false | imported historical row; no process was ever launched by this app, so no liveness question exists. Numeric `worker_pid` in legacy history is not evidence of a live writer. |
| `provenance='runtime'`, terminal, `status='queued'` (never launched) | false | excluded by `status <> 'queued'`: nothing was handed to a worker, so there is nothing to reap. Recovery closes it with `worker_stopped_at_us` set (§9.3 row 1). |
| tombstoned job, any run | unchanged | deletion itself sets `worker_stopped_at_us` only via the probe/confirmation path |

`provenance` is written once at run creation and never updated: the runtime
worker always writes `runtime`; the legacy importer (task 03) always writes
`legacy_import`. This is the typed basis that keeps an imported 2019 job
deletable while a crashed runtime run from today is not.

**Three enforcement points, each inside its own transaction:**

1. **Retry / new attempt creation** (`Repository.create_run`, task 05's retry
   path). `BEGIN IMMEDIATE`; require `NOT may_still_write(:job)` → otherwise
   `Conflict{code:'worker_unconfirmed'}` with the offending run ids in
   `Conflict.detail`. Creating Run 2 while Run 1's liveness is unresolved is
   impossible by construction — this is the fix for the Run 1 → Run 2 bypass.
   The code is `worker_unconfirmed`, not `worker_still_running`: this check reads
   rows only and never probes, so it cannot assert that a writer exists
   (`records.md` §6.2).
2. **Worker claim / single-GPU-worker slot** (§9.4 claim). The same predicate is
   evaluated **globally**, over all jobs, in the claiming transaction: a worker
   slot is not handed out while any run anywhere has unproven liveness. The
   global form additionally covers **open** runs, which the per-job
   `ux_runs_one_open` index cannot speak for across jobs — an open
   `status<>'queued'` runtime run is a writer by definition, and an open run that
   died before recording `worker_pid` must not free the slot (test (f) below).
   The eligible claim target itself is `status='queued'`, so it is excluded by
   the `status <> 'queued'` term and can never block its own claim:

   ```sql
   -- the claim gate: may_still_write over all jobs, plus every open writer
   NOT EXISTS (
       SELECT 1 FROM runs r
        WHERE r.provenance = 'runtime'
          AND r.status <> 'queued'                     -- excludes the target itself
          AND (r.ended_at_us IS NULL                    -- open: a writer may exist
               OR r.worker_stopped_at_us IS NULL)      -- terminal: liveness unproven
   )
   ```

   The process-liveness check is the runtime part: the claim does a `kill(pid, 0)` /
   process-table probe of every `runs.worker_pid` with
   `worker_stopped_at_us IS NULL`, and if any probe says "alive or unknowable"
   the claim fails closed. A DB row that is terminal is not evidence; the PID
   probe is the evidence, and when the probe itself cannot run the answer is
   "not stopped" (fail closed, §9.5). Two outcomes, two codes: a probe that
   positively reports a recorded pid alive is
   `Conflict{code:'worker_still_running'}`; a predicate hit with an inconclusive
   probe is `Conflict{code:'worker_unconfirmed'}`. This is the only path that may
   raise the first code, because it is the only one that probes.
3. **Deletion** (§4.2/§4.3). The authorization transaction evaluates
   `NOT may_still_write(:job)` over **all** runs before writing
   `deletion_state='cleanup_pending'` → otherwise `409 {code:'worker_unconfirmed'}`
   (rows only, no probe). A newer, fully-confirmed Run 2 cannot
   clear Run 1's block, because Run 2's confirmation sets its own
   `worker_stopped_at_us` and leaves Run 1's NULL.

**Reconciliation with recovery and operator confirmation:**

- Recovery (§9.3) may close a run as `interrupted` and leave
  `worker_stopped_at_us` NULL. That is the correct, safe state: the run is
  terminal (no further writes by us) but its writer is unproven, so both retry
  and deletion are blocked until §9.5 resolves it.
- §9.5 is the only way out: reap the recorded `worker_pid`, wait, probe; on
  proof set `worker_stopped_at_us`. If proof is impossible, an audited
  `operator_confirmation` row records the human assertion, and the pointer is
  set with `confirmed_by`/`confirmed_at_us` (`Q11` decides who may assert).
- A blocked retry therefore surfaces as `409 worker_unconfirmed`, the same
  error code deletion uses. Anything else would let the retry path become the
  bypass this predicate exists to close.

**Design walkthrough W8 + implementation-stage test requirement.** §17 W8 walks
the exact two-run sequence (Run 1 interrupted with unresolved liveness → Run 2
created and completed with confirmation → deletion attempt) as a design check.
Task 02 and task 05 must ship tests that insert Run 1 with `ended_at_us` set and
`worker_stopped_at_us` NULL, then assert:

(a) `create_run` for a second attempt raises `Conflict{code:'worker_unconfirmed'}`;
(b) after setting `worker_stopped_at_us`, the same call succeeds;
(c) with Run 2 present and confirmed, `authorize_deletion` still raises
    `Conflict{code:'worker_unconfirmed'}` while Run 1 is unresolved — a newer
    confirmed run cannot hide an older unresolved one;
(d) an **open active run** blocks another worker claim **globally**, i.e. even for
    a different job;
(e) a **terminal but unconfirmed** run also blocks claims (task 05's probe path),
    raising `worker_still_running` when the probe positively finds the pid alive
    and `worker_unconfirmed` when it cannot decide;
(f) the claim/spawn/PID-recording crash windows fail **closed**: a run row that
    exists without a recorded `worker_pid`, or a claim whose spawn died before
    recording, must not free the slot;
(g) imported runs are excluded only because the import/cutover boundary quiesces
    them — the test asserts the `provenance='legacy_import'` exclusion, not a
    general assumption that old rows are safe;
(h) `await` is not used to express any of this — every assertion is on a
    transaction-visible row.

These are future implementation acceptance requirements. Task 01 does not
simulate them with prose and does not claim any of them holds today.

## 4. Deletion protocol (durable tombstones, chosen design)

**Chosen protocol: (a) retain tombstoned metadata until physical cleanup
succeeds.** Rows are never removed while a path they own might still need
cleanup, and a cascading delete is never the trigger for `unlink`. The rejected
alternative (b, a separate durable task queue) would duplicate path/state that
already lives in `artifacts`/`recordings` and would need its own crash story for
exactly the same rows.

### 4.1 Retained identifiers and states

While a job is a tombstone (`jobs.deletion_state='cleanup_pending'`) everything
needed to finish cleanup is retained and immutable:

- `jobs.public_id`, `status` (frozen), `row_version`, `current_run_id`,
  `current_revision_id`, `timed_revision_id`;
- every `artifacts` row with `root_id`, `relative_path`, `kind`, `generation`,
  `state` (`delete_pending` → `deleted`), `deleted_at_us`;
- every `runs`/`transcript_revisions`/`segments`/`speakers` row (needed so the
  completion step can remove them in order and so a report can name them);
- one `deletion_log` row (`state='pending'`, `detail_json` carrying per-file
  errors and the operator request).

`recordings` are **not** touched: a recording is shared media (§4.4).

### 4.2 Job deletion ordering

1. **Authorize.** `DELETE /api/jobs/{id}`, handled by
   `Repository.authorize_deletion`. Rejected with `409 {code:'job_active'}` while
   any run of the job is still open (`ended_at_us IS NULL`), and with
   `409 {code:'worker_unconfirmed'}` while `may_still_write(:job)` (§3.7) holds
   for **any** run of the job — not just `current_run_id` and not just the latest
   attempt. The predicate and the `deletion_state` write happen in one
   `BEGIN IMMEDIATE`, so a retry cannot slip a new run in between the check and
   the tombstone. A tombstoned job returns the same ticket (idempotent), not
   404/409.
2. **Tombstone (one TX).** `deletion_state='cleanup_pending'`, `row_version+1`,
   insert `deletion_log(pending)`, and set `state='delete_pending'` on every
   artifact of the job. Commit. Response:
   `{job_id, deletion_id, state:'cleanup_pending', artifacts_pending:N}`.
3. **Physical cleanup (per artifact, each in its own short TX).** Resolve
   `(root_id, relative_path)` through the root mapping, refuse paths that escape
   the root, `unlink`. A **missing file counts as success**. On success:
   `state='deleted'`, `deleted_at_us` (row retained). On failure: keep
   `delete_pending`, append the error to `deletion_log.detail_json`, continue with
   other artifacts.
4. **Final metadata removal (one TX).** When the job has zero artifacts in
   `delete_pending`: delete `segments`, `speakers`, `artifacts`, then
   `transcript_revisions`, `runs`, `job_events`, `jobs`; set the log row
   `state='complete'`, `completed_at_us`. Commit. This step is metadata-only and
   atomic, so it cannot half-finish.

Ordering is absolute: **durable operator authorization → physical cleanup →
final metadata removal.** No filesystem action happens without a
`delete_pending`/`cleanup_pending` row that already authorized it, and no
metadata row is removed before its file is confirmed gone (or confirmed
already-missing).

### 4.3 Active jobs and terminal worker confirmation

A status label is not evidence that nothing is writing. Two different facts are
recorded separately (`§2.1`): `runs.ended_at_us` (*the attempt is finished*) and
`runs.worker_stopped_at_us` (*no process can still write this job's files*).
Deletion requires both.

Cancellation has two shapes, and they are not the same operation:

- **Queued cancellation (no worker ever launched).** `runs.worker_pid IS NULL`
  and no child process exists. `cancel_requested` → `canceled` in one
  `BEGIN IMMEDIATE` from the route or from startup recovery, setting
  `ended_at_us` and `worker_stopped_at_us` together. Nothing to reap.
- **Active cancellation (worker running).** `POST /api/jobs/{id}/cancel` records
  `cancel_requested` and the request time; it does **not** kill anything. A
  reaper (the worker's own path where possible, otherwise startup recovery)
  terminates the child PIDs recorded for the run, then confirms no descendant can
  write. Only then does one transaction set the run and job to `canceled`, with
  `ended_at_us` and `worker_stopped_at_us`, and append `run_canceled`.

The gate, as the repository evaluates it inside the deletion transaction:

```
NOT EXISTS (SELECT 1 FROM runs r WHERE r.job_id = :job AND r.ended_at_us IS NULL)   -- no open run
AND NOT may_still_write(:job)                                        -- §3.7, over all runs
```

Both clauses range over **all runs of the job**. The older form of this gate
looked only at the latest run, which let a crash-recovered Run 1 (terminal,
liveness unresolved) be hidden behind a clean Run 2. There is no status-based
exemption: `canceled` runs also carry `worker_stopped_at_us`, because both
cancellation shapes set it in the same transaction that terminalizes the run.

`cancel_requested` is never terminal for cleanup purposes. Physical deletion of a
directory a live worker may still be writing into could resurrect files after
`unlink` — hence the confirmation requirement, and hence its placement **inside**
the write transaction instead of a pre-check. §9.4/§9.5 define how the
confirmation is obtained and what happens when it cannot be.

### 4.4 Recording deletion (separate from job/output deletion)

Job deletion removes job-owned outputs only. Recording deletion is its own
explicit operation:

1. Precondition: zero `jobs` rows reference the recording, **including
   tombstones** (`deletion_state='cleanup_pending'`). Otherwise
   `409 {code:'recording_in_use', job_count:N}`.
2. Tombstone (one `BEGIN IMMEDIATE`): re-count references inside the same
   transaction; if still zero and `state='active'` → `state='delete_pending'` +
   `deletion_log(pending)`. Commit.
3. Physical cleanup of the media file; **already-missing is success**.
4. Final TX: hard-delete the `recordings` row, log `complete`.

**Race prevention (transactional boundary).** SQLite has exactly one writer.
Job creation runs `BEGIN IMMEDIATE`, validates `recordings.state='active'`, and
inserts the FK reference; recording deletion runs `BEGIN IMMEDIATE`, re-counts
references, and flips state. The two transactions cannot interleave, so the
reference/deletion race is impossible: either the insert commits first (delete
then sees a reference and refuses) or the delete commits first (the insert sees
`state='delete_pending'` and fails validation). This is a serialization
argument, not a heuristic — but it depends on **one app process per database**
(§9), which is the supported deployment.

### 4.5 Crash recovery and idempotent retry

| Crash point | Durable state left behind | Recovery |
|---|---|---|
| after authorize, before tombstone TX | nothing | operator/request retried; no files touched |
| after tombstone TX, before any unlink | job tombstoned, N artifacts `delete_pending` | startup/cleanup pass resumes at §4.2 step 3 |
| mid-cleanup (k some deleted) | mix of `deleted` / `delete_pending` | resume; `deleted` rows are skipped; missing files succeed |
| between unlink and the per-file TX | file gone, row still `delete_pending` | next pass finds it missing → success |
| mid step 4 | impossible: single TX | — |
| after step 4, log not yet read | log `complete`, rows gone | `DELETE` returns 404; log proves completion |
| crash after `cancel_requested`, before any reap | run open, `worker_stopped_at_us NULL` | §9.3: queued ⇒ `canceled`; active ⇒ reap then `interrupted`/`canceled`; never delete yet |
| crash mid-reap during active cancellation | run open or `cancel_requested`, `worker_stopped_at_us NULL` | §9.3 reaps or, if liveness is unprovable, `interrupted` + `409 worker_unconfirmed` (§9.5) |
| crash after reap, before the terminal TX | process gone, no durable confirmation | startup probes the recorded PIDs, finds none alive, and commits `interrupted` setting `worker_stopped_at_us`; deletion then legal |

Idempotency rules: repeating cleanup never fails on an already-deleted file and
never resurrects a row; repeating the delete request on a tombstone is a no-op
that returns the ticket; a `deleted` artifact row is never unlinked twice.

### 4.6 Reconciliation is report-first

An unreferenced file is **not** authorization to delete it. The reconciliation
pass (startup or operator-run) may:

- report files present under a root with no `artifacts`/`recordings` row
  (orphans, including §5 publication leftovers);
- report `delete_pending`/`cleanup_pending` rows whose files are already gone;
- finish cleanup **only** for rows already in `delete_pending`
  (`cleanup_pending` for the job).

It must never `unlink` a file merely because no row references it, and never
deletes a recording or artifact that a live row still points at. Shared media
safety depends on this rule holding even when the DB is stale.

## 5. Export/artifact publication (safe under DB failure)

### 5.1 Unique, immutable destinations

Every published generation gets its own path; nothing durable is ever
overwritten:

```
<artifact_root>/jobs/<public_id>/<revision_id>/<kind>-<artifact_id>.<ext>
```

`artifact_id` is a UUID allocated **before** any bytes are written (during
prepare), and `generation` deliberately does **not** appear in the path; it is
metadata ordering assigned inside the commit transaction (§3.5 step 3). That
removes the old ordering trap where a path depended on a number that could only
be known after the transaction. No group name and no job filename appear in a
durable path.

`UQ(root_id,relative_path)` makes a duplicate destination a constraint error
rather than a silent overwrite — but that check happens *after* the file exists,
so it is **not** the overwrite protection. Publication itself is no-clobber:

- staging file is created with `O_CREAT|O_EXCL`;
- the move to the final path uses `renameat2(RENAME_NOREPLACE)` where available,
  `link()` + `unlink()` of the staging name otherwise (fails with `EEXIST`).

A collision is therefore an error that leaves the existing file untouched, never
a replacement. This matters because two app processes *could* be pointed at one
root even though only one may own the database (§9).

Legacy imports keep their original filenames as imported artifact rows
(`relative_path` = legacy path, `state='published'`). They are immutable and are
never overwritten by new generations.

### 5.2 Sequence (filesystem first, one commit second)

Two layers, one owner per layer. `ArtifactService.prepare` (task 04) does all
file work and **commits nothing**; `Repository` (task 02) does the only commit.
Nested or independent commits are prohibited.

| Step | Where | Owner | Action |
|---|---|---|---|
| P1 | outside TX | `ArtifactService.prepare` | Allocate `artifact_id` per output, choose the final path from it, render bytes into `<root>/staging/<artifact_id>.tmp` with `O_EXCL` |
| P2 | outside TX | `ArtifactService.prepare` | `fsync` file (+ parent dir where supported), no-clobber move to the unique final path, `stat` size, `sha256` the bytes, return `PreparedArtifact(id, kind, job_id, run_id, revision_id, root_id, relative_path, size_bytes, sha256, media_type)` — **no database row, no `Artifact` object** |
| P3 | one `BEGIN IMMEDIATE` | `Repository.finalize_success` (§3.5), or exactly one of `commit_edit_revision`/`select_revision`/`attach_artifacts` (§3.4a–c) | Validate ownership/pointer/version preconditions, insert revision+segments+speakers only where that command creates a revision, insert artifact rows `state='published'` with `generation=max+1` and validated target ownership, update the pointers that command owns, append event, commit |
| P4 | outside TX | caller (task 04/07) | Report leftovers, run §4.6 reconciliation; **no deletion** (see 5.4) |

If P2 fails part-way, some files exist with no rows. They are unreferenced
orphans by construction, because their ids/paths only get referenced by a P3 that
never ran. A retry allocates **new** ids, so a half-published set can never be
mistaken for a complete one.

### 5.3 Failure behavior

| Failure | Durable result | Consequence |
|---|---|---|
| P1 staging write fails | no rows, no final files | retry is safe; staging garbage reported |
| P2 fails after some moves (partial multi-file publication) | files at unique final paths, **no** artifact rows | genuinely unreferenced orphans; reported, not deleted (5.4) |
| DB commit fails in P3 | rows unchanged; previously selected revision and its artifacts still selected | **the old metadata cannot point at new bytes** — the new files were never referenced |
| crash between P2 and P3 | same as commit failure | reaper/retry; orphans reported |
| collision at P2 | existing file untouched, `EEXIST` surfaced | retry with a new id; never an overwrite |
| P4 reconciliation fails | nothing | exported state unaffected |

The acceptance property, restated exactly: *a failed publication/promotion
cannot leave the previously selected revision pointing at newly generated bytes*,
because promotion is one atomic commit over rows that point at paths written
earlier and never overwritten, and the reference is created only in that commit.

### 5.4 Referenced vs unreferenced, and who may authorize deletion

Three distinct categories — the previous text collapsed the first and third:

1. **Referenced.** An `artifacts` row with `state='published'` selected by the
   resolution rule in 5.5 for `current_revision_id`, `timed_revision_id`, or a
   live run's `audio_conversion`. **Never** deletable.
2. **Retained, not referenced.** Published artifacts of a superseded revision or
   an older generation of a selected one. They are real history: `has_timing=0`
   edits keep the timed revision's exports exactly so words/SRT stay browsable
   (§3.6), and reselecting a historical revision must resolve to files that still
   exist. **Retained by default while Q9 is open.**
3. **Genuinely unreferenced.** A file with no artifact row at all (publication
   leftovers, §5.2 P2/P3 crashes, lost-staging debris), or a row in
   `delete_pending`.

Promotion **authorizes nothing.** It only inserts published rows and moves
pointers. It never sets `delete_pending`, and it never unlinks. This is the
finding-5 fix: previously promotion marked superseded artifacts
`delete_pending`, which silently destroyed retained history under an unresolved
retention policy.

Cleanup of category 2 requires an explicit, recorded authorization: a
`deletion_log` row plus an operator/retention policy (`Q9`), executed through the
§4.2 per-file protocol. Cleanup of category 3 is **report-only** unless it is
already `delete_pending` for some other authorized reason (§4.6).

### 5.5 Deterministic artifact resolution (and how routes use it)

Resolution is a single query with an explicit, total ordering — never an
unordered `LIMIT 1`:

```sql
SELECT * FROM artifacts
 WHERE job_id = :job_id AND kind = :kind AND revision_id = :revision_id
   AND state = 'published'
 ORDER BY generation DESC, created_at_us DESC, id DESC
 LIMIT 1;
```

`kind`/`revision` are chosen by role — `ArtifactRole` is exactly
`'current_text' | 'timed' | 'run_audio'`: `transcript_txt` from
`jobs.current_revision_id`; `transcript_json`/`subtitle_srt`/words from
`jobs.timed_revision_id`; `audio_conversion` from the latest run of the job.
If that revision id is `NULL`, or no `published` row exists, the response is
today's `404 "No <kind> file for this job"`.

**Missing or previously deleted exports.** If a revision is an authority pointer
and its artifact row is `missing`/`deleted`/absent, the routes do not fail
silently. Rendering is split into two helpers with **different pointer effects**,
and the caller names which one it wants; intent is never inferred from the fact
that a file was missing.

*Repair — pointer-neutral:*

```python
ExportService.prepare_exports(public_id, revision_id, role, kinds) -> PreparedExports
    # task 07. READ/RENDER/PREPARE ONLY: renders from the immutable revision data
    # (segments/text_body; no source audio needed for TXT/SRT/JSON), calls
    # ArtifactService.prepare for new unique paths, writes NO row and NO pointer.
    # Returns the prepared artifacts plus the pointer and row_version it observed;
    # `prepared` is empty when nothing was missing.
    # `role` is an AttachmentRole: 'current_text' | 'timed'.

ExportService.repair_exports(public_id, revision_id, role, kinds) -> RevisionOutcome
    # task 07. prepare_exports, then exactly ONE Repository.attach_artifacts (§3.4c)
    # carrying the prepared artifacts and the observed preconditions. Never selects.
```

*Historical selection — one atomic repository write:*

```python
TranscriptService.select_revision(public_id, revision_id,                    # task 06
                                  expected_current_revision_id, expected_version,
                                  prepared_artifacts) -> RevisionOutcome
    # caller: ExportService.prepare_exports(...)          # no write
    # then exactly one Repository.select_revision         # artifact rows + pointers
```

The selecting caller passes the `expected_current_revision_id` and
`expected_version` it captured for the user action — **not** the values
`prepare_exports` observed — so a race surfaces as `stale_job`/`stale_revision`
instead of being silently re-based. Because `prepare_exports` is pointer-free, one
"make sure the exports exist" request cannot acquire two different meanings: only
the explicitly chosen command moves a pointer, and a repair followed by a selection
is two commands with two commits, whose second commit re-checks the version itself.

- **Repairing the timed role** checks `timed_revision_id`. After a plaintext save
  (`current_revision_id=R2`, `timed_revision_id=R1`), regenerating R1's SRT
  passes `role='timed'`, `revision_id=R1`, `expected_revision_id=R1` and
  succeeds — `current_revision_id` is never consulted, so the split pointer
  neither blocks the repair nor gets silently reselected.
- **Repairing the text role** checks `current_revision_id` the same way.
- `expected_version` (jobs.row_version) is still required, so a concurrent edit
  to the *other* pointer during rendering conflicts rather than being lost; the
  rendered files then stay on disk as unreferenced orphans (§5.3) and are
  report-only.

Run audio is not repairable through either helper: `audio_conversion` has no
revision pointer, so it is resolved for reads by `ArtifactRole='run_audio'` and
attached only by `finalize_success` (§3.4c).

Existing routes keep their URLs and payload shapes; they just resolve through
this rule instead of a durable file named after the job:

- `/api/preview/{id}/txt`, `/api/download/{id}/txt` → `transcript_txt` of
  `current_revision_id`;
- `/api/preview|download/{id}/srt` and `/api/words/{id}` → structured authority
  (`timed_revision_id`), so a plaintext save keeps them working (§10);
- `/json` → `transcript_json` of `timed_revision_id`;
- legacy jobs resolve to their imported artifact whose `relative_path` *is* the
  legacy filename.

## 6. Repository and service interfaces

Typed records, optionality, defaults, and versioning are in
`docs/sqlite/records.md`; this section fixes the call surface and its owners.

```python
# Ownership annotations here are CANONICAL current task numbers per
# docs/sqlite/ownership-matrix.md. A trailing (was §14 "NN") preserves the
# pre-reconciliation §14 row for history; the bare number is the current task.
class Repository:                                  # owner 04 — storage/repository.py (was §14 "02")
    # Reads / catalog
    def create_job(self, draft: JobDraft) -> Job: ...
    def get_job(self, public_id: str) -> Job | None: ...
    def list_jobs(self, query: JobQuery) -> Page[JobSummary]: ...
    def get_transcript(self, public_id: str,
                       revision_id: str | None = None) -> TranscriptRevision | None: ...
    def list_segments(self, revision_id: str, page: SegmentQuery) -> Page[Segment]: ...
    def resolve_artifact(self, public_id: str, kind: ArtifactKind,
                         role: ArtifactRole) -> Artifact | None: ...   # §5.5 ordering

    # State transitions (each is one BEGIN IMMEDIATE; never nested)
    def transition_job(self, public_id, expected: set[JobStatus],
                       target: JobStatus, event: JobEventDraft,
                       *, expected_version: int) -> Job: ...
    def create_run(self, public_id: str, draft: RunDraft, *,
                   expected_version: int) -> Run: ...
        # §3.7 point 1: raises Conflict{code:'worker_unconfirmed'} (database-only
        # predicate, no probe) while any run of this job satisfies may_still_write()
    def finish_run(self, run_id: str, result: RunResult,
                   *, expected_version: int) -> Run: ...               # non-success only
    def finalize_success(self, public_id: str, run_id: str,
                         attempt: FinalizeSuccess) -> FinalizeOutcome: ...   # §3.5
    # Three separate non-finalize writes (§3.4a–c). Exactly one per user action.
    def commit_edit_revision(self, public_id: str, edit: EditRevision) -> RevisionOutcome: ...
    def select_revision(self, public_id: str, sel: SelectRevision) -> RevisionOutcome: ...
    def attach_artifacts(self, public_id: str, att: ArtifactAttachment) -> RevisionOutcome: ...
    def claim_worker(self, *, probe: WorkerProbe) -> WorkerClaim | None: ...
        # §3.7 point 2: global may_still_write() + PID probe; fails closed.
        # Conflict{code:'worker_still_running'} when probe.live_pids names a
        # recorded worker; Conflict{code:'worker_unconfirmed'} when the predicate
        # holds but liveness is unproven (probe.unresolved_pids or no probe data)
    def authorize_deletion(self, public_id: str, *,
                           expected_version: int) -> DeletionTicket: ...   # §4.2 step 1
    def mark_worker_stopped(self, run_id: str, *, expected_version: int,
                            confirmation: OperatorConfirmation | None = None) -> Run: ...
    def set_group(self, public_id: str, group_id: str | None,
                  *, expected_version: int) -> Job: ...
    def accept_job(self, draft: JobDraft, run: RunDraft) -> tuple[Job, Run]: ...
        # §9.2 atomic acceptance as ONE Repository transaction (decision A(i),
        # approved 2026-12-22); JobService.accept_job delegates to it
    def import_legacy_record(self, import_id: str, record: LegacyJobRecord, ...) -> ImportCheckpoint: ...
        # decision B(i), approved 2026-12-22: one normalized legacy record plus its
        # import_checkpoints row in one BEGIN IMMEDIATE; the importer (task 07)
        # owns mapping policy and calls this per record
    def close_interrupted_run(self, run_id: str, result: RunResult,
                              event: JobEventDraft, *,
                              worker_stopped_at_us: int | None = None) -> Run: ...
        # decision C(i) (option a), approved 2026-12-22: the declared public
        # recovery command — one BEGIN IMMEDIATE per open run, appends
        # run_recovered, performs no file or process work
```

> **Amendment (approved 2026-12-22, task 04).** Three commands were added to the
> `Repository` class block above: `accept_job` (decision A(i)), `import_legacy_record`
> (decision B(i)) and `close_interrupted_run` (decision C(i), option (a)). Their
> full keyword surfaces are pinned in `storage/repository.py` and
> `docs/sqlite/records.md`; the one-transaction-per-command rule of §6.2
> (ownership-matrix) applies to each. `Repository.register_storage_root(root_id,
> kind, label)` was also added as a small idempotent upsert so `storage_roots`
> rows exist before artifacts reference them; it is flagged for review in PR #20.
> The `JobService.accept_job` declaration below is unchanged: 09's service
> delegates to the repository command instead of composing `create_job` +
> `create_run`.

class JobService:                                   # owners 09 (worker adapter) + 11 (recovery policy) — services/jobs.py (was §14 "05")
    def accept_job(self, draft: JobDraft, run: RunDraft) -> Job: ...     # §9.2
    def request_cancel(self, public_id: str, *, expected_version: int) -> Job: ...
    def retry_job(self, public_id: str, run: RunDraft, *,
                  expected_version: int) -> Run: ...    # CreateRun + worker_unconfirmed
    def recover_startup(self) -> RecoveryReport: ...                     # §9.3
    def delete_job(self, public_id: str, *, expected_version: int) -> DeletionTicket: ...
    def run_cleanup(self, limit: int = 100) -> CleanupReport: ...

class ArtifactService:                              # owner 03 — storage/files.py (P1/P2 only) (was §14 "04")
    def prepare(self, public_id: str, run_id: str, revision_id: str | None,
                kind: ArtifactKind, data: bytes) -> PreparedArtifact: ...
        # allocates artifact id first, stages O_EXCL, fsync, no-clobber rename;
        # commits nothing. The PreparedArtifact names its own target rows.
        # revision_id is None only for kind='audio_conversion' (SQL NULL).
    def resolve_path(self, artifact: Artifact) -> Path: ...
    def cleanup_delete_pending(self, limit: int = 100) -> CleanupReport: ...

class ExportService:                                # owner 10 — services/exports.py (was §14 "07")
    def render(self, revision: TranscriptRevision, kinds: tuple[ArtifactKind, ...]
               ) -> tuple[PreparedArtifact, ...]: ...
    def prepare_exports(self, public_id: str, revision_id: str,
                        role: AttachmentRole,
                        kinds: tuple[ArtifactKind, ...]) -> PreparedExports: ...
        # §5.5 REPAIR PRIMITIVE: read + render + prepare only. Writes no row and
        # no pointer. Returns the prepared artifacts (possibly empty) plus the
        # observed pointer/version. Never selects; takes no selection intent.
    def repair_exports(self, public_id: str, revision_id: str,
                       role: AttachmentRole,
                       kinds: tuple[ArtifactKind, ...]) -> RevisionOutcome: ...
        # §5.5 REPAIR: prepare_exports, then exactly ONE attach_artifacts with the
        # observed preconditions. Pointer-neutral; never selects.

class TranscriptService:                            # task 06 — services/transcripts.py
    def add_revision(self, public_id: str, draft: RevisionDraft, select: bool,
                     expected_current_revision_id: RevisionPrecondition,
                     artifacts: tuple[PreparedArtifact, ...] = (), *,
                     expected_version: int) -> RevisionOutcome: ...   # §3.4a
    def save_text_only(self, public_id: str, text: str, select: bool,
                       expected_current_revision_id: RevisionPrecondition,
                       *, expected_version: int) -> RevisionOutcome: ...  # §3.4a
    def select_revision(self, public_id: str, revision_id: str,
                        expected_current_revision_id: RevisionPrecondition, *,
                        expected_version: int,
                        prepared_artifacts: tuple[PreparedArtifact, ...] = ()
                        ) -> RevisionOutcome: ...   # §3.4b — ONE write, no repair
        # The caller supplies expected_current_revision_id/expected_version from
        # the read that motivated the action, and prepared_artifacts from
        # ExportService.prepare_exports (which writes nothing). Never re-bases a
        # stale expectation on freshly observed values.
    def rename_speaker(self, public_id, old: str, new: str,
                       expected_current_revision_id: RevisionPrecondition, *,
                       expected_version: int) -> RevisionOutcome: ...
    def merge_speakers(self, public_id, sources: list[str], target: str,
                       expected_current_revision_id: RevisionPrecondition, *,
                       expected_version: int) -> RevisionOutcome: ...

class CatalogService:                               # task 08 — services/catalog.py
    def create_group(self, name: str) -> Group: ...
    def delete_group(self, group_id: str) -> DeletionTicket: ...
    def upsert_dictionary(self, scope: DictionaryScope,
                          entries: list[DictionaryEntryDraft]) -> None: ...
    def resolve_dictionary(self, group_id: str | None) -> list[DictionaryEntry]: ...
```

**Composition rule.** Every write is `prepare` (filesystem, no DB) → exactly one
`Repository` unit-of-work call: `finalize_success` for a machine result,
`commit_edit_revision`, `select_revision` or `attach_artifacts` for every other
transcript write. `ArtifactService.publish` no longer exists: it could not tell
whether it was supposed to commit, and a service that both writes bytes and
commits rows is how nested independent commits appear. `TranscriptService.*` and
`ExportService.*` never call `Repository` more than once per user action, and the
route layer never composes two repository calls into one logical write.

`RevisionOutcome` = `{job: Job, revision: TranscriptRevision,
artifacts: tuple[Artifact, ...], created_revision: bool,
pointers_changed: tuple[str, ...]}`; `created_revision` is `False` for
`select_revision` and `attach_artifacts`. `PreparedArtifact`/`FinalizeSuccess`/
`FinalizeOutcome`/`EditRevision`/`SelectRevision`/`ArtifactAttachment` and the
`UnsetType`/`UNSET` sentinel are declared in `records.md`; `str | None | UnsetType`
is spelled `RevisionPrecondition` there and is never `object`.

`Page[T]` returns `items`, `next_cursor`, `has_more`; cursors are opaque and
filter-bound. Errors are typed: `ValidationError` (bad caller data → 400),
`NotFound` (404), `Conflict` (409, carries `code` and optional `current`),
`StorageError` (path mapping/publication), `StorageUnavailable` (busy/locked,
read-only, corrupt, disk-full, I/O) with a stable machine-readable `code` and
preserved cause. Database errors never become empty results.

Ownership map (no task invents a second interface):

| Interface | Owner | Consumers |
|---|---|---|
| `Repository`, `storage/database.py`, `storage/schema.py` | 02 | 03–09 |
| `ArtifactService` (prepare only), `storage/paths.py` | 04 | 05, 06, 07, 09 |
| `JobService`, durable transitions, one-open-run guard, `claim_worker`, `authorize_deletion`, cancel/reap/recovery | 05 | 09, 10 |
| `TranscriptService` (structured + text-only + speakers, `select_revision`) | 06 | 07, 09 |
| `ExportService` (`render`, `prepare_exports`, `repair_exports`) | 07 | 09 |
| `CatalogService` (groups, dictionary precedence) | 08 | 09 |
| Legacy importer (`scripts/import_legacy.py`, writes `provenance='legacy_import'`) | 03 | — |
| Route adaptation | 09 | browser |
| MCP parity | 10 | proxy |

Task boundaries, stated because they drifted between revisions of this document:
task 03 is **only** the legacy importer — it is not the runtime worker adapter,
which is task 05; artifact preparation is task 04; export rendering/repair is
task 07. No import-only responsibility is assigned to the importer.

## 7. Connection, async, and transaction policy

- Stdlib `sqlite3`, migrations, repository/service modules; no ORM.
  `storage/database.py`, `storage/schema.py`, `storage/repository.py` are task 02.
- Each synchronous unit of work owns its connection; set
  `PRAGMA foreign_keys=ON`, configured `busy_timeout`, and row factory at
  connection creation. Never share a connection across threads or concurrent
  requests. Verify the pragma at startup and in tests.
- Short explicit transactions; `BEGIN IMMEDIATE` for every state transition,
  pointer change, tombstone flip and promotion. Bounded retries with backoff for
  `SQLITE_BUSY`/`LOCKED`; `SQLITE_FULL`, read-only, corruption and I/O failures
  surface immediately as service errors — no blind write retries.
- FastAPI async routes call sync DB work through `asyncio.to_thread` or an
  equivalent bounded executor. **No SQL transaction spans inference, conversion,
  HTTP streaming, external process execution, or large file copies.**
- WAL is the default only for a local filesystem with working SQLite locking and
  shared memory; NFS/SMB database placement is unsupported. `synchronous=FULL`
  for migration/cutover, with any later durability tuning documented. Backups use
  the SQLite online backup API or a quiesced checkpointed snapshot including WAL.

## 8. File/path lifecycle

Store `(root_id, relative_path)` for every media/artifact reference. Config maps
root IDs to operator paths; import must report unmappable external absolute paths
and accept explicit root mappings. Resolve under the configured root; reject
absolute paths, `..`, symlink escapes, and caller-supplied path components
outside the approved mapping. Never derive durable identity/path from a mutable
group name.

- **Upload:** stream to a unique staging file in the media root, flush/close,
  atomically publish where supported, then transactionally insert
  recording/job. On DB failure leave a reportable orphan; never silently delete
  user media.
- **Result/export:** §5.
- **Deletion:** §4.
- **Group rename/move:** metadata only; never relocates stored media/artifacts.

## 9. Durable queue, transitions and acceptance

Public API status mapping is unchanged:

| Internal durable state | Existing API compatibility |
|---|---|
| `queued` | `queued` |
| `transcribing`/`diarizing`/`merging`/`building_outputs` | preserve those phase strings |
| `complete` | `complete` |
| `failed`/`interrupted`/`canceled` | existing `error` shape/status until a separately approved API change |
| `cancel_requested` | current phase plus step/event; not complete until worker termination |

### 9.1 Allowed transition matrix

Anything not listed is rejected with `409 Conflict`. Every transition carries
`expected_version` and writes a `job_event`.

| From | To | Condition |
|---|---|---|
| — | `queued` | atomic acceptance of job + first run (§9.2) |
| `queued` | `transcribing` | worker claim, compare-and-set (records `worker_pid`) |
| `queued` | `cancel_requested` | operator cancel while still enqueued |
| `queued` | `canceled` | queued cancellation with `worker_pid IS NULL` — no process to reap, so `ended_at_us` and `worker_stopped_at_us` are set in the same transaction (§4.3) |
| `queued` | `failed` | enqueue/setup failure, `error_code` set |
| `queued` | `interrupted` | crash recovery at startup: durable `queued` row claims no live worker |
| `transcribing` | `diarizing` \| `failed` \| `cancel_requested` \| `interrupted` | stage result / error / cancel request / crash |
| `diarizing` | `merging` \| `failed` \| `cancel_requested` \| `interrupted` | same |
| `merging` | `building_outputs` \| `failed` \| `cancel_requested` \| `interrupted` | same |
| `building_outputs` | `complete` | **one** `finalize_success` transaction (§3.5): the revision, its segments/speakers, the artifact rows and the terminal run state come into existence in that same commit. There is no precondition "a revision is already selected". |
| `building_outputs` | `failed` \| `cancel_requested` \| `interrupted` | error / cancel request / crash |
| `cancel_requested` | `canceled` | **only** after the worker-stop confirmation is durably obtained (`worker_stopped_at_us` set), §9.4 |
| `cancel_requested` | `failed` | worker died on its own without a clean stop, so the attempt is an error rather than a cancelled run |
| `cancel_requested` | `interrupted` | crash/startup where it cannot be established that the worker stopped (§9.5) — recovery path, not a dead end |
| `failed` \| `interrupted` \| `canceled` | `queued` | explicit operator retry; **must** create a new run in the same transaction, and is refused with `409 worker_unconfirmed` while any run of the job satisfies `may_still_write` (§3.7 point 1) |
| `complete` | — | terminal; edits create revisions (§3.4a), never a status change |

Job status and its latest run status move in the same transaction, and the
one-open-run index (`ended_at_us IS NULL`) makes "two open attempts" impossible.
Any transition to `canceled|failed|interrupted|complete` sets `runs.ended_at_us`;
**every** terminal transition that asserts the writer is gone also sets
`worker_stopped_at_us` — `canceled` always (both cancellation shapes, §4.3), and
`failed`/`interrupted` whenever a probe of the recorded PID succeeded. A
`failed`/`interrupted` row with `worker_stopped_at_us IS NULL` is a legal, safe
state on purpose: it is what blocks retry and deletion until §9.5 resolves it.

Transcript selection is **not** a status transition. `commit_edit_revision`,
`select_revision` and `attach_artifacts` (§3.4a–c) change pointers and
`row_version` only; a `failed` job whose older revision is selected stays
`failed`. There is no row here that turns `failed`/`interrupted` into `complete`.

There is no `complete → complete` overwrite and no implicit retry/resume.

### 9.2 Atomic acceptance

1. `BEGIN IMMEDIATE`: insert `jobs` (`status='queued'`, `current_run_id=NULL`,
   `settings_json` + version), insert `runs` (`attempt=1`, settings/model
   snapshot), append `job_event`, set `jobs.current_run_id`, commit.
2. Enqueue in memory (`_queue_order`/`asyncio.Queue`) **after** the durable
   commit.

> **Amendment (approved 2026-12-22, task 04).** Step 1 is implemented as the
> single `Repository` command `Repository.accept_job(draft, run) -> tuple[Job,
> Run]` (decision A(i)); `JobService.accept_job` delegates to it. No
> two-transaction composition and no nesting exist on this path.

If enqueue fails after the durable accept: the job stays durable in `queued` with
a run row; the API returns `503 {code:'QUEUE_UNAVAILABLE', job_id, durable:true}`
so the caller is never told the job vanished, and the recording is never
deleted. Startup reconciliation compares durable `queued` rows against the
in-memory queue and either enqueues or reports them per the configured restart
policy — that policy is **OPEN DECISION Q5**, not something this document
decides. What is decided: no silent loss, no automatic successful completion.

Supported processing: one app process per database and one GPU-consuming queue
worker (`app.py:411-418,2080-2089`). SQLite does not coordinate multiple
in-memory schedulers, and §4.4's serialization argument depends on it.

### 9.3 Startup recovery (including cancellation)

On start, after opening the database, the app reconciles every **open run**
(`ended_at_us IS NULL`) before serving requests. It never guesses from a status
string alone; it decides from the recorded process facts (`worker_pid`,
`cancel_requested_at_us`, `ended_at_us`) plus a liveness probe of the recorded
PID and its recorded descendants.

| Durable pre-state of the open run | Determination | Transition |
|---|---|---|
| `queued`, `worker_pid IS NULL`, not in the queue | never launched, nothing to reap | `queued → interrupted` with `worker_stopped_at_us` set (nothing was handed to a worker, §3.7) unless a restart policy re-enqueues it — Q5 |
| `queued`, cancel requested, `worker_pid IS NULL` | queued cancellation | `→ canceled` with `ended_at_us`+`worker_stopped_at_us` (§4.3) |
| `transcribing\|diarizing\|merging\|building_outputs`, `worker_pid` dead, no descendants | crash, no writer remains | `→ interrupted`, set `worker_stopped_at_us` (probe is the evidence) |
| any active status, `worker_pid` alive (e.g. orphan after supervisor restart) | a writer still exists | reap it (terminate, wait, confirm) then `→ interrupted`; never delete while it runs |
| `cancel_requested`, `worker_pid` dead | worker died between request and confirmation | `→ failed` (an error, not a completed cancel) |
| `cancel_requested`, worker alive | finish the cancellation | reap, confirm, then `→ canceled` (§9.4) |
| `cancel_requested`, liveness **undeterminable** (foreign host, unreadable `/proc`, PID reuse ambiguity) | cannot prove safety | `→ interrupted` with `worker_stopped_at_us` left `NULL`; §3.7 then blocks retry **and** deletion until an operator confirms (§9.5) |
| `provenance='legacy_import'` (any status) | historical row, no process owned by this app | not touched by recovery at all |

Recovery writes exactly one transaction per run and appends `run_recovered`.
`interrupted` is therefore reachable from every active status **and** from
`cancel_requested`. Recovery never writes to a run whose `ended_at_us` is already
set, so it can neither clear nor populate another run's `worker_stopped_at_us`:
an older unresolved block survives any number of later recoveries and later
attempts (§3.7).

> **Amendment (approved 2026-12-22, task 04).** The per-run closure is the
> declared public command `Repository.close_interrupted_run(run_id, result,
> event, *, worker_stopped_at_us=None) -> Run` (decision C(i), option (a)):
> one `BEGIN IMMEDIATE` per open run, appends the caller-supplied
> `run_recovered` event, performs no file or process work. Task 11's
> `recover_startup` orchestrates which runs to close and with what outcome;
> it never opens its own transaction.

**Retry after recovery** is a separate transaction (`create_run`, §3.7 point 1)
that re-evaluates `may_still_write(:job)` across all runs. Recovery closing the
run as `interrupted` therefore does **not** unlock retry by itself — only
`worker_stopped_at_us` on that run does.

### 9.4 Worker-stop confirmation

`worker_stopped_at_us` is obtained only by an affirmative act:

1. terminate each recorded descendant (process group first, then direct PIDs),
2. `waitpid` until reaped **and** probe that no PID in the recorded set is alive,
3. only then `Repository.mark_worker_stopped(run_id)` in a `BEGIN IMMEDIATE` that
   also sets `ended_at_us` and the terminal status.

Ordering is deliberate: files are cleaned **after** this commit (§4.2), never
before, so a surviving child cannot recreate files after `unlink`. A status
label alone — including `canceled` written by a previous process that died before
confirming — never authorizes deletion, which is why stage 1 of §4.2 evaluates the
all-runs gate predicate inside the deletion transaction.

This field is per run and is never bulk-set, inherited, or copied when a new
attempt is created: Run 2's confirmation sets only Run 2's
`worker_stopped_at_us`. That property is exactly what makes §3.7's per-job
predicate work, and it is why a newer completed attempt cannot clear an older
attempt's unresolved worker-safety block.

**Reconciliation of the four entry points.** All four read the same predicate and
none of them writes another run's proof:

> Owner cells in this table are **canonical task identities** (as reconciled by
> `docs/sqlite/ownership-matrix.md`), not §14 labels. Each `(§14 "NN")` suffix is a
> preserved quote of this section's original pre-reconciliation label and must not
> be re-read as the owner. This table's `Writes` column is baseline behavioral text
> and is preserved as written; see `docs/sqlite/ownership-matrix.md` §8 for the
> field mapping the declarations actually support (the `runs` table has no
> `confirmed_by` / `confirmed_at_us` columns — that wording needs separate
> approval to reword).

| Entry point | Owner | Reads | Writes |
|---|---|---|---|
| recovery (`recover_startup`) | 04 commits the transaction; 11 decides timing (§14 "05") | `worker_pid`, `cancel_requested_at_us`, probe | its own open run's status, `ended_at_us`, `worker_stopped_at_us` if proven |
| retry (`create_run`) | 04 (§14 "05 → Repository") | `may_still_write(:job)` over all runs | a **new** run row only, or `Conflict{code:'worker_unconfirmed'}` |
| worker claim (`claim_worker`) | 04 (§14 "02/05") | `may_still_write()` **globally** + PID probe of every unresolved row | `worker_pid` on the claimed run, else fail closed with no claim |
| deletion (`authorize_deletion`) | 04 (§14 "02") | `may_still_write(:job)` over all runs + no open run | `deletion_state`, `deletion_log`, artifact states |
| operator confirmation | 04 — the declared `confirmation=` parameter of `mark_worker_stopped`, gated by **Q11** (§14 "02") | `operator_confirmation` row | that run's `worker_stopped_at_us` with `confirmed_by`/`confirmed_at_us` |

**Runtime enforcement of the single-GPU-worker guarantee.** The one-open-run
index is *per job*, so it says nothing about a terminal row whose writer is
unresolved, nor about an open run belonging to a different job. The guarantee
is preserved at the claim step: a worker slot is handed out only when

```sql
NOT EXISTS (SELECT 1 FROM runs r
             WHERE r.provenance = 'runtime'
               AND r.status <> 'queued'
               AND (r.ended_at_us IS NULL            -- open writer (any job)
                    OR r.worker_stopped_at_us IS NULL))   -- terminal, unproven
```

holds over **all jobs**, not just the one being claimed, **and** every
`runs.worker_pid` in that set probes dead. If the probe cannot be executed (no
permission, foreign container, PID reuse ambiguity) the claim returns "not
stopped" and no worker is started — failing closed is the only option that keeps
a second GPU consumer from starting beside a possibly-live one.

### 9.5 When confirmation is impossible

If liveness cannot be determined (see §9.3), the contract does **not** degrade to
"assume it stopped". The run becomes `interrupted` with `worker_stopped_at_us`
left `NULL` — that durable fact *is* the block; `cleanup_blocked` is a derived
report label, not a stored column, so there is no second source of truth to keep
in sync. Because the predicate in §3.7 ranges over all runs of the job, this
single row blocks **both** output deletion (`409 {code:'worker_unconfirmed'}` from
stage 1 of §4.2) **and** retry/new-attempt creation (`409 {code:'worker_unconfirmed'}`
from `create_run`). It is one condition, so it has one code; only task 05's claim
path, which probes, can additionally report `worker_still_running`.
Publication and reads remain permitted because they never write into a directory
a foreign process might still own. Clearing the block means recording a
confirmation: an `operator_confirmation` row (`run_id`, actor, timestamp, note)
after which `worker_stopped_at_us` may be set by an authorized path. Who may
assert it is **OPEN DECISION Q11**.

## 10. Transcript revision contracts

The canonical structured transcript is a revision's ordered segments and
`word_data_json`, preserving start/end, text, speaker and supported
confidence/probability fields. Machine output is immutable. Speaker
rename/merge and structured edits create a child revision with parent ID.
Revision selection is explicit (§3.3). Search and MCP segment hashes are
revision-aware. TXT and SRT are renderings with versioned generator metadata;
imported manual TXT is never silently replaced.

**Text-only revisions** (`origin IN ('text_only_manual','text_only_import')`,
`has_timing=0`): stored as `transcript_revisions.text_body` verbatim — exact
characters, exact newlines, UTF-8, no synthesized speaker prefixes, no invented
timings; **zero** `segments` rows, no `speakers` rows, `word_data_json` never
fabricated; TXT export is the `text_body` byte-for-byte.

### 10.1 Two different situations, not one

The old text conflated them and used the first to justify a behavior change in
the second:

**(a) Genuinely TXT-only job** — imported or created with no timed revision ever.
`timed_revision_id IS NULL` forever. `GET /api/words/{id}` returns today's
`404 "Word data not found"`; `GET /api/preview|download/{id}/srt` returns
`404 "No srt file for this job"`; timestamped MCP retrieval reports the
transcript as unaligned. This **is** today's behavior for such jobs and the
contract keeps it.

**(b) Timed job receiving a plaintext edit** — `POST /api/transcript/{id}` on a
job whose timed revision exists. Today the route rewrites the TXT file only, and
word JSON and SRT remain fully retrievable afterwards (`app.py` manual-save
handler). The contract **preserves that** via the split authority of §3.6:

| Operation | Serves | After a plaintext save on a timed job |
|---|---|---|
| TXT preview/download | `current_revision_id` (`text_only_manual` child) | **new** edited text |
| words / JSON / SRT / MCP timings | `timed_revision_id` (unchanged parent) | **unchanged parent**, still served |
| speaker rename/merge | operate on the **timed** revision, creating its child | unchanged behavior |
| MCP segment hashes | computed from `timed_revision_id` | unchanged |

So a plaintext save changes what TXT says and changes nothing about timed data
availability. No 404 is introduced. This is *not* an approval of the semantics:
the served timings belong to the structured source revision and are **not** an
alignment of the edited plaintext, and the UI must say so.

**No revision identifier exists in today's words payload.** The characterized
`/api/words/{id}` fixture (`tests/fixtures/sqlite_contracts/api/words-response.json`)
contains words only — there is no `revision_id` field, and this document does not
claim one exists. Divergence between the two authorities is therefore **not**
detectable from that response today. Two separate things are recorded here:

- *Current behavior, characterized:* the payload is unchanged, and the migration
  preserves it (§17 W3).
- *Proposed additive change, not implemented and not assumed:* adding a
  `revision_id` (and/or an `authority` marker) to the words response is an API
  change requiring its own approval before any task in this plan ships it. It is
  additive, so old clients keep working, but it still needs sign-off together with
  **Q2**; no route may be modified in this task to make any test pass.

Treating the plaintext edit as authoritative for timings, generating SRT from
unaligned text, or collapsing `timed_revision_id` onto the text-only revision are
all **explicitly unapproved** and blocked on **Q2**. If an operator later approves
a different policy, the change must land as an announced API change, not as a
side effect of the migration.

Manual save never mutates a timed revision's rows and never overwrites a
published SRT: it creates a text-only child and renders a new TXT generation
(§5.1).

## 11. Dictionary scope

Scope is two explicit columns, not a sentinel string inside a composite key:

- `scope_kind IN ('global','group')`, `group_id NULL` for global;
  `CHK((scope_kind='global')=(group_id IS NULL))` makes a global row with a
  group — or a group row without one — a constraint error.
- Uniqueness uses partial indexes so global rows are actually unique (SQLite
  treats `NULL`s in a composite `UNIQUE` as distinct, which is why a single
  nullable composite key could not work):

```sql
CREATE UNIQUE INDEX ux_dict_global ON dictionary_entries(source_key)
  WHERE scope_kind = 'global';
CREATE UNIQUE INDEX ux_dict_group ON dictionary_entries(group_id, source_key)
  WHERE scope_kind = 'group';
```

Precedence stays group-over-global; `ordinal` gives a stable order; import
preserves source JSON in provenance. Deleting a group is RESTRICTed while
dictionary rows exist for it.

## 12. Legacy importer

`storage/legacy_import.py` (task 03):

```python
def inspect_legacy(source: LegacySource, roots: RootMappings) -> ImportReport: ...
def import_legacy(source: LegacySource, repository: Repository,
                  roots: RootMappings, *, dry_run: bool = True,
                  resume: bool = True) -> ImportReport: ...
```

Normalized records are `LegacyJobRecord`, `LegacyRunRecord`,
`LegacyTranscriptCandidate`, `LegacyDictionaryRecord`, `LegacyArtifactRecord`,
`LegacyIssue` (shapes in `records.md`). They retain public ID, original
timestamps/strings, normalized path mapping, recognized fields and raw source
hash. Report schema version 1 carries counts (seen/imported/skipped/conflict/
error), source references, issue code/severity/message, conflicting values,
proposed action, and per-record status.

Dry-run is the default and read-only. Import is idempotent on root+path+hash and
checkpoints after each record. A changed hash produces a `source_changed` issue
and a new reconciliation decision instead of an overwrite. Valid records import
even when siblings are malformed. Reported: duplicate IDs, index/per-job
metadata conflicts, differing transcript artifacts, unknown fields, orphan jobs,
malformed JSON, missing/unreadable files, duplicate audio candidates, unmappable
paths. Do not guess canonical human edits, fabricate times, deduplicate
recordings, or discard unknown metadata. Conflicts affecting identity, status,
authoritative text or path require operator resolution.

Every imported run row is written with `provenance='legacy_import'`. Imported runs
carry no live process, so they are **not** assigned a `worker_stopped_at_us` and
must not be: §3.7 classifies `legacy_import` as "cannot still write", which is how
a 2019 job stays deletable without anyone asserting an unknown historical worker
is stopped. A numeric PID appearing in legacy metadata is retained as source
metadata only and is never used as liveness evidence. The importer does not call
`finalize_success` and does not act as a worker adapter — that is task 05.

> **Amendment (approved 2026-12-22, task 04).** The per-record atomic write is
> the declared command `Repository.import_legacy_record(...)` (decision B(i)):
> one normalized `LegacyJobRecord` — its runs, transcript candidates (with
> caller-allocated revision ids), artifact rows, `legacy_imports` upsert and
> `import_checkpoints` row — commits in a single `BEGIN IMMEDIATE`. The importer
> (task 07) owns mapping policy, allocates run and revision ids per
> `records.md` §2b, and calls this once per record; a replay of the same
> `(import_id, cursor)` with a done checkpoint is an idempotent no-op, and a
> colliding `public_id` raises `Conflict{code:'duplicate_public_id'}`.

## 13. Fixtures, characterization tests, and what they do not prove

`tests/fixtures/sqlite_contracts/` holds synthetic examples only — never
interview data. Two kinds, kept distinct:

- `legacy/` — raw legacy input shapes (`jobs-index.json`, `job.json`,
  `words.json`) including fields (`legacy_unknown`, `fixture_unknown_field`) that
  must be preserved in provenance but are **not** expected in public responses.
- `api/` — the documented public response contract (`job.json`,
  `words-response.json`, `words-after-rename.json`, `words-after-merge.json`,
  `speaker-rename-response.json`, `speaker-merge-response.json`,
  `error-responses.json`).

`tests/test_sqlite_contracts.py` labels every test with its scope:

- `SYNTHETIC FIXTURE SHAPE` — fixture files agree with each other; proves
  nothing about the app.
- `ROUTE CHARACTERIZATION` — drives real routes through
  `fastapi.testclient.TestClient` against a `tmp_path` storage root
  (`app.BASE_DIR`/`OUTPUT_DIR`/`JOBS_INDEX_PATH` redirected **before** lifespan
  startup, so no real jobs index is read or rewritten; no inference, no model, no
  live data) and compares to the `api/` fixtures. Drift fails a test: this was
  verified by mutating `0.125001` → `0.125002` in a fixture and observing two
  failures, then reverting.

Covered: job detail, words retrieval, manual save (TXT changes **and** words/SRT
are re-fetched afterwards and compared to their pre-save responses, pinning the
§10.1 requirement), speaker rename, speaker merge, preview/download resolution,
and recorded 400/404 error bodies.

**Not covered here, and not claimed:** SQLite migration correctness, crash
safety, fault injection, transactional invariants, filesystem durability,
NFS/SMB locking, disk-full, backup/restore, or any deployment regression. Those
belong to tasks 02–04 and 11 and require the SQLite implementation to exist.

## 14. Ownership / dependency plan

> **Superseded (historical review only).** This table is retained for historical
> review at its original numbering; it is SUPERSEDED as the current ownership
> authority by `docs/sqlite/ownership-matrix.md` because its row numbers do not
> match the branch/PR numbering (notably its "03 — importer" and "07 — exports"
> rows: actual task 03 is artifact storage, task 07 is the importer, exports belong to task 10).

| Task | Proposed ownership and dependency |
|---|---|
| 02 — schema/repository | `storage/database.py`, `schema.py`, `repository.py`, typed records, constraint tests (composite FKs of §3.1), **`finalize_success`** (§3.5), **`commit_edit_revision`/`select_revision`/`attach_artifacts`** (§3.4a–c), **`create_run`/`claim_worker`/`authorize_deletion` with the §3.7 predicate**, `resolve_artifact` (§5.5), `mark_worker_stopped`. Depends on this review. |
| 03 — importer | `storage/legacy_import.py`, normalized records/report schema, `provenance='legacy_import'` run rows. Importer only: no worker adapter, no `finalize_success`. Depends on 02. |
| 04 — media roots/files | `storage/paths.py`, `files.py`, **`ArtifactService.prepare`** (filesystem only, no commit), no-clobber publication, cleanup (§4.2/§5.2). Supplies the bytes that publication and the §3.4c repair commit then reference; it drives **no** repository command of its own. Depends on 02. |
| 05 — jobs/queue | `services/jobs.py`, transitions (§9), **runtime worker adapter**, cancellation reaping, startup recovery, `claim_worker`, deletion tickets, one-process guard (§3.7 enforcement). Depends on 02, 04. |
| 06 — transcript revisions | `services/transcripts.py`, structured + text-only revisions, speakers, preconditions and the three commands (§3.4). Depends on 02, 04. |
| 07 — exports | `services/exports.py`: `render` → `PreparedArtifact`s, `prepare_exports` (write-free) and `repair_exports` (§5.5). Depends on 04, 06 (and 05 for run context). |
| 08 — groups/dictionaries | `services/catalog.py`, group lifecycle, dictionary scopes (§11). Depends on 02. |
| 09 — browser/API parity | Adapt route handlers to `resolve_artifact`/`prepare_exports`/`repair_exports`, and to `select_revision` for historical selection; keep the `api/` fixtures green. Depends on 05–08. |
| 10 — MCP parity | Proxy stays HTTP-only; validate listing/search/retrieval parity and text-only/MCP timing behavior (§10.1). Depends on 09. |
| 11 — operations | Backup/restore, integrity/FK checks, report-only reconciliation, retention execution (Q9), lock/read-only/full-disk drills, rollback runbook. Depends on 02–10. |
| 12 — validation/cutover | Dry-run on synthetic then operator-approved data, import reports, parity, cutover. Depends on all, plus separate operator approval. |

## 15. Unresolved questions (operator/product decisions, not silently settled)

1. Which legacy TXT/JSON/SRT is the user's intended current transcript when they
   disagree? The importer preserves and reports all; policy is needed before
   setting a current revision.
2. **(Q2)** Should manual text-only edits keep using `/api/transcript/{id}` after
   cutover, or should the UI move to a structured revision editor first? §10.1
   keeps current capability (TXT changes, timed data still served) but does **not**
   endorse interpreting an edited plaintext as aligned with preserved timings.
   Any change to that policy is blocked on this decision and must be announced.
3. Supported maximum audio size and retention/backup period? Affects staging,
   artifact limits, and job-event retention.
4. Which external storage roots and mappings exist in deployment? Source
   inspection confirms env-configurable roots only.
5. **(Q5)** Approved queued-job restart policy (restore / pause / operator
   action)? Until decided, running jobs become `interrupted`, queued work is
   reported, and §9.2 enqueue failure leaves a durable reportable job.
6. Who resolves same-name uploads and index/per-job conflicts during import? No
   heuristic may silently merge records.
7. No tested production backup/restore procedure exists; cutover is blocked until
   task 11 validates a consistent DB + media/export snapshot and restore.
8. WAL must be validated on the real local filesystem; NFS/SMB DB placement stays
   unsupported. Windows-safe publication and locking need CI/operator validation.
9. **(Q9)** Retention policy for superseded artifact generations: how many, per
   job or global, and who authorizes deletion. Until decided, §5.4 retains them
   and promotion authorizes nothing — they are history, not garbage. Blocks
   task 11's retention job and any UI that offers "delete old exports".
10. Does deleting a recording have a UI surface, or is it operator-only? §4.4
    defines the protocol; exposure is undecided.
11. **(Q11)** What operator action clears `cleanup_blocked` when worker liveness
    cannot be proven (§9.5)? Needs an auditable assertion path; blocks task 05's
    recovery path and task 11's drills.

Downstream status, stated precisely. **Historical numbering.** The dependency
sentence below uses §14's pre-reconciliation task numbers and is retained as
review history; for current ownership and dependencies read
`docs/sqlite/ownership-matrix.md` §5 and the canonical task list above in task
01's brief. This document defines the interfaces tasks
02–10 are meant to build against; it does **not** validate any of them, and
"unblocked" here means only "may begin against a declared contract", not "will
work". 02 can start once this revision is reviewed (the §3.7 predicate, the three
§3.4 commands and the §9.4 claim/confirmation rules are its dependency). 04
depends on 02; 05 on 02+04; 06 on 02+04; 03 on 02; 07 on 04+06; 08 on 02; 09 on
05–08; 10 on 09. 11 (operations: retention, recovery drills, backup/restore) needs
02–10 **plus Q9 and Q11** — with Q11 unresolved its recovery path cannot clear a
liveness-unproven run. 12 (cutover) is additionally blocked on Q1, Q6, Q7 and
operator approval. Q2 blocks only the *policy change* in §10.1, not the migration.

## 16. Cutover and rollback boundary

Before SQLite-only writes, rollback is code/config restoration with untouched
legacy files. After SQLite becomes authoritative, code rollback alone is unsafe:
new jobs/revisions are absent from JSON. Cutover requires a consistent backup,
quiesced writes, a final non-destructive import, zero unresolved blocking
conflicts, FK/integrity and file-reference validation, API/MCP smoke tests, an
explicit operator authority switch, and a retained legacy snapshot. Rollback
after new SQLite writes requires an implemented export/reconciliation of those
changes or restoration of the whole consistent snapshot; zero-loss rollback is
not promised without that mechanism.

## 17. Design walkthroughs (checks, not fault-injection evidence)

Each walkthrough traces the shipped wording. They are **design reviews of the
written contract**, executed against synthetic fixtures and temporary roots; they
are not fault-injection results and prove no crash safety, durability, or
migration correctness. Fault injection belongs to tasks 02–04/11 once code exists.

**W1 — First successful transcription.** Pre-state: job `building_outputs`, run
open (`ended_at_us NULL`), no revision, no artifacts, TXT/SRT/words/JSON all 404.
Filesystem: worker renders TXT/SRT/JSON; `ArtifactService.prepare` allocates three
`artifact_id`s, writes to `<root>/staging/<id>.tmp` with `O_EXCL`, `fsync`s,
no-clobber moves to
`<root>/jobs/<public_id>/<revision_id>/<kind>-<artifact_id>.<ext>`, hashes.
Transaction owner: `Repository.finalize_success` (§3.5). Committed post-state: one
revision (`origin='machine'`), segments+speakers, three `artifacts` rows
`published` with `generation=1`, run `complete`+`ended_at_us`, job `complete`,
`current_revision_id = current_run_id's revision = timed_revision_id`,
`row_version+1`, `run_completed` event. Failure: any rollback leaves the job in
`building_outputs`, run open, no rows → the same call is retryable; files remain
as reported orphans. **Acceptance check: a legal path from `building_outputs` to
`complete` exists and the old circular prerequisite is gone.**

**W2 — Stale concurrent edit.** A and B both read current `R1`. A commits
`R2` (`commit_edit_revision`, §3.4a step 6 sets the pointer, `row_version+1`).
B's transaction compares `expected_current_revision_id=R1` against `R2` →
`Conflict{stale_revision, current:R2}`; B's rows roll back; B's prepared files are
orphans reported by §4.6. Post-state: exactly one new revision. B's retry against
`R2` is a normal `commit_edit_revision`, not a reselection.

**W3 — Plaintext save on a timed transcript, then words/SRT.** Pre-state:
`current_revision_id = timed_revision_id = R1` (`has_timing=1`). Save: prepare a
new TXT, `commit_edit_revision` (§3.4a) with `draft.origin='text_only_manual'`,
`has_timing=0` → `current_revision_id=R2`, **`timed_revision_id` stays `R1`**
(§3.6 rule 3). Committed post-state: TXT preview/download serve `R2`'s
`text_body`; `/api/words`, `/json`, `/srt` resolve `R1` by §5.5 and return the
**same payload as before the save** — asserted by the extended characterization
test, which compares the recorded fixture body field-for-field and therefore also
confirms that no `revision_id` field appears. No invention of alignment: `R1`'s
timings are the structured source's. Failure: if the commit fails,
`current_revision_id` is still `R1` and the newly written TXT generation is an
orphan — never served, never overwriting the old TXT. `jobs.status` is unchanged
by this walkthrough either way (§3.4d).

**W4 — Crash during queued cancellation.** Pre-state: job+run `queued`,
`worker_pid NULL`, `cancel_requested` set (operator cancelled before pickup).
Crash before commit → durable state still `cancel_requested`, still queued, no
worker ever existed. Startup (§9.3 row 2) determines "no process to reap" and
commits `canceled` with `ended_at_us`+`worker_stopped_at_us`; deletion is then
authorized. If instead the queue picks it up after the restart policy re-enqueues
it (Q5), the cancel flag is honored before launch. **Never** leaves the job
stranded in `cancel_requested` and never deletes without the gate.

**W5 — Crash during active cancellation with a surviving worker.** Pre-state:
run `transcribing`, `worker_pid=4242` alive, cancel requested. The reaper
terminates the process group, `waitpid`s, probes the recorded set. Crash mid-reap
→ durable state `cancel_requested`, `worker_stopped_at_us NULL`. Startup sees an
alive PID (or cannot prove death) → reaps and commits `interrupted`, or, if
liveness is undeterminable, commits `interrupted` with `worker_stopped_at_us
NULL` and `409 worker_unconfirmed` on deletion (§9.5). Deletion is refused in
every branch until a confirmation exists, so nothing can unlink files a surviving
child might recreate.

**W6 — Partial artifact publication or failed DB commit.** Pre-state: `R1`
selected with published TXT/SRT. An edit publishes a new SRT+JSON generation; the
third move fails, or the commit fails. Durable post-state: `R1` and its
artifacts untouched and still selected; the new files exist at unique paths with
**no rows**. No metadata points at new bytes (§5.3), no `delete_pending` was set,
and the orphans are report-only (§5.4 category 3).

**W7 — Selecting an older revision whose exports need regeneration.** Pre-state:
`R1` (timed, published TXT/SRT/JSON), `R2` (text-only edit), `R3` current
(`current_revision_id=R3`, `timed_revision_id=R1`), `R1`'s SRT row `missing`
after an operator-side loss. This is a **selection**, so the caller captured
`expected_current_revision_id=R3` and `expected_version=<value read for this
action>` when it read the job for the user, and never re-reads them afterwards.
Then: `ExportService.prepare_exports(public_id, R1, role='timed',
kinds=('subtitle_srt',))` renders SRT from `R1`'s immutable segments (no audio
needed) and `ArtifactService.prepare`s a new unique path — **it writes no row and
no pointer** — and finally **one** `Repository.select_revision` (§3.4b) with
`revision_id=R1`, the caller's two expectations, and
`prepared_artifacts=(srt,)`. Committed post-state: `current_revision_id=R1`,
`timed_revision_id=R1` (has_timing=1), new `artifacts` row `published` at
`generation=max+1`, `row_version+1`, `select` event; `jobs.status` untouched. If
nothing had been missing, `prepare_exports` returns an empty `prepared` tuple and
the *same* single call still moves the pointer — the pointer effect comes from the
command the caller chose, never from whether a file happened to be absent. If
retained rows still existed, `resolve_artifact` would have returned the highest
`generation` deterministically (§5.5 ordering), so regeneration only happens for
genuinely absent files. Concurrent writer → `Conflict{stale_revision}` or
`Conflict{stale_job}` against the caller's own expectations, and the new
generation stays an orphan; nothing half-selected.

**W8 — Cross-attempt unresolved worker (the sequence finding 1 described).**
Pre-state: job with `current_run_id=run1`; `run1.status='interrupted'`,
`run1.ended_at_us` set, `run1.worker_pid=4242`, `run1.worker_stopped_at_us` NULL
(recovery could not prove the writer died); `run1.provenance='runtime'`.
Filesystem: no action in this walkthrough — the danger *is* inaction. Attempt 1:
`create_run` (§3.7 point 1) evaluates `may_still_write(:job)` → true →
`Conflict{code:'worker_unconfirmed', detail:('run1',)}` (a database-only
predicate cannot raise `worker_still_running`, §records 6.2); no Run 2 row
exists, so the "newer confirmed run hides an older unresolved one" state is
unreachable through the retry path at all. Attempt 2 (the state the review asked
about, constructed directly in a test rather than by the API): suppose `run2` is
inserted and completed with `run2.worker_stopped_at_us` set — Run 2's confirmation
touches only its own row, so `run1.worker_stopped_at_us` stays NULL and
`may_still_write(:job)` is still true. Attempt 3: `authorize_deletion`
(§4.2 step 1) evaluates the same predicate over **all** runs inside its
`BEGIN IMMEDIATE` → `409 {code:'worker_unconfirmed'}`, even though the latest
attempt is clean and complete. Attempt 4: the worker claim (§9.4) refuses to hand
out the GPU slot while `run1` is in the global unresolved set, so the
single-GPU-worker guarantee is not violated by the terminal-but-unresolved row.
Resolution: reap/probe `4242` → `mark_worker_stopped(run1)` → `worker_stopped_at_us`
set → retry and deletion both succeed on the next call. **Acceptance check:
creating or completing a newer run neither clears nor hides Run 1's block, because
no code path ever writes another run's `worker_stopped_at_us`.** Task 02's
implementation-stage test asserts exactly attempts 1–4, as listed in §3.7.

**W9 — Split-pointer timed-export repair (finding 2A).** Pre-state: a plaintext
save already happened, so `current_revision_id=R2` (`text_only_manual`) and
`timed_revision_id=R1` (`has_timing=1`). `R1`'s SRT row is `missing`.
`ExportService.repair_exports(…, revision_id=R1, role='timed',
kinds=('subtitle_srt',))` renders and prepares the SRT (write-free), then calls
`Repository.attach_artifacts` (§3.4c) **once** with `role='timed'`,
`revision_id=R1`, `expected_revision_id=R1`,
`expected_version=<observed value>`. It never calls `select_revision`, so this
case and W7 differ by the command chosen, not by their arguments — the same
`(public_id, R1, role, kinds)` tuple appears in both, and only the caller's choice
decides whether a pointer moves. Committed post-state: a new `published` SRT row
for `R1` at `generation=max+1`; **`current_revision_id` is still `R2`**,
`timed_revision_id` is still `R1`, no revision row was created,
`jobs.status` unchanged, `artifact_repair` event, `row_version+1`. Counter-check
that used to be wrong: passing `expected_current_revision_id=R1` (the old prose)
would compare against `R2` and fail — the repair is gated on the **role's own
pointer**, so this case now succeeds. Negative case: if `timed_revision_id` had
moved to `R4` while the SRT was rendering, `attach_artifacts` returns
`Conflict{code:'stale_revision', current:'R4'}` and the rendered SRT stays an
orphan (§5.3) — never attached to a revision that is no longer timed-authoritative.

**W10 — Concurrent pointer change during export preparation (finding 2,
third acceptance walkthrough).** Pre-state as W9. `repair_exports` spends time
rendering `R1`'s SRT; meanwhile an editor commits `commit_edit_revision` producing
`R5`, moving `current_revision_id` to `R5` and `row_version+1`. The repair's
`attach_artifacts` then fails on `expected_version` →
`Conflict{code:'stale_job', current:<new row_version>}`, or, if the relevant
timed pointer itself moved, on `expected_revision_id` →
`Conflict{code:'stale_revision'}`. Committed post-state: nothing of the repair
landed; the prepared SRT file exists at its unique, immutable path with no
`artifacts` row → unreferenced orphan, report-only (§5.4 category 3), never
`delete_pending`. The caller may re-render and retry; the orphan is not reused,
so a retry cannot publish bytes rendered against a superseded pointer. No partial
selection and no partial attachment is possible: preparation is outside the
transaction and a single repository call is the only writer.

### 17.1 What these checks do not establish

No process was killed, no disk filled, no filesystem fault injected, no SQLite
database created; `finalize_success`, `commit_edit_revision`, `select_revision` and
`attach_artifacts` are declared only. Crash
safety, migration correctness, filesystem durability, backup/restore and
deployment regression-freedom remain **unvalidated** and are explicitly out of
this task's claims.

Three evidence categories are kept separate and none of them substitutes for
another:

1. **`DECLARATION VALIDATION`** — `tests/test_sqlite_record_declarations.py`
   materializes every `python` block of `records.md` as one module, resolves each
   annotation on the records **and** on the domain errors, constructs every record
   from its required fields, and constructs every domain error through the §6
   scheme (asserting `code`, `message`, subtype details, defaults and `str()`). It
   proves the declarations are materializable and that the shared errors expose
   what they declare; it proves nothing about a repository that does not exist yet.
2. **`ROUTE CHARACTERIZATION`** — `tests/test_sqlite_contracts.py` records what
   the *current* app returns. It is not a test of the future SQLite routes.
3. **`SYNTHETIC FIXTURE SHAPE`** — hand-authored JSON whose only claim is that it
   parses into the shapes above.

The worker-safety sequences (W8 and §3.7) are required *implementation-stage*
tests for tasks 02/05. Task 01 states the requirement; it does not simulate it.
