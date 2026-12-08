# SQLite task 12: cutover and operational safety

Status: task scaffold only; implementation not started.
Integration/PR base: feature/sqlite
Task branch: task/sqlite-12-cutover-operations

## Prerequisites

Read docs/sqlite-migration-plan.md and approved audit/contracts (#17). Use shared database/artifact interfaces (#18, #19), scanner/importer (#22, #23), storage authority selection (#24), application/editor parity (#25, #26), and queue/recovery policy (#27), including transitive prerequisites. Scaffold PRs are not implemented dependencies. Update from feature/sqlite after required interfaces are integrated.

## Scope

- Build operator-invoked preflight/validation tooling and a concrete cutover runbook using the existing importer rather than a second migration implementation.
- Require explicit storage authority selection. Detect legacy data and absent/uninitialized databases clearly; never silently present an empty installation or fall back to competing JSON writes. Coordinate authority wiring with task 08.
- Document the maintenance sequence: finish/cancel jobs, stop writes, back up data/config, final import and validation, explicitly select SQLite, operator restart and smoke tests. Preparing tools/runbooks does not authorize executing these actions on a deployment.
- Provide SQLite-aware consistent backup with matching media/export and configuration coverage or a documented maintenance snapshot boundary. Never recommend copying only a live database while ignoring WAL. Specify local-filesystem requirements and unsupported configurations.
- Provide restore-to-an-isolated-location verification, schema/integrity/foreign-key checks, counts/content/timing validation and external artifact existence checks. SQL integrity alone is not file completeness.
- Provide report-first missing/orphan reconciliation using shared path safety utilities. Never delete or relocate files merely because they lack a database reference.
- Define rollback before SQLite-only writes and after new jobs/edits. Code rollback alone is unsafe after divergence; implement and test reconciliation/export if claiming it, otherwise clearly document the stop-and-reconcile boundary and limitations. Do not promise zero-loss rollback without evidence.
- Produce machine-readable validation reports and human summaries with actionable blockers and clear exit status. Keep research content, credentials, backups and runtime database files out of Git and logs/reports where unnecessary.

## Ownership and exclusions

Own agreed operational CLI/tooling, runbooks and synthetic backup/restore/cutover rehearsal tests. Reuse importer, repositories and storage interfaces; coordinate application changes rather than duplicating authority logic.

No actual production cutover, live-data access, service restart, merge/deploy, destructive cleanup, automatic relocation, permanent dual writes, new search/indexing, model/GPU changes or unreviewed schema redesign.

## Acceptance

- Rehearse preflight/import/validation/authority selection on temporary synthetic datasets with explicit writes-disabled assumptions.
- Backup and isolated restore preserve required database relationships, Thai/Unicode transcript content, timings, revisions, dictionaries and referenced files.
- Missing/corrupt/unavailable database and missing artifact cases fail/report clearly; legacy detection cannot silently hide existing data.
- Reconciliation is report-only by default and cannot remove shared recordings or unreferenced files.
- Runbook includes configuration/root mappings, process count, queued/interrupted work policy, exact operator gates, smoke-test checklist and rollback boundaries.
- Report actual test commands/results/skips, supported platforms/filesystems and operational limitations. Mocked tests are not storm1 validation.

## Handoff and safety

Report branch/head SHA, tools/runbooks, authority and consistency decisions, actual tests/skips, remaining blockers and exact later operator actions. Keep draft. Do not merge, deploy, migrate live data, upload interviews/backups, delete files or restart services. Each live operation requires separate operator approval.
