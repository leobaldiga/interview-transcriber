# SQLite task 12: cutover-operations
Status: task scaffold only; implementation not started.
Supersedes: docs/sqlite/tasks/12-cutover-operations.md as written at c082af7 (pre-contract-rewrite).
Integration base for this proposal: feature/sqlite @ ef1fb74 (PR #17 merged).
Task branch: task/sqlite-12-cutover-operations   PR: #28   (branch and PR numbers retained)
Depends on: 02, 03, 04, 05, 06, 07, 08, 09, 10, 11     Blocks: — (terminal task)

## Scope

- Backup/restore: SQLite-aware consistent backup with matching media/export and configuration coverage or a documented maintenance snapshot boundary; never recommend copying only a live database while ignoring WAL; restore-to-isolated-location verification.
- Integrity and foreign-key checks (checks provided by task 02's foundations), plus counts/content/timing validation and external artifact existence checks — SQL integrity alone is not file completeness.
- Report-only reconciliation per §4.6: missing/orphan findings are reported and reconciled using shared path-safety utilities (task 03); files are never deleted or relocated merely because they lack a database reference, and shared recordings are never removed.
- Retention EXECUTION (Q9): executing the decided retention policy for superseded artifact generations. Until Q9 is decided, §5.4 retains them and promotion authorizes nothing — this task executes an approved policy; it never creates deletion authority from supersession.
- Lock/read-only/full-disk drills on the supported local filesystem (NFS/SMB DB placement stays unsupported), producing machine-readable validation reports and human summaries with actionable blockers and clear exit status.
- Rollback runbook per §16: before SQLite-only writes, rollback is code/config restoration with untouched legacy files; after new SQLite writes, code rollback alone is unsafe — claim rollback only with an implemented export/reconciliation or whole-snapshot restore, otherwise document the stop-and-reconcile boundary. Zero-loss rollback is not promised without that mechanism.
- Dry-run then operator-approved cutover on synthetic data, using the existing importer (task 07) rather than a second migration implementation, with explicit storage-authority selection coordinated with task 08's seam.

## Ownership and exclusions

Owns operational CLI/tooling, runbooks and synthetic backup/restore/cutover rehearsal tests. Reuses importer, repositories and storage interfaces; coordinates application changes rather than duplicating authority logic. Cutover is gated on Q1, Q6, Q7 and explicit operator approval; Q8 gates deployment validation and any cutover on a real filesystem; Q9 gates retention EXECUTION and any 'delete old exports' UI only — it is NOT a cutover gate.

Excludes: actual production cutover, live-data access, service restart, merge/deploy, destructive cleanup, automatic relocation, permanent dual writes, new search/indexing, model/GPU changes, unreviewed schema redesign. Preparing tools/runbooks does not authorize executing those actions on a deployment; each live operation requires separate operator approval. Research content, credentials, backups and runtime database files stay out of Git and of logs/reports where unnecessary.

## Boundaries inherited from the contracts

- §16: cutover requires a consistent backup, quiesced writes, a final non-destructive import, zero unresolved blocking conflicts, FK/integrity and file-reference validation, API/MCP smoke tests, an explicit operator authority switch, and a retained legacy snapshot.
- §3.7 and §9.4: the "may still write" predicate and worker-stop confirmation gate, referenced by section only; canonical form lives in contracts.md §3.7 — never restated, simplified to `current_run_id` or latest-run, and the open-run and non-queued terms are never dropped. Cutover validation must not treat unresolved liveness blocks as clean.
- §4.6: reconciliation is report-first.
- §5.4: promotion authorizes nothing; superseded generations are history, not garbage, while Q9 is open.
- §12: the final import is task 07's importer; task 12 drives it, it does not reimplement import.

## Acceptance

- Rehearsed preflight/import/validation/authority selection on temporary synthetic datasets with explicit writes-disabled assumptions; drills (lock/read-only/full-disk) and the rollback runbook are acceptance artifacts.
- Backup and isolated restore preserve required database relationships, Thai/Unicode transcript content, timings, revisions, dictionaries and referenced files; missing/corrupt/unavailable database and missing-artifact cases fail/report clearly, and legacy detection cannot silently hide existing data.
- Reconciliation is report-only by default and cannot remove shared recordings or unreferenced files.
- Runbook includes configuration/root mappings, process count, queued/interrupted work policy, exact operator gates, smoke-test checklist and rollback boundaries; cutover proceeds only dry-run first, then with explicit operator approval.
- Report actual test commands/results/skips, supported platforms/filesystems and operational limitations; mocked tests are not deployment validation.

## Open decisions affecting this task

- Q1 — conflicting legacy TXT/JSON/SRT authority: blocks cutover; the importer preserves and reports all until decided, and cutover requires zero unresolved blocking conflicts.
- Q6 — same-name upload and index/per-job conflict resolution: blocks cutover; no heuristic may silently merge records.
- Q7 — no tested backup/restore procedure: blocks cutover until this task validates a consistent DB + media/export snapshot and restore.
- Q8 — WAL validation on the real local filesystem: NFS/SMB placement of the database is unsupported; publication and locking must be safe on Windows. Gates deployment validation and any cutover onto a real filesystem; mocked or temporary-filesystem runs do not discharge it.
- Q9 — retention policy for superseded artifact generations: gates retention EXECUTION and any 'delete old exports' UI only — it is NOT a cutover gate; until decided, §5.4 retains them and promotion authorizes nothing.
- Operator approval: explicit gate for the cutover itself; dry-run precedes it and no live operation is authorized by tooling alone.

## Handoff

Not started. At completion report: head SHA recorded on draft PR #28; tools/runbooks; authority and consistency decisions; actual test commands/results/skips; remaining blockers and exact later operator actions. Keep draft. Do not merge, deploy, migrate live data, upload interviews/backups, delete files or restart services. Each live operation requires separate operator approval.
