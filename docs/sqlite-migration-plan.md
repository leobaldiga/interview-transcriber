# SQLite migration plan and agent handoff

Repository: leobaldiga/interview-transcriber
Base: latest main, after reconciling outstanding PRs

## Task and safety boundaries

Plan and implement a safe, phased migration from JSON-based persistence to SQLite-backed metadata and transcript storage, retaining audio and downloadable exports as ordinary files. This is a storage migration, not a transcription-engine rewrite.

First inspect the repository and produce a concrete design/migration plan. Implement in reviewable phases with tests, not one unreviewable patch.

Do not modify the live storm1 deployment or its data. Do not merge PRs, restart services, delete recordings, or run a real-data migration without separate operator approval.

## 1. Goals

- Replace duplicated JSON job metadata with one transactional authority.
- Preserve recordings, transcripts, edits, dictionaries, and public job IDs.
- Keep audio and downloadable exports accessible as ordinary files.
- Decouple logical groups from physical file locations.
- Support multiple processing attempts/model comparisons for one recording.
- Preserve original machine transcripts separately from subsequent edits.
- Improve pagination, querying, and restart/recovery behavior.
- Keep deployment simple: SQLite, not a separate database server.
- Preserve browser and MCP contracts unless an intentional API change is approved.
- Store artifact locations relative to configured storage roots, not machine-specific absolute paths.

Do not claim faster Whisper inference or substantial audio-storage reduction.

## 2. Verify the current implementation

Previous inspection of main found:

- app.py owns most persistence logic.
- UPLOADS_DIR and OUTPUTS_DIR override uploads/ and outputs/.
- outputs/jobs.json is the global index.
- outputs/<group>/<job_id>/job.json stores fuller metadata.
- TXT, SRT, and word-level JSON outputs live under the job directory.
- Dictionaries live at outputs/dictionary.json and outputs/<group>/dictionary.json.
- jobs, _active_pids, _live_segments, queue order, and asyncio.Queue are in memory.
- Startup loads through jobs.json and then per-job metadata; missing jobs.json prevents directory recovery.
- Queued/active jobs are marked interrupted after restart.
- Metadata files are written independently using write_text().
- _to_rel_path() preserves absolute paths outside the checkout.
- Worker arguments/results and live-segment NDJSON use temporary files.
- Compute configuration and model catalogue have their own stores.

This is not a complete audit. Verify and correct it before implementation. Inspect outstanding work, including PR #16, and avoid overwriting it or coupling this migration to its branch.

## 3. Phase A: audit every storage path

Read PLAN.md, README.md, app.py, worker code, compute/model configuration modules, mcp_proxy.py, browser/editor code, and tests.

Trace all reads/writes for uploads and converted audio; job creation/status/queue/cancel/retry/delete; transcript generation and text/speaker edits; export regeneration; group operations; dictionaries; any chat/analysis/annotation persistence that actually exists; search and chunk/segment retrieval; temporary cleanup; backups and path validation. Do not invent features from older discussions.

Deliver a persistence map with data type, current location, reading/writing functions, authoritative representation, duplication risks, retention/deletion behavior, consumers, and destination. Identify the canonical transcript/edit representation before replacing it.

## 4. Architecture boundaries

Use SQLite for durable metadata, relationships, revisions, and queryable transcript content. Keep recordings, exports, and large intermediates as files; disposable processing data belongs in work/temp directories.

Keep model caches, environments, tokens, model catalogue, and compute configuration separate unless a reviewed requirement justifies changing them.

The application storage layer should own durable DB writes. Do not require ML worker environments to install an ORM or directly mutate the DB. Preserve isolated worker IPC. Introduce a repository/service layer rather than scattered SQL. Avoid blocking the FastAPI event loop with long queries/imports.

## 5. Storage roots and portability

Possible new layout, not a requirement to relocate existing data:

```text
data/
  app.sqlite3
  media/<recording_id>/original.<extension>
  artifacts/<run_id>/...
  work/<run_id>/...
```

- Preserve UPLOADS_DIR/OUTPUTS_DIR deployments and support importing files in place.
- Use root identifier plus root-relative path, or an equally explicit portable scheme.
- Report unmappable external paths; support operator root mappings rather than fabricated relative paths.
- Reject traversal and root escapes; do not accept arbitrary request-supplied filesystem paths.
- Group names must not determine permanent storage locations.
- Keep runtime data, SQLite sidecars, and backups out of Git.

Relocation is a separate optional, resumable operation after metadata migration.

## 6. Proposed data model

Design the smallest schema preserving current behavior. Explain deviations from these candidate entities:

- groups: stable ID, display name, timestamps.
- recordings: ID, original filename, root-relative location, media metadata, size, optional checksum, timestamps.
- jobs: existing public ID, recording/group relationships, submission settings, durable state, timestamps, error summary.
- runs: execution attempt, job, attempt number, model source/revision, parameters, requested compute snapshot, observed execution metadata, stage/status, timestamps/errors.
- transcript_revisions: run, parent revision, machine/edited origin, creation metadata, explicit current-revision relationship.
- segments: revision, stable order, timestamps, speaker, text, structured word timings/confidence where needed.
- speakers: revision-scoped identities/display names consistent with editor semantics.
- artifacts: run/revision, type, relative location, size, optional checksum, creation/state.
- dictionary_entries: global/group scope plus existing rule fields and ordering.
- job_events: meaningful state transitions and diagnostics, with bounded retention rather than every poll/log line.
- migration bookkeeping: schema version, import provenance, checkpoints.

Preserve public job IDs; use full-strength IDs for new internal entities. Permit one recording across multiple jobs/runs. Keep original machine results distinct from human revisions. Avoid embedding whole transcripts in job metadata. Separate queryable fields from versioned JSON settings. Do not create a row per word without a demonstrated need. Preserve timestamp precision, Unicode/Thai, speaker labels, and existing JSON fields. Define constraints, foreign keys, indexes, ordering, and deletion rules explicitly.

Do not automatically deduplicate, merge, or delete recordings by checksum in the initial migration; report candidates only.

## 7. SQLite operational policy

Specify/test foreign_keys on every connection; thread/async-safe connection ownership; short transactions; busy timeout and bounded contention handling; listing/filter/order indexes; schema versioning; and locked, corrupt, unavailable, read-only, and disk-full behavior.

Evaluate WAL for local disk and document filesystem requirements. Do not assume NFS/SMB DB storage is supported. Externally located media may remain supported.

Never hold a SQL transaction during GPU inference, HTTP streaming, conversion, or long file copies. Use stdlib sqlite3 or a small justified data/migration layer; do not add an ORM by default.

## 8. File/DB consistency

Database transactions do not atomically commit external files. Design upload staging, export generation, result ingestion, revision/export refresh, and deletion workflows explicitly.

Prefer safe staging, atomic file publication where supported, authoritative metadata commit, then crash-leftover reconciliation. Provide report-first missing/orphan detection. Never delete merely because a file lacks a DB reference.

Distinguish deleting jobs/runs, exports, shared recordings, and transcript revisions. Do not delete recordings still referenced elsewhere. Handle staged deletion/retry when filesystem cleanup fails.

## 9. Legacy importer

Build a standalone non-destructive importer with dry-run/report mode. Read both jobs.json and per-job directories, including unindexed jobs. Audit/import actual edit data, speakers, dictionaries, execution/settings metadata, audio references, and exports.

- Leave source files untouched.
- Preserve public IDs and original timestamps.
- Support idempotent, incremental, resumable bookkeeping and changed-source detection.
- Report duplicates, conflicts, malformed JSON, unknown fields, missing/unreadable files, and orphan directories.
- Quarantine/report bad records without losing the remainder.
- Define conflict policy; never fabricate edited content from ambiguous records.
- Preserve unknown metadata in versioned provenance/recovery data where appropriate.
- Validate counts, references, transcript content, and timings.
- Emit machine-readable reports and human summaries.

Do not equate filenames/paths with unique recordings without checking semantics.

## 10. Cutover and rollback

Avoid permanent JSON/DB dual writes. Suggested sequence:

A. Audit/design.
B. Storage interface with functional legacy backend.
C. SQLite schema/repository and fixture importer.
D. Validate copied representative datasets.
E. Operator-controlled maintenance window: finish/cancel jobs, back up data/config, stop writes, final import/validation, explicitly choose SQLite authority, restart/smoke-test, retain untouched legacy data.
F. Optional enhancements after parity.

An absent SQLite DB must not silently hide existing legacy data. Make initialization and legacy detection explicit.

Define rollback boundaries: before SQLite-only writes, legacy rollback is simple; after new jobs/edits, code rollback alone is unsafe. Provide export/reconciliation or a documented boundary. Do not promise zero-loss rollback without implementing it.

## 11. API/editor/MCP compatibility

Verify listing/detail/pagination, groups, status/live endpoints, audio/range playback, preview/download/export, editor/speaker operations, cancel/retry/delete, dictionary ordering/precedence, and MCP scoped search/segment/chunk/hash contracts.

Do not load all transcripts for list endpoints or duplicate storage authority in the proxy. Audit direct proxy filesystem reads and test changes. Define whether manual export-file editing remains supported; generated exports must not silently compete with DB edit authority.

## 12. Queue durability/restarts

Persist accepted pending work and immutable submitted settings. Distinguish queued, running, completed, failed, cancellation requested, canceled, and interrupted states. Restore queued work only under an explicit policy. Mark interrupted runs honestly; no mid-audio resume claim without checkpoints. Prevent duplicate execution/success overwrite.

Preserve single-host GPU serialization. Do not introduce distributed processing. Document supported server process count: a DB does not make multiple in-memory schedulers safe.

## 13. Search: separate enhancement

Preserve current search first. Evaluate FTS5 afterward, checking supported SQLite builds, scoped access, real Thai/mixed-language queries, tokenization/substrings/short queries, segment-boundary behavior, timestamp navigation, revision-aware indexing, edit updates/rebuilds, and MCP fingerprints. Do not assume English tokenization is adequate. No vector/embedding store in this migration.

## 14. Backup and research-data safety

Document SQLite-aware consistent backup; matching media/export backup or maintenance snapshots; restore; integrity/foreign-key validation; report-only missing/orphan reconciliation. Never recommend copying only a live DB while ignoring WAL. SQL integrity does not prove external files exist.

Keep interviews, transcripts, credentials, and backups private. Do not upload research data. A DB is not authentication/encryption.

## 15. Tests and acceptance

Use temporary roots and synthetic fixtures, never real interviews. Cover:

- empty setup/legacy detection; valid/malformed index; unindexed jobs; conflicts/duplicates/unknown fields;
- missing/unreadable files; Thai/Unicode/timings/speakers/existing edits;
- path/root mapping and traversal; multiple runs per recording; revisions/exports; groups without file moves; dictionaries;
- cancellation/restart; API/MCP compatibility;
- importer repeat/resume/source changes; publication failures; safe shared-recording deletion;
- locked/read-only/disk-full where practical; backup/restore; Windows-safe behavior;
- bounded queries and pagination over synthetic large histories.

Run regressions and report actual commands/results/skips/limits. Mocks are not deployment validation.

## 16. Deliverables and milestones

First deliver audit, schema/relationships, authority/compatibility decisions, conflict policy, cutover/backup/rollback runbook, and phased implementation/test plan.

Implement focused draft PRs or independently reviewable commits:

- M1: abstraction + schema/migrations + tests.
- M2: non-destructive importer + validation/reporting.
- M3: application/editor/MCP parity integration.
- M4: cutover tooling + operational documentation.
- M5: optional search/recovery enhancements after parity.

Keep runnable boundaries. If feature flags are needed, authority must be unambiguous and mixed writes prevented.

Report branch/head SHA, changes/decisions, tests actually run, limitations, blockers, and exact later operator actions. No production migration, destructive cleanup, automatic relocation, restart, or merge without separate operator approval.
