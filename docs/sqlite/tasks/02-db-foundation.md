# SQLite task 02: connection and schema foundation

Status: task scaffold only; implementation not started.
Integration/PR base: feature/sqlite
Task branch: task/sqlite-02-db-foundation
Blocked by: task 01, persistence audit and approved contracts (PR #17).

## Agent instructions

Read docs/sqlite-migration-plan.md and the approved contracts from task 01. Update this branch from feature/sqlite after those contracts are integrated. Do not invent competing schema or repository interfaces while blocked. Implement only this task and keep its PR draft.

## Scope

- Implement SQLite connection management and explicit transaction primitives using the approved dependency choice.
- Implement versioned schema creation/migrations, constraints, foreign keys and agreed indexes.
- Enable foreign_keys on every connection and define thread/async-safe connection ownership.
- Configure bounded busy handling and the approved journal policy; document local-filesystem/WAL requirements.
- Expose stable database error behavior for unavailable, locked, read-only, corrupt and unsupported-schema cases.
- Provide deterministic initialization for explicit callers; importing modules must not create a database or trigger migration.
- Keep transactions short. Never couple them to inference, HTTP streaming, conversions or long copies.

## Ownership and exclusions

Own database connection/schema/migration modules and their focused tests, at paths approved by task 01. Coordinate ownership of migrations; subsequent repository tasks must request schema changes rather than edit the baseline independently.

Do not edit application endpoints, implement entity repositories, build the legacy importer, activate SQLite, change worker dependencies, or modify live files/settings.

## Acceptance

- Fresh temporary databases initialize deterministically to the documented version.
- Initialization and supported upgrades are tested, including failure rollback and repeat invocation.
- Unsupported versions fail safely without destructive changes.
- Every connection enforces foreign keys; invalid references are rejected.
- Transaction rollback and bounded lock contention are tested.
- Connection ownership is safe for the intended application concurrency model.
- Tests use synthetic data and temporary databases, require no GPU/network, and collect portably on supported platforms.
- Legacy application startup/behavior remains unchanged.

## Handoff

Report head SHA, modules/APIs delivered, schema decisions, actual test commands/results/skips and operational limitations. Identify downstream tasks unblocked. Do not merge, deploy, migrate production data, restart services, or claim application cutover is complete.
