# SQLite persistence contracts

Status: **revised after contract review; proposed for implementation.** This is
the task-01 design authority for downstream work. Nothing in this document is
implemented: no repository, no schema, no migration, no rewritten route exists
at this head. Where a rule below would change user-visible product policy, it is
marked **OPEN DECISION** instead of being silently chosen.

Sections 4 (deletion), 5 (publication) and 3 (ownership/concurrency) were added
or substantially rewritten in this revision to close review findings 1–3.
Section 6 and `docs/sqlite/records.md` close finding 4. Section 13 and
`tests/test_sqlite_contracts.py` close finding 5.

## 1. Authority and compatibility decisions

- SQLite is the sole durable authority after the explicit operator-controlled
  cutover. Before cutover, the JSON implementation remains authoritative. Never
  dual-write JSON and SQLite indefinitely.
- Public job IDs remain unchanged. Internal group, recording, run, revision,
  speaker, and artifact IDs use UUIDs. A recording may be referenced by several
  jobs/runs; do not deduplicate or delete it automatically.
- Jobs retain one assigned group and one recording. A job may have multiple
  attempts/runs. The latest accepted run is not automatically successful; the
  job's `current_run_id` and `current_revision_id` are explicit, independent
  pointers (§3).
- Machine transcript revisions are immutable. Structured editor changes make
  child revisions. Text-only edits remain text-only and unaligned; they are not
  merged with word JSON by guesswork. Generated TXT/SRT are artifacts of an
  explicitly selected revision.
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
| `jobs` | `public_id TEXT PK`, `recording_id TEXT NULL FK recordings(id) ON DELETE RESTRICT`, `group_id TEXT NULL FK groups(id) ON DELETE RESTRICT`, `status TEXT NOT NULL CHK(status IN ('queued','transcribing','diarizing','merging','building_outputs','complete','failed','interrupted','canceled','cancel_requested'))`, `filename`, `language_code`, `language_probability`, `num_speakers`, `created_at_us NOT NULL`, `completed_at_us`, `error_code`, `error_summary`, `settings_json TEXT NOT NULL`, `settings_schema_version INTEGER NOT NULL`, `row_version INTEGER NOT NULL DEFAULT 0`, `deletion_state TEXT NULL CHK(deletion_state IS NULL OR deletion_state='cleanup_pending')`, `current_run_id TEXT NULL`, `current_revision_id TEXT NULL`. `FK (current_run_id, public_id) -> runs(id, job_id) DEF`; `FK (current_revision_id, public_id) -> transcript_revisions(id, job_id) DEF`. Indexes `(created_at_us,public_id)` and `(group_id,created_at_us,public_id)`. |
| `runs` | `id TEXT PK`, `job_id TEXT NOT NULL FK jobs(public_id) ON DELETE RESTRICT`, `attempt INTEGER NOT NULL CHK(attempt>0)`, `status TEXT NOT NULL`, `stage TEXT`, `requested_settings_json`, `settings_schema_version`, `model_snapshot_json`, `model_source`, `model_revision`, `requested_compute_json`, `observed_compute_json`, `started_at_us`, `ended_at_us`, `error_code`, `error_summary`. `UQ(job_id,attempt)`, `UQ(id,job_id)`. A failed run is retained. Partial unique index `ux_runs_one_open ON runs(job_id) WHERE ended_at_us IS NULL` — at most one open attempt per job. Index `(job_id,started_at_us)`. |
| `transcript_revisions` | `id TEXT PK`, `job_id TEXT NOT NULL FK jobs(public_id) ON DELETE RESTRICT`, `run_id TEXT NOT NULL`, `parent_revision_id TEXT NULL`, `origin TEXT NOT NULL CHK(origin IN ('machine','structured_edit','text_only_manual','text_only_import','legacy_unknown'))`, `created_at_us NOT NULL`, `language_code`, `duration_s`, `has_timing INTEGER NOT NULL CHK(has_timing IN (0,1))`, `text_body TEXT NULL`, `source_provenance_json`, `unknown_fields_json`, `num_speakers`. `UQ(id,job_id)`, `UQ(id,run_id)`, `FK (run_id,job_id) -> runs(id,job_id) DEF`, `FK (parent_revision_id,job_id) -> transcript_revisions(id,job_id) DEF`, `CHK(has_timing=1 OR text_body IS NOT NULL)` (text-only carries exact text), `CHK(has_timing=0 OR text_body IS NULL)` (timed revisions derive text from segments). |
| `segments` | `revision_id TEXT NOT NULL FK transcript_revisions(id) ON DELETE RESTRICT`, `ordinal INTEGER NOT NULL CHK(ordinal>=0)`, `start_s REAL NULL`, `end_s REAL NULL`, `speaker_id TEXT NULL`, `text TEXT NOT NULL`, `word_data_json TEXT NULL`, `PK(revision_id,ordinal)`, `CHK((start_s IS NULL AND end_s IS NULL) OR (start_s IS NOT NULL AND end_s IS NOT NULL AND end_s>=start_s))`, `FK (revision_id,speaker_id) -> speakers(revision_id,id) DEF`. Index `(revision_id,start_s,ordinal)`. Retain legacy word timing/probability in `word_data_json`; no row-per-word unless measured queries justify it. |
| `speakers` | `id TEXT PK`, `revision_id TEXT NOT NULL FK transcript_revisions(id) ON DELETE RESTRICT`, `ordinal INTEGER NOT NULL CHK(ordinal>=0)`, `label TEXT NOT NULL`, `UQ(revision_id,label)`, `UQ(revision_id,ordinal)`, `UQ(revision_id,id)`. Speaker identity is revision-local. |
| `artifacts` | `id TEXT PK`, `job_id TEXT NOT NULL`, `run_id TEXT NOT NULL`, `revision_id TEXT NULL`, `kind TEXT NOT NULL CHK(kind IN ('audio_conversion','transcript_txt','subtitle_srt','transcript_json','other'))`, `root_id TEXT NOT NULL FK storage_roots(id) ON DELETE RESTRICT`, `relative_path TEXT NOT NULL`, `media_type`, `size_bytes`, `sha256`, `generation INTEGER NOT NULL CHK(generation>0)`, `state TEXT NOT NULL CHK(state IN ('staged','published','delete_pending','deleted','missing'))`, `created_at_us NOT NULL`, `published_at_us`, `deleted_at_us`. `UQ(root_id,relative_path)`, `UQ(job_id,revision_id,kind,generation)`, `FK (run_id,job_id) -> runs(id,job_id) DEF`, `FK (revision_id,run_id) -> transcript_revisions(id,run_id) DEF`, `CHK(revision_id IS NOT NULL OR kind='audio_conversion')`. Indexes `(job_id,kind,generation)` and `(revision_id,kind)`. |
| `dictionary_entries` | `id TEXT PK`, `scope_kind TEXT NOT NULL CHK(scope_kind IN ('global','group'))`, `group_id TEXT NULL FK groups(id) ON DELETE RESTRICT`, `source_key TEXT NOT NULL`, `replacement TEXT NOT NULL`, `ordinal INTEGER NOT NULL`, `created_at_us`, `updated_at_us`, `CHK((scope_kind='global')=(group_id IS NULL))`. Uniqueness is defined by two partial indexes (§11) — not by a nullable composite key. |
| `job_events` | `id INTEGER PK AUTOINCREMENT`, `job_id TEXT NOT NULL FK jobs(public_id) ON DELETE CASCADE`, `run_id TEXT NULL`, `at_us`, `kind`, `stage`, `message`, `details_json`. Index `(job_id,at_us,id)`. Persist transitions/errors, not each poll or worker log line. Retention is configurable and bounded. |
| `deletion_log` | `id INTEGER PK AUTOINCREMENT`, `entity_kind TEXT NOT NULL CHK(entity_kind IN ('job','recording','group'))`, `entity_id TEXT NOT NULL`, `request_at_us NOT NULL`, `completed_at_us`, `state TEXT NOT NULL CHK(state IN ('pending','complete','abandoned'))`, `detail_json`. **No foreign key, deliberately**: the log must outlive the row it describes. Audit/completion evidence for §4. |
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
| `runs`/`transcript_revisions` (current pointers) | `jobs.current_*` | **NO ACTION, DEFERRABLE** | Deliberately *not* `SET NULL`: `SET NULL` on a composite FK would try to null `public_id` too. Pointers are cleared explicitly in the deletion transaction (§4.3), and deferral makes insert ordering legal. |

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
| At most one open attempt per job | SQL: partial unique index `ux_runs_one_open` |
| Segment ordinals are contiguous from 0 in a timed revision | Repository validation (gap check on insert batch) |
| Timed revision ⇒ every segment has `start_s`/`end_s`; text-only ⇒ no segments and `text_body` set | SQL `CHK` on `transcript_revisions` + repository validation on segment batch |
| `jobs.row_version` increases on every mutation | Repository increments; preconditions compare |
| A `delete_pending`/`cleanup_pending` row accepts no new children | Repository validation: every insert checks `jobs.deletion_state IS NULL` and `recordings.state='active'` |

Only two rules need application code because SQLite cannot express them:
parent ordering/acyclicity and ordinal contiguity. Everything about *ownership*
is a real constraint, so an out-of-job foreign key is rejected by SQLite, not by
a hopeful assertion.

### 3.2 Parent revisions and cross-run history

A parent revision MAY belong to a different run of the same job, and MUST NOT
belong to a different job. Rationale: a user can open an older successful
transcript and edit it while a newer attempt exists; the edit is a legitimate
child of that older revision. Provenance requirements for such a child:
`source_provenance_json` records `parent_revision_id`, `parent_run_id`, and the
`selected_at_us` of the base. Cross-job parents are rejected by the composite
FK, not by convention.

### 3.3 `current_run_id` vs `current_revision_id`

- `current_run_id` = the most recent attempt, successful or not. It may point at
  a failed/interrupted run; that is honest history, not an error state.
- `current_revision_id` = the explicitly selected transcript. It must belong to
  some run of the same job, but it does **not** have to belong to
  `current_run_id`. A failed newer attempt therefore never steals the selection:
  the last successful revision from an older run stays current until an operator
  or pipeline promotes something else.
- `current_revision_id` may be `NULL` (job accepted, nothing transcribed yet).
  Setting it to non-`NULL` requires the target revision's run to be terminal.
- The pointer changes only through promotion (§5 P3) or deletion (§4). There is
  no "latest wins" default.

### 3.4 Preconditions and stale edits

Every mutating method takes an explicit precondition; there is no implicit
read-modify-write. The revision precondition is three-state, using a module
sentinel so the two cases are distinguishable:

| Caller intent | Value | Behavior on mismatch |
|---|---|---|
| "I do not care what is current" | precondition **omitted** (`UNSET` sentinel) | promotion always proceeds; recorded in `job_event` as `unconditional_promote` |
| "I assert nothing is selected yet" | `expected_current_revision_id=None` | if any revision is current → `Conflict{code:'unexpected_current_revision'}` |
| "I assert revision X is current" | `expected_current_revision_id='X'` | if current is `Y` or `NULL` → `Conflict{code:'stale_revision', current: Y}` |

`None` and "omitted" are different Python values (`UNSET` is a distinct
sentinel object), so an editor that believe it starts from a blank transcript
cannot silently overwrite an existing selection.

**Conflict behavior (chosen):** the losing writer's child revision is **not
retained**. Compare-pointer, insert-revision, insert-segments, insert-artifacts
and pointer-update happen in one `BEGIN IMMEDIATE` transaction; on mismatch the
transaction rolls back, so no orphan draft history leaks into the revision list
and the caller retries against the new current. Rejected alternative: retaining
the conflicting child would require a selection UI and would make "current"
ambiguous for downstream exports.

Transaction content (all within one short `BEGIN IMMEDIATE`):

1. load `jobs` row, check `deletion_state IS NULL`;
2. compare `expected_current_revision_id` against `current_revision_id`;
3. validate parent ownership/ordering and `row_version`;
4. insert revision, segments, speakers;
5. insert artifact rows for the newly rendered generation (bytes already durable
   per §5 P1–P2 — no I/O here);
6. update `current_revision_id`, `row_version`, `num_speakers`;
7. append `job_event`;
8. commit.

Consequence: two edits based on the same current revision cannot both become
current — the second sees the first's pointer and receives `Conflict`.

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
  `current_revision_id`;
- every `artifacts` row with `root_id`, `relative_path`, `kind`, `generation`,
  `state` (`delete_pending` → `deleted`), `deleted_at_us`;
- every `runs`/`transcript_revisions`/`segments`/`speakers` row (needed so the
  completion step can remove them in order and so a report can name them);
- one `deletion_log` row (`state='pending'`, `detail_json` carrying per-file
  errors and the operator request).

`recordings` are **not** touched: a recording is shared media (§4.4).

### 4.2 Job deletion ordering

1. **Authorize.** `DELETE /api/jobs/{id}`. Rejected with `409 {code:'job_active'}`
   unless `status` is terminal (`complete|failed|interrupted|canceled`) — see
   §4.3 for active jobs. A tombstoned job returns the same ticket (idempotent),
   not 404/409.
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

Deleting a running job is refused, not raced. The only path is:

1. `POST /api/jobs/{id}/cancel` → status `cancel_requested` (a request, not a
   completion);
2. the worker path reaps its child PIDs and, only when no worker can still write
   to the job directory, persists terminal `canceled`;
3. only then can step 1 of §4.2 authorize deletion.

`cancel_requested` is never treated as terminal for cleanup purposes. Physical
deletion of a directory a live worker may still be writing into could resurrect
files after `unlink` — hence the confirmation requirement.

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
<artifact_root>/jobs/<public_id>/<revision_id>/<kind>-g<generation>-<artifact_id>.<ext>
```

No group name appears in a durable path (group rename is metadata-only), and no
file is reused across generations. `UQ(root_id,relative_path)` on `artifacts`
makes a duplicate destination a constraint error rather than a silent overwrite.

Legacy imports keep their original filenames as imported artifact rows
(`relative_path` = legacy path, `state='published'`). They are immutable and are
never overwritten by new generations.

### 5.2 Sequence

| Step | Where | Action |
|---|---|---|
| P1 | outside TX | Render bytes into `<root>/staging/<uuid>.tmp` |
| P2 | outside TX | `fsync` where supported, then rename to the final unique path |
| P3 | one `BEGIN IMMEDIATE` | Validate the §3.4 precondition; insert artifact rows (`state='published'`) for **all** outputs of this generation; update `current_revision_id`/`row_version`; mark superseded artifacts `state='delete_pending'` (retained, never unlinked here); append `job_event`; commit |
| P4 | outside TX | Post-commit cleanup of `delete_pending` files (idempotent, §4 semantics) |
| P5 | outside TX | Report leftover staging files as orphans |

Rendering, hashing, `fsync`, `rename` and `unlink` all happen outside SQL
transactions — the transaction only flips metadata.

### 5.3 Failure behavior

| Failure | Result |
|---|---|
| P1 staging write fails | No rows, nothing published; staging garbage is reported; retry is safe |
| P2 fails after some renames (partial multi-file publication) | Files exist at unique final paths with **no** artifact rows → genuinely unreferenced orphans; reported by §4.6; a retry publishes a **new** generation with new ids/paths, so the orphans can never be mistaken for the current set |
| P3 DB commit fails | The previously selected revision and all its artifact rows are untouched and still selected — the promoted bytes were never referenced, so **old metadata cannot point at new bytes**. New files are orphans. |
| Crash between P2 and P3 | Same as P3 failure |
| P4 cleanup fails | `delete_pending` rows retained; retried; exports unaffected |
| P5 | report only |

The safety property, stated as the acceptance criterion: *a failed
publication/promotion cannot leave the previously selected revision pointing at
newly generated bytes*, because promotion is one atomic commit over rows that
point at paths written earlier and never overwritten.

### 5.4 Referenced vs unreferenced

- **Currently referenced:** an `artifacts` row with `state='published'` that is
  reachable from `jobs.current_revision_id` (transcript exports) or belongs to a
  live run (`audio_conversion`).
- **Genuinely unreferenced:** a file at a path with no artifact row, or a row in
  `delete_pending` that has been explicitly superseded.

Only the second category may be reported as garbage, and only rows already in
`delete_pending` may be unlinked by the automatic pass.

### 5.5 How existing preview/download routes resolve

There is no durable file named after the job's mutable filename any more. The
routes resolve through metadata:

1. look up the job; select the artifact where
   `job_id = public_id AND kind = <requested kind> AND state='published'` and
   (`revision_id = jobs.current_revision_id` or `kind='audio_conversion'`);
2. resolve `(root_id, relative_path)` through the root mapping;
3. stream/preview it.

For legacy jobs, the same query returns the imported legacy artifact whose
`relative_path` *is* the legacy filename, so `/api/preview/{id}/txt` and
`/api/download/{id}/{kind}` keep working without durable paths depending on
mutable names. `/api/words/{id}` and `.../json` resolve the selected revision's
`transcript_json` artifact. A missing kind keeps today's `404 "No <kind> file
for this job"`.

## 6. Repository and service interfaces

Typed records, optionality, defaults, and versioning are in
`docs/sqlite/records.md`; this section fixes the call surface and its owners.

```python
class Repository:                                  # task 02 — storage/repository.py
    def create_job(self, draft: JobDraft) -> Job: ...
    def get_job(self, public_id: str) -> Job | None: ...
    def list_jobs(self, query: JobQuery) -> Page[JobSummary]: ...
    def transition_job(self, public_id, expected: set[JobStatus],
                       target: JobStatus, event: JobEventDraft,
                       *, expected_version: int) -> Job: ...
    def create_run(self, public_id: str, draft: RunDraft) -> Run: ...
    def finish_run(self, run_id: str, result: RunResult) -> Run: ...
    def add_transcript_revision(self, public_id: str, draft: RevisionDraft,
                                expected_current_revision_id: str | None | Unset,
                                make_current: bool = True) -> TranscriptRevision: ...
    def get_transcript(self, public_id: str,
                       revision_id: str | None = None) -> TranscriptRevision | None: ...
    def list_segments(self, revision_id: str, page: SegmentQuery) -> Page[Segment]: ...
    def set_group(self, public_id: str, group_id: str | None,
                  *, expected_version: int) -> Job: ...

class JobService:                                   # task 05 — services/jobs.py
    def accept_job(self, draft: JobDraft, run: RunDraft) -> Job: ...
    def request_cancel(self, public_id: str, *, expected_version: int) -> Job: ...
    def retry_job(self, public_id: str, run: RunDraft, *, expected_version: int) -> Run: ...
    def delete_job(self, public_id: str) -> DeletionTicket: ...
    def run_cleanup(self, limit: int = 100) -> CleanupReport: ...

class ArtifactService:                              # task 04 — storage/files.py
    def stage(self, kind: ArtifactKind, data: bytes) -> StagedArtifact: ...
    def publish(self, run_id: str, revision_id: str | None,
                staged: list[StagedArtifact], generation: int) -> list[Artifact]: ...
    def resolve_current(self, public_id: str, kind: ArtifactKind) -> Artifact | None: ...
    def cleanup_pending(self, limit: int = 100) -> CleanupReport: ...

class TranscriptService:                            # task 06 — services/transcripts.py
    def add_revision(self, public_id: str, draft: RevisionDraft,
                     expected_current_revision_id: str | None | Unset) -> TranscriptRevision: ...
    def save_text_only(self, public_id: str, text: str,
                       expected_current_revision_id: str | None | Unset) -> TranscriptRevision: ...
    def rename_speaker(self, public_id, old: str, new: str,
                       expected_current_revision_id) -> TranscriptRevision: ...
    def merge_speakers(self, public_id, sources: list[str], target: str,
                       expected_current_revision_id) -> TranscriptRevision: ...

class CatalogService:                               # task 08 — services/catalog.py
    def create_group(self, name: str) -> Group: ...
    def delete_group(self, group_id: str) -> DeletionTicket: ...
    def upsert_dictionary(self, scope: DictionaryScope,
                          entries: list[DictionaryEntryDraft]) -> None: ...
    def resolve_dictionary(self, group_id: str | None) -> list[DictionaryEntry]: ...
```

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
| `ArtifactService`, `storage/paths.py` | 04 | 05, 06, 07, 09 |
| `JobService`, durable transitions, one-open-run guard | 05 | 09, 10 |
| `TranscriptService` (structured + text-only + speakers) | 06 | 07, 09 |
| `ExportService` (renders, calls `ArtifactService.publish`) | 07 | 09 |
| `CatalogService` (groups, dictionary precedence) | 08 | 09 |
| Route adaptation | 09 | browser |
| MCP parity | 10 | proxy |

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
| `queued` | `transcribing` | worker claim, compare-and-set |
| `queued` | `cancel_requested` | operator cancel |
| `queued` | `failed` | enqueue/setup failure, `error_code` set |
| `queued` | `interrupted` | crash recovery at startup |
| `transcribing` | `diarizing` \| `failed` \| `cancel_requested` \| `interrupted` | stage result / error / cancel request / crash |
| `diarizing` | `merging` \| `failed` \| `cancel_requested` \| `interrupted` | same |
| `merging` | `building_outputs` \| `failed` \| `cancel_requested` \| `interrupted` | same |
| `building_outputs` | `complete` \| `failed` \| `cancel_requested` \| `interrupted` | `complete` additionally requires a selected revision and published artifacts |
| `cancel_requested` | `canceled` | **only** after terminal worker confirmation |
| `cancel_requested` | `failed` | worker died without a clean stop |
| `failed` \| `interrupted` \| `canceled` | `queued` | explicit operator retry; **must** create a new run in the same transaction |
| `complete` | — | terminal; only deletion |

There is no `complete → complete` overwrite and no implicit retry/resume.

### 9.2 Atomic acceptance

1. `BEGIN IMMEDIATE`: insert `jobs` (`status='queued'`, `current_run_id=NULL`,
   `settings_json` + version), insert `runs` (`attempt=1`, settings/model
   snapshot), append `job_event`, set `jobs.current_run_id`, commit.
2. Enqueue in memory (`_queue_order`/`asyncio.Queue`) **after** the durable
   commit.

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

## 10. Transcript revision contracts

The canonical structured transcript is a revision's ordered segments and
`word_data_json`, preserving start/end, text, speaker and supported
confidence/probability fields. Machine output is immutable. Speaker
rename/merge and structured edits create a child revision with parent ID.
Revision selection is explicit (§3.3). Search and MCP segment hashes are
revision-aware. TXT and SRT are renderings with versioned generator metadata;
imported manual TXT is never silently replaced.

**Text-only revisions** (`origin IN ('text_only_manual','text_only_import')`,
`has_timing=0`):

- stored as `transcript_revisions.text_body` verbatim — exact characters, exact
  newlines, UTF-8, no synthesized speaker prefixes, no invented timings;
- **zero** `segments` rows, no `speakers` rows, `word_data_json` never
  fabricated;
- TXT export is the `text_body` byte-for-byte;
- `GET /api/words/{id}` returns today's `404 "Word data not found"` for a
  selected text-only revision (a TXT-only job already behaves this way), so no
  empty-words payload is invented and no existing consumer gets a new shape;
- `GET /api/preview|download/{id}/srt` returns today's
  `404 "No srt file for this job"` — SRT is never generated from unaligned text;
- timestamped MCP retrieval excludes text-only revisions and reports the
  transcript as unaligned, matching today's TXT-only behavior;
- manual `POST /api/transcript/{id}` becomes `save_text_only`, creating a
  text-only child revision; it never mutates a timed revision or its SRT.

Whether the editor should later offer a structured revision editor instead of
text-only saves is **OPEN DECISION Q2**.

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

Covered: job detail, words retrieval, manual save (TXT only; words JSON and SRT
byte-identical), speaker rename, speaker merge, preview/download resolution, and
recorded 400/404 error bodies.

**Not covered here, and not claimed:** SQLite migration correctness, crash
safety, fault injection, transactional invariants, filesystem durability,
NFS/SMB locking, disk-full, backup/restore, or any deployment regression. Those
belong to tasks 02–04 and 11 and require the SQLite implementation to exist.

## 14. Ownership / dependency plan

| Task | Proposed ownership and dependency |
|---|---|
| 02 — schema/repository | `storage/database.py`, `schema.py`, `repository.py`, typed records, constraint tests (including the composite FKs of §3.1). Depends on this review. |
| 03 — importer | `storage/legacy_import.py`, normalized records/report schema. Depends on 02. |
| 04 — media roots/files | `storage/paths.py`, `files.py`, `ArtifactService`, staged publication and cleanup (§4.2/§5). Depends on 02. |
| 05 — jobs/queue | `services/jobs.py`, transitions (§9), deletion tickets, one-process guard. Depends on 02, 04. |
| 06 — transcript revisions | `services/transcripts.py`, structured + text-only revisions, speakers, preconditions (§3.4). Depends on 02, 04. |
| 07 — exports | `services/exports.py`, renders and publishes (§5). Depends on 05, 06. |
| 08 — groups/dictionaries | `services/catalog.py`, group lifecycle, dictionary scopes (§11). Depends on 02. |
| 09 — browser/API parity | Adapt route handlers; keep the `api/` fixtures green. Depends on 05–08. |
| 10 — MCP parity | Proxy stays HTTP-only; validate listing/search/retrieval parity. Depends on 09. |
| 11 — operations | Backup/restore, integrity/FK checks, report-only reconciliation, lock/read-only/full-disk drills, rollback runbook. Depends on 02–10. |
| 12 — validation/cutover | Dry-run on synthetic then operator-approved data, import reports, parity, cutover. Depends on all, plus separate operator approval. |

## 15. Unresolved questions (operator/product decisions, not silently settled)

1. Which legacy TXT/JSON/SRT is the user's intended current transcript when they
   disagree? The importer preserves and reports all; policy is needed before
   setting a current revision.
2. **(Q2)** Should manual text-only edits keep using `/api/transcript/{id}` after
   cutover, or should the UI move to a structured revision editor first? §10
   keeps current capability; the product choice is open.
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
9. How many superseded artifact generations are retained before cleanup, and is
   that a per-job setting? §5 marks superseded artifacts `delete_pending` but a
   retention count is a policy choice.
10. Does deleting a recording have a UI surface, or is it operator-only? §4.4
    defines the protocol; exposure is undecided.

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
