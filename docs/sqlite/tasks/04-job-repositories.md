# SQLite task 04: job, recording, run and group repositories

Status: task scaffold only; implementation not started.
Integration/PR base: feature/sqlite
Task branch: task/sqlite-04-job-repositories
Dependencies: task 01 approved contracts (PR #17) and task 02 database foundation (PR #18).

## Agent instructions

Read docs/sqlite-migration-plan.md and the approved contracts. Update from feature/sqlite after prerequisites are integrated. Implement only repository-level behavior for recordings, jobs, runs, groups and significant job events. Keep draft; do not invent competing schema or interfaces while blocked.

## Scope

- Implement the agreed repository methods and record/error types over task 02's connection/transaction layer.
- Preserve existing public job IDs and immutable submitted settings, including model and compute snapshots.
- Support one recording referenced by multiple jobs and execution attempts, with distinct run status/error/execution metadata.
- Implement deterministic paginated/filterable job summaries without fetching transcript bodies.
- Store group membership logically; renaming/moving groups must not relocate artifacts.
- Enforce agreed state transitions and atomic related metadata updates; append meaningful job events, not every poll/log line.
- Implement metadata-level deletion/reference checks that prevent deleting shared recording references unsafely. Coordinate interfaces for later staged filesystem cleanup without performing it here.

## Ownership and exclusions

Own job/recording/run/group/event repository modules and focused tests, at task-01-approved paths. Use the existing schema; request coordinated migrations through task 02's owner if gaps arise.

No app.py/endpoint rewiring, scheduler/restart replay, transcript/speaker/dictionary repositories, legacy importer, physical file deletion/relocation, automatic deduplication, or production data access.

## Acceptance

- Multiple jobs/runs share one recording without accidental duplication or cascade deletion.
- Public IDs, settings and execution-attempt history round-trip accurately.
- Invalid state transitions fail clearly and related updates roll back together.
- Group changes do not alter file locations.
- Pagination has stable ordering/tie-breakers and bounded queries; summaries do not load transcripts.
- Recording-reference checks prevent unsafe deletion.
- Synthetic temporary-database tests cover CRUD, constraints, ordering, filtering, state changes, rollback and error behavior.
- Legacy application behavior is unchanged until integration tasks activate the repositories.

## Handoff

Report head SHA, implemented interfaces, transaction/deletion semantics, actual tests/skips, limitations and downstream tasks unblocked. Do not merge, deploy, migrate live data, restart services, or change GPU/model-loading settings.
