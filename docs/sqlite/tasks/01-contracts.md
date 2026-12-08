# SQLite task 01: persistence audit and contracts

Status: audit, contracts, fixtures and characterization tests delivered;
characterization and full suite executed and passing. Remains draft pending
contract review.
Integration branch: feature/sqlite
Task branch: task/sqlite-01-contracts
PR base: feature/sqlite
Dependencies: none. This task must be reviewed before dependent implementation begins.

## Agent instructions

Read docs/sqlite-migration-plan.md and inspect the latest repository state. Complete this narrowly scoped task on this branch and update its draft PR. Do not merge, deploy, migrate live data, restart services, assign other agents, or alter unrelated model-loading work.

## Scope

Audit all persistence reads/writes: uploads and conversions; job metadata, queue, status, cancellation, retries and deletion; transcript generation and human edits; speaker operations; exports; groups; dictionaries; any existing chat/analysis data; MCP search and retrieval; temporary files and cleanup. Identify actual current behavior, not assumed features.

Document each data type's location, reader/writer functions, authoritative representation, duplication/conflict risks, retention/deletion semantics, API/MCP consumers, and proposed migration destination. Trace editor persistence in particular so original machine content and later edits are not confused.

Define the shared contracts for subsequent independent agents:
- schema and entity relationships, keys, constraints, indexes, timestamp precision and revision semantics;
- repository method signatures, record types, pagination and error contracts;
- connection and transaction ownership and blocking/async boundaries;
- root-identifier plus relative-path representation and external-root mapping;
- file publication/deletion lifecycle interfaces;
- durable job/run state transitions and supported process count;
- normalized legacy import records, provenance/checkpoint format, conflict rules and report schema;
- public API/MCP compatibility fixtures and authority/cutover rules.

Choose concrete proposed module/file ownership for subsequent tasks. Keep this PR limited to documentation, dependency-free contract declarations if useful, synthetic fixtures, and characterization tests. Do not implement SQLite repositories or rewire production behavior.

## Deliverables

- docs/sqlite/persistence-audit.md with source references.
- docs/sqlite/contracts.md with schema, signatures, relationships and decisions.
- Synthetic legacy fixtures and representative API-response examples in an appropriately named test fixture directory.
- Explicit unresolved questions/blockers and dependency/ownership notes for tasks 02-12.

## Acceptance

- Every persisted data type has an identified owner and migration destination.
- Canonical transcript/edit representation is established from source.
- Subsequent tasks have exact compatible interfaces, not independent competing designs.
- Conflicting or ambiguous legacy records have an explicit reporting/resolution policy.
- No production behavior changes or sensitive data are introduced.
- Existing relevant tests and new characterization tests run; report actual results and limitations.

## Handoff

Return head SHA, audit findings, contract decisions, tests run, unresolved questions and downstream tasks unblocked. Keep the PR draft until contract review. Do not mark the audit complete merely because this task brief exists.
