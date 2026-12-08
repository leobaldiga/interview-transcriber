# SQLite persistence contracts

Status: proposed shared interfaces for review before implementation. This
document is the task-01 design authority for downstream work; no production
repository or SQLite migration is implemented here.

## Authority and compatibility decisions

- SQLite is the sole durable authority after the explicit operator-controlled
  cutover. Before cutover, the JSON implementation remains authoritative. Never
  dual-write JSON and SQLite indefinitely.
- Public job IDs remain unchanged. Internal group, recording, run, revision,
  speaker, and artifact IDs use UUIDs. A recording may be referenced by several
  jobs/runs; do not deduplicate or delete it automatically.
- Jobs retain one assigned group and one recording. A job may have multiple
  attempts/runs. The latest accepted run is not automatically successful; the
  job's `current_run_id` and `current_revision_id` are explicit.
- Machine transcript revisions are immutable. Structured editor changes make
  child revisions. Existing text-only edits remain text-only and unaligned;
  they are not merged with word JSON by guesswork. Generated TXT/SRT are
  artifacts of an explicitly selected revision.
- MCP remains a thin API client; it must not read the DB or files directly.
  Existing routes and MCP result fields/status mapping remain compatible unless
  a separately reviewed API change is approved.
- Timestamps are UTC ISO-8601 with microseconds at public and import boundaries;
  store an integer UTC epoch in microseconds internally. Preserve original
  strings and precision in import provenance. Do not round word boundaries.
- Text uses UTF-8/SQLite TEXT; preserve Unicode, Thai combining marks, exact
  legacy speaker labels, JSON unknown fields, ordering and float timing values.

## Schema and relationships

`schema_migrations(version INTEGER PRIMARY KEY, applied_at_us INTEGER NOT NULL,
checksum TEXT NOT NULL)` tracks ordered, immutable migrations.

| Table | Contract |
|---|---|
| `groups` | `id TEXT PRIMARY KEY`, `name TEXT NOT NULL UNIQUE`, created/updated UTC microseconds. Names are presentation values, not path components. Keep the existing default display name `Ungrouped`. |
| `storage_roots` | `id TEXT PRIMARY KEY`, `kind TEXT NOT NULL CHECK(kind IN ('media','artifact','work','legacy'))`, configured root label/path, enabled flag. Absolute machine paths are configuration, not persisted artifact references. |
| `recordings` | `id TEXT PRIMARY KEY`, `original_filename TEXT NOT NULL`, `root_id TEXT NOT NULL REFERENCES storage_roots`, `relative_path TEXT NOT NULL`, `media_type`, `size_bytes`, optional `sha256`, created time. Unique `(root_id,relative_path)`. No path traversal; paths are POSIX-style relative paths. |
| `jobs` | `public_id TEXT PRIMARY KEY` (existing IDs preserved), `recording_id REFERENCES recordings`, `group_id REFERENCES groups`, `status CHECK` over queued/running-stage/complete/failed/cancel-requested/canceled/interrupted, filename, language fields, speaker count, created/completed times, error summary, `current_run_id REFERENCES runs(id) DEFERRABLE INITIALLY DEFERRED`, `current_revision_id REFERENCES transcript_revisions(id) DEFERRABLE INITIALLY DEFERRED`, and versioned `settings_json`. Index `(created_at_us,public_id)` and `(group_id,created_at_us,public_id)`. |
| `runs` | `id TEXT PRIMARY KEY`, `job_id REFERENCES jobs ON DELETE CASCADE`, `attempt INTEGER NOT NULL CHECK(attempt>0)`, status/stage, immutable requested settings/model snapshot JSON, resolved model source/revision, requested and observed compute JSON, start/end timestamps, error code/summary. Unique `(job_id,attempt)`; index `(job_id,started_at_us)`. A failed run is retained. |
| `transcript_revisions` | `id TEXT PRIMARY KEY`, `run_id REFERENCES runs`, `parent_revision_id REFERENCES transcript_revisions`, `origin CHECK(machine,structured_edit,text_only_import,legacy_unknown)`, `created_at_us`, `language`, `duration_s`, `source_provenance_json`, `unknown_fields_json`. Keep transcript body out of job metadata. |
| `segments` | `revision_id REFERENCES transcript_revisions ON DELETE CASCADE`, `ordinal INTEGER CHECK(ordinal>=0)`, `start_s REAL`, `end_s REAL CHECK(end_s>=start_s)`, `speaker_id`, `text TEXT NOT NULL`, `word_data_json` nullable; primary key `(revision_id,ordinal)`. Index `(revision_id,start_s,ordinal)`. Retain legacy word timing/probability in `word_data_json`; no row-per-word unless measured query requirements justify it. |
| `speakers` | `id TEXT PRIMARY KEY`, `revision_id REFERENCES transcript_revisions ON DELETE CASCADE`, `ordinal`, `label TEXT NOT NULL`, unique `(revision_id,label)` and `(revision_id,ordinal)`. Speaker references in segments are revision-local. |
| `artifacts` | `id TEXT PRIMARY KEY`, `run_id REFERENCES runs`, optional `revision_id REFERENCES transcript_revisions`, `kind CHECK(audio_conversion,transcript_txt,subtitle_srt,transcript_json,other)`, root/path, size/checksum, state CHECK(staged,published,missing,delete_pending), created time. Unique `(root_id,relative_path)`; indexes `(run_id,kind)` and `(revision_id,kind)`. |
| `dictionary_entries` | `id TEXT PRIMARY KEY`, nullable `group_id REFERENCES groups`, `source_key TEXT NOT NULL`, `replacement TEXT NOT NULL`, `ordinal INTEGER NOT NULL`, created/updated times; unique `(scope_key,source_key)` where a fixed sentinel denotes global scope. Preserve group-over-global precedence and source JSON in provenance. |
| `job_events` | `id INTEGER PRIMARY KEY`, `job_id REFERENCES jobs ON DELETE CASCADE`, optional `run_id REFERENCES runs`, `at_us`, `kind`, `stage`, bounded `message`, optional `details_json`. Index `(job_id,at_us,id)`. Persist transitions/errors, not each poll or worker log line. Retention/compaction is configurable and bounded. |
| `legacy_imports` | `id TEXT PRIMARY KEY`, source root ID, source path, source SHA-256, source kind, state, first/last seen times, imported entity references, report JSON, unique `(source_root_id,source_path,source_sha256)`. |
| `import_checkpoints` | `import_id REFERENCES legacy_imports`, cursor/source path, status, updated time, details JSON; primary key `(import_id,cursor)`. Supports resume and source-change detection. |

Foreign keys are enabled and verified on every connection. Parent deletion
rules are explicit: deleting a job cascades its runs/events/revisions/artifact
metadata, but shared recordings are retained until an explicit reference-count
check authorizes deletion. Physical artifact/media deletion uses staged
`delete_pending` state and reconciliation; DB cascade never directly implies
filesystem removal. Group removal is restricted while jobs refer to it.

## Repository API

The storage package is proposed at `storage/`:

```python
class Repository:
    def create_job(self, draft: JobDraft) -> Job: ...
    def get_job(self, public_id: str) -> Job | None: ...
    def list_jobs(self, query: JobQuery) -> Page[JobSummary]: ...
    def transition_job(self, public_id: str, expected: set[JobStatus],
                       target: JobStatus, event: JobEventDraft) -> Job: ...
    def create_run(self, public_id: str, draft: RunDraft) -> Run: ...
    def finish_run(self, run_id: str, result: RunResult) -> Run: ...
    def add_transcript_revision(self, run_id: str, draft: RevisionDraft,
                                make_current: bool = True) -> TranscriptRevision: ...
    def get_transcript(self, public_id: str, revision_id: str | None = None
                       ) -> TranscriptRevision | None: ...
    def list_segments(self, revision_id: str, page: SegmentQuery
                      ) -> Page[Segment]: ...
    def set_group(self, public_id: str, group_id: str) -> Job: ...
    def upsert_dictionary(self, scope: DictionaryScope,
                          entries: list[DictionaryEntryDraft]) -> None: ...
```

`Job`, `JobSummary`, `Run`, `TranscriptRevision`, `Segment`, and dictionary
records are immutable typed records; settings/provenance are decoded JSON
objects with schema versions. `JobQuery` supports group, status, filename
substring, created-time range, stable `(created_at_us,public_id)` cursor and a
bounded limit. `SegmentQuery` supports ordered ordinal pages and optional time
range. Pages return `items`, `next_cursor`, and `has_more`; cursor encoding is
opaque and filter-bound. List endpoints select only summary columns, never load
all transcripts.

Validation errors are `ValidationError` (invalid caller data); absent records
are `NotFound`; optimistic state conflicts are `Conflict`; path mapping/
publication errors are `StorageError`; SQLite busy/locked, read-only, corrupt,
disk-full and I/O failures map to typed `StorageUnavailable` with stable
machine-readable `code` and preserved cause. Do not turn database errors into
empty results. HTTP mapping must retain existing 400/404/409/5xx distinctions
and public JSON shapes.

## Connection, async, and transaction policy

- Use stdlib `sqlite3`, migrations, and repository/service modules; do not add
  an ORM. Proposed `storage/database.py`, `storage/schema.py`, and
  `storage/repository.py` are owned by task 02.
- Each synchronous unit of work owns its connection; set
  `PRAGMA foreign_keys=ON`, configured `busy_timeout`, and row factory at
  connection creation. Do not share a connection across threads or concurrent
  requests. Keep connection lifetime bounded; verify pragma at startup/tests.
- Use short explicit transactions with `BEGIN IMMEDIATE` for state transitions
  and publication metadata. Retry SQLITE_BUSY/LOCKED only a bounded number of
  times with backoff; surface exhaustion. Treat `SQLITE_FULL`, readonly,
  corruption, and I/O failures as service errors; do not retry writes blindly.
- FastAPI async routes call sync DB work through `asyncio.to_thread` or an
  equivalent bounded executor. No SQL transaction spans inference, conversion,
  HTTP streaming, external process execution, or large file copies.
- WAL is the default proposal only for a local filesystem supporting SQLite
  locking/shared memory. Require local disk for the database; NFS/SMB DB paths
  are unsupported. Use `synchronous=FULL` for migration/cutover and document
  any later durability tuning. Backups use SQLite online backup API or a
  quiesced checkpointed snapshot including WAL state.

## File/path lifecycle

Store `(root_id,relative_path)` for every media/artifact reference. Config maps
root IDs to operator paths; import must report unmappable external absolute
paths and accept explicit root mappings. Resolve paths under the configured
root and reject absolute paths, `..`, symlink escapes, and caller-supplied path
components outside the approved mapping. Never derive durable identity/path
from a mutable group name.

Upload: stream to a unique staging file inside the media root, flush/close,
atomically publish when supported, then transactionally insert recording/job.
On DB failure leave a reportable orphan; do not silently delete user media.
Result/export: write to a unique same-root staging path, fsync where supported,
atomic replace, then commit artifact metadata/revision. If DB commit fails,
reconcile the published file as orphan. Revision/export refresh publishes all
new outputs before changing the current revision, then marks old artifacts
retained or delete-pending by policy. Reconciliation is report-first and
never deletes solely because a file is unreferenced.

Job deletion removes job-specific metadata and schedules its outputs; it does
not remove a shared recording. Recording deletion is an explicit operation
that rejects live references and uses retryable delete-pending state. Group
rename/move is metadata-only. Job deletion while active first requests
cancellation and confirms terminal worker state before cleanup.

## Durable queue and transcript contracts

Public API status mapping remains:

| Internal durable state | Existing API compatibility |
|---|---|
| queued | queued |
| running/transcribing/diarizing/merging/building_outputs | preserve those phase strings |
| complete | complete |
| failed/interrupted/canceled | existing `error` shape/status until API change is separately approved |
| cancel_requested | current phase plus step/event; cancellation is not declared complete until worker termination |

The existing application launches one queue worker and `uvicorn` with one
worker (`app.py:411-418,2080-2089`). Supported processing count for the initial
SQLite design remains **one app process per database and one GPU-consuming
queue worker**. SQLite does not coordinate multiple in-memory schedulers.
Queue acceptance persists the job/run and immutable settings before enqueue.
On restart, running jobs become interrupted; queued jobs are restored only
after an explicit policy is configured. No automatic retry/resume or successful
overwrite is allowed. A new attempt creates a new run.

The canonical structured transcript is a revision's ordered segments and
word-level JSON payload, preserving start/end, text, speaker and supported
confidence/probability fields. Original machine output is immutable. Speaker
rename/merge and future structured edits create a revision with parent ID.
Text-only imports/manual edits remain separately marked without inferred
timings. Revision selection is explicit. Search and MCP segment hashes are
revision-aware. Plaintext TXT and SRT are renderings with versioned generator
metadata; imported manual TXT is not silently replaced.

## Legacy importer and reports

`storage/legacy_import.py` (task 03) exposes:

```python
def inspect_legacy(source: LegacySource, roots: RootMappings) -> ImportReport: ...
def import_legacy(source: LegacySource, repository: Repository,
                  roots: RootMappings, *, dry_run: bool = True,
                  resume: bool = True) -> ImportReport: ...
```

Normalized records are `LegacyJobRecord`, `LegacyRunRecord`,
`LegacyTranscriptCandidate`, `LegacyDictionaryRecord`, `LegacyArtifactRecord`,
and `LegacyIssue`. They retain public ID, original timestamps/strings,
normalized path mapping, recognized fields and raw source hash. Report schema
version 1 includes counts (seen/imported/skipped/conflict/error), source
references, issue code/severity/message, conflicting values, proposed action,
and per-record status.

Dry-run is the default and is read-only. Import is idempotent on source root,
path and hash; checkpoint after each record. A changed hash triggers a
source-changed issue and a new reconciliation decision rather than overwrite.
Import valid records despite malformed siblings. Duplicate IDs, conflicts
between index and per-job metadata, different transcript artifacts, unknown
fields, orphan jobs, malformed JSON, missing/unreadable files, duplicate
audio candidates and unmappable paths are reported. Do not guess canonical
human edits, fabricate times, deduplicate recordings, or discard unknown
metadata. Require operator resolution for conflicts that affect identity,
status, authoritative text or path.

## Compatibility fixtures and ownership / dependency plan

Fixtures in `tests/fixtures/sqlite_contracts/` are synthetic contract examples;
they intentionally include Thai text and must not be populated with interview
data. The browser continues to use `/api/jobs`, `/api/words`, `/api/transcript`,
speaker rename/merge, audio, preview/download, groups, and dictionary routes.
MCP continues to use `/api/jobs`, `/api/preview/{id}/json`, model and compute
routes; it remains unaware of SQLite. Preserve list pagination ordering/cursor
filter-binding, response byte limits, search scope, segment timing/text/speaker,
and transcript content hash semantics (`mcp_proxy.py:1160-1263,1266-1460`).

| Task | Proposed ownership and dependency |
|---|---|
| 02 — schema/repository | `storage/database.py`, `schema.py`, `repository.py`, typed records and repository tests. Depends on this contract review. |
| 03 — importer | `storage/legacy_import.py`, normalized records/report schema, synthetic fixture validation. Depends on 02. |
| 04 — media roots/files | `storage/paths.py`, `files.py`, root mapping and staged publication/reconciliation. Depends on 02; may proceed on interface-only fixtures after review. |
| 05 — jobs/queue | `services/jobs.py`, durable state transitions, restart policy and one-process guard. Depends on 02 and 04. |
| 06 — transcript revisions | `services/transcripts.py`, structured revision writes, text-only compatibility and speaker operations. Depends on 02 and 04. |
| 07 — exports | `services/exports.py`, revision-rendered TXT/SRT and artifact lifecycle. Depends on 06. |
| 08 — groups/dictionaries | `services/catalog.py`, stable groups and dictionary precedence/import. Depends on 02. |
| 09 — browser/API parity | Adapt route handlers in `app.py` to services, preserve browser contract fixtures. Depends on 05–08. |
| 10 — MCP parity | Keep proxy HTTP-only; validate listing/search/retrieval parity against the same API fixtures. Depends on 09. |
| 11 — operations | backup/restore, integrity/FK checks, report-only file reconciliation, lock/read-only/full-disk drills, deployment and rollback runbook. Depends on 02–10 before cutover. |
| 12 — validation/cutover | dry-run representative synthetic and operator-approved private data, import reports, parity and cutover readiness. Depends on all prior tasks and separate operator approval. |

## Unresolved questions and blockers

1. Which legacy TXT/JSON/SRT should be designated the user's intended current
   transcript when they disagree? The importer must preserve and report all;
   product/operator policy is needed before setting a current revision.
2. Should manual text-only edits continue to be writable through the existing
   `/api/transcript/{id}` endpoint after SQLite cutover, or should the UI be
   moved to a structured revision editor first? Do not silently drop this
   current capability.
3. Is there a supported maximum audio size and retention/backup period? This
   affects streaming staging, artifact limits, and job-event retention.
4. Which external storage roots and root mappings exist in deployment? Source
   inspection only confirms environment-configurable roots, not deployed paths.
5. What is the approved queued-job restart policy (restore, pause, or require
   operator action)? Until decided, running jobs become interrupted and queued
   work remains paused/reported.
6. Who resolves same-name uploads and index/per-job metadata conflicts during
   import? No heuristic may silently merge records.
7. The repository has no tested production backup/restore procedure. Cutover
   is blocked until task 11 validates a consistent DB+media/export snapshot and
   restoration on the target filesystem.
8. WAL must be tested on the actual local filesystem; NFS/SMB database placement
   remains unsupported. Windows-safe path publication and locking need CI or
   operator validation.

## Cutover and rollback boundary

Before SQLite-only writes, rollback is code/config restoration with untouched
legacy files. After SQLite becomes authoritative, code rollback alone is unsafe:
new jobs/revisions are absent from JSON. Cutover requires a consistent backup,
quiesced writes, final non-destructive import, zero unresolved blocking
conflicts, FK/integrity and file-reference validation, API/MCP smoke tests,
explicit operator authority switch, and a retained legacy snapshot. Rollback
after new SQLite writes requires an implemented export/reconciliation of those
changes or restoration of the whole consistent snapshot; do not promise
zero-loss rollback without that mechanism.
