# SQLite task 03: portable artifact paths and file lifecycle

Status: task scaffold only; implementation not started.
Integration/PR base: feature/sqlite
Task branch: task/sqlite-03-artifact-storage
Blocked by: task 01 approved storage contracts (PR #17). Can run alongside task 02 after contract approval.

## Agent instructions

Read docs/sqlite-migration-plan.md and the approved task-01 contracts. Update from feature/sqlite once contracts are integrated. Implement only the shared artifact-path and file-lifecycle layer, using the agreed interfaces. Keep the PR draft.

## Scope

- Implement configured storage-root identifiers plus portable root-relative artifact paths.
- Preserve UPLOADS_DIR/OUTPUTS_DIR configurations and support legacy files in place.
- Map external legacy absolute paths only through explicit operator root mappings; report unmappable paths instead of fabricating relative paths.
- Resolve paths safely and reject traversal, absolute-path injection, and symlink/root escapes under the agreed threat model.
- Implement staging and safe file-publication primitives with explicit failure/cleanup ownership. Do not promise atomicity across filesystems or between files and SQL transactions.
- Provide artifact inspection and report-only missing/orphan-file reconciliation primitives.
- Keep permanent artifact locations independent of group display names.

## Ownership and exclusions

Own shared filesystem/path modules and focused tests, at paths approved by task 01. Coordinate file/DB lifecycle interfaces with the repository agents without introducing a second metadata authority.

No physical relocation of legacy data, automatic deletion or cleanup, deduplication, database schema changes, production route rewiring, model-cache mutation, or live filesystem operations. Do not accept arbitrary request-supplied filesystem paths.

## Acceptance

- Configured roots and explicit external-root mappings round-trip without persisting host-specific absolute paths.
- Traversal/root escapes and invalid root IDs fail with agreed diagnostics.
- Legacy files can be inspected without mutation or relocation.
- Publication failures and destination collisions have documented, tested recoverable outcomes.
- Reconciliation reports do not delete, move, or alter files.
- Group changes do not affect permanent artifact identifiers/locations.
- Synthetic temporary-filesystem tests cover supported Windows/POSIX path behavior; symlink/platform limitations are explicitly skipped or tested.
- No GPU, public network, or sensitive interview data required.

## Handoff

Report head SHA, delivered interfaces, path/security decisions, failure semantics, actual tests/skips, and limitations. Identify downstream scanner, importer and application integration tasks unblocked. Do not merge, deploy, migrate live data, restart services, or claim DB/file transactions are jointly atomic.
