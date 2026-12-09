# SQLite task 02: db-foundation
Status: task scaffold only; implementation not started.
Supersedes: docs/sqlite/tasks/02-db-foundation.md as written at c082af7 (pre-contract-rewrite).
Integration base for this proposal: feature/sqlite @ ef1fb74 (PR #17 merged).
Task branch: task/sqlite-02-db-foundation   PR: #18   (branch and PR numbers retained)
Depends on: task 01 contracts (merged)     Blocks: 03, 04, 06, 08 (and 12, terminal)

## Scope

- `storage/database.py`: connection management, thread/async-safe connection ownership, and the explicit transaction primitive — the BEGIN IMMEDIATE unit-of-work context manager (contracts.md §7).
- `storage/schema.py`: versioned schema creation and migrations, agreed indexes and constraints; `foreign_keys` ON for every connection.
- `storage/errors.py`: database-level error taxonomy ONLY — unavailable, locked, read-only, corrupt, unsupported-schema.
- Bounded busy handling; journal/WAL policy; the local-filesystem requirement documented.
- Deterministic `initialize()` for explicit callers: importing a module must not create a database or run a migration.

## Ownership and exclusions

Owns `storage/database.py`, `storage/schema.py`, `storage/errors.py`, and the constraint and migration tests.

Task 02 owns the TRANSACTION PRIMITIVE; it owns no transaction that spans tables. Those belong to task 04.

Excludes: every repository/entity command (provided by task 04), typed record modules (`storage/records.py` provided by task 04), application endpoints, the importer (task 07), artifact files (task 03), process handling (task 09).

Subsequent tasks request schema changes through this owner rather than editing the baseline independently.

## Boundaries inherited from the contracts

- Connection/transaction policy: contracts.md §7. Transactions stay short and are never coupled to inference, HTTP streaming, conversions or long copies.
- Foreign-key deletion rules are defined in contracts.md §2.2; task 02 enforces them, it does not redefine them.
- No-clobber publication ordering (§5.1–5.2) and the split plaintext/timed authorities (§3.3, §3.6) are constraints the schema must preserve; they are referenced here, not re-derived.

## Acceptance

- Fresh temporary databases initialize deterministically to the documented version; initialization and supported upgrades are tested, including failure rollback and repeat invocation; unsupported versions fail safely without destructive changes.
- Every connection enforces foreign keys; invalid references are rejected.
- The transaction primitive rolls back correctly; bounded busy handling is tested under lock contention.
- `initialize()` is deterministic, and importing a module has no side effects (no database creation, no migration).
- Tests use synthetic data and temporary databases; no GPU, network, or live application state.
- Tests may claim schema, constraint, migration and transaction-primitive behavior only. They must not claim OS process-lifecycle validation (task 09), repository command behavior (task 04), or filesystem publication durability (task 03).

## Open decisions affecting this task

None of Q1, Q2, Q3/Q4, Q5, Q6, Q7, Q9, Q10, Q11 blocks this task; it proceeds against the merged contracts. (Q3/Q4 affect deployment storage roots and artifact limits — downstream concerns of tasks 03/12 — not task 02's acceptance.)

## Handoff

Not started. At completion report: head SHA recorded on draft PR #18; modules/APIs delivered (`database.py`, `schema.py`, `errors.py`, migration tests); schema decisions; actual test commands/results/skips; operational limitations; downstream tasks unblocked. Do not merge, deploy, migrate production data, restart services, or claim application cutover.
