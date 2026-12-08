# SQLite task 01: persistence audit and contracts

Status: audit, contracts, typed record declarations, fixtures and route
characterization tests delivered; **revised to close contract-review findings
1–5** (deletion protocol, publication safety, ownership/concurrency invariants,
typed shared records, real route characterization). Focused and full suites
executed and passing. Remains draft pending renewed contract review.
Integration branch: feature/sqlite
Task branch: task/sqlite-01-contracts
PR base: feature/sqlite
Dependencies: none. This task must be reviewed before dependent implementation
begins. Task 02 is blocked on that review, not on missing definitions.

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

Head SHA: recorded on draft PR #17 (branch `task/sqlite-01-contracts`); the task
branch head is the deliverable, and the exact SHA is quoted in the PR body rather
than here so this file cannot disagree with the commit that contains it.

### Contract-review resolution

| Finding | Resolution | Where |
|---|---|---|
| 1 — deletion vs. cleanup contract incompatible; cascade destroys retained paths; recordings have no deletion lifecycle | Cascading metadata deletion removed entirely. Chosen protocol: **durable tombstones** (`jobs.deletion_state='cleanup_pending'`, artifacts `delete_pending` → `deleted` with paths retained). Explicit ordering authorization → physical cleanup → final metadata removal; per-artifact idempotent retry; already-missing files count as success; crash table for every stage; separate recording-deletion protocol with reference re-check inside `BEGIN IMMEDIATE` as the race boundary; terminal worker confirmation before cleanup; report-first reconciliation (no deletion on mere absence of references); explicit FK deletion-rule table. | `contracts.md` §2.2, §4.1–4.6 |
| 2 — “atomic replace then commit” can leave old metadata pointing at new bytes | Unique immutable destination per generation (`jobs/<public_id>/<revision_id>/<kind>-g<gen>-<id>.<ext>`, `UQ(root_id,relative_path)`); bytes staged/renamed outside the transaction; single `BEGIN IMMEDIATE` promotion of artifact rows + `current_revision_id`; failure table for staging, partial multi-file rename, DB commit, and post-commit cleanup; referenced-vs-orphan distinction; metadata-based resolution for preview/download so durable files need not use mutable legacy names. | `contracts.md` §5.1–5.5 |
| 3 — ownership and optimistic edit concurrency undefined | Invariant/enforcement table (which rules are SQL composite FKs vs. repository validation); parent revisions may cross runs within one job, never across jobs; `current_run_id`/`current_revision_id` decoupled so failed newer attempts do not steal selection; three-state precondition (`UNSET` vs. explicit `None` vs. id); `Conflict{code:'stale_revision', current}`; conflicting child revision rolled back, not retained; whole edit in one short transaction. | `contracts.md` §3.1–3.4 |
| 4 — shared record/service contracts incomplete | Dependency-free typed declarations for jobs/runs/revisions/segments/speakers/artifacts/dictionary/import/paging/errors plus explicit allowed-transition matrix, atomic acceptance operation, and enqueue-failure behavior; service interfaces with per-task ownership for tasks 02–10. | `docs/sqlite/records.md`; `contracts.md` §6, §9.1–9.2, §14 |
| 5 — fixture consistency test did not prove real API behavior | Tests split into explicitly labelled `SYNTHETIC FIXTURE SHAPE` and `ROUTE CHARACTERIZATION` scopes; route tests drive job detail, words, manual save, speaker rename, speaker merge, preview/download and recorded 400/404 bodies through `TestClient` with storage redirected to a temp root before startup; no persistence mocking; Thai text, word order, speaker labels and full float timing preserved; drift proven to fail by mutation. | `tests/test_sqlite_contracts.py`; `tests/fixtures/sqlite_contracts/api/`; `contracts.md` §13 |

Additional discrepancies reconciled while revising: dictionary `scope_key`
uniqueness replaced with `scope_kind`+`group_id` and two partial indexes (a
single nullable composite key cannot make global rows unique in SQLite);
`current_*` pointer FKs are `NO ACTION DEFERRABLE` rather than `SET NULL` (a
composite `SET NULL` would try to null `public_id`); `artifacts.job_id` is
constrained to equal its run's job; at most one open attempt per job is a partial
unique index; text-only revisions keep `GET /api/words/{id}` at today's
`404 "Word data not found"` instead of inventing an empty-words payload.

### Tests run

```
cd /opt/data/repos/interview-transcriber
.venv/bin/python -m pytest tests/test_sqlite_contracts.py -v   # 8 passed, 3 warnings, 0.23s
.venv/bin/python -m pytest tests/ -q                          # 261 passed, 4 warnings, 4.03s
```

Python 3.14.7, pytest 9.2.0, FastAPI 0.165.2, Linux. Warnings are pre-existing
deprecations (`on_event`, `starlette.testclient`/`httpx2`,
`pydantic_settings`). No base-branch baseline was re-captured in this revision;
the earlier `feature/sqlite` measurement (253 passed with venv; 252 + 1 skip for
`no worker interpreter in sandbox` without it) stands as prior evidence only.
These runs validate source-level contracts and route behavior; they say nothing
about migration correctness, crash safety, filesystem durability, backup/restore,
or deployment regression-freedom.

### Still requires operator/product decisions

Q1 conflicting legacy transcript authority; Q2 text-only vs. structured editor
after cutover; Q3 size/retention limits; Q4 deployment storage roots; Q5
queued-job restart policy; Q6 same-name upload and index/per-job conflict
resolution; Q7 no tested backup/restore procedure (blocks cutover); Q8 WAL/NFS
validation; Q9 superseded artifact retention count; Q10 recording-deletion UI
surface. See `contracts.md` §15.

### Downstream

Unblocked once this revision is reviewed: 02 (schema/repository), 03 (importer —
needs 02), 04 (media roots/files), 05 (jobs/queue), 06 (transcript revisions), 08
(groups/dictionaries). Blocked on their upstream tasks as usual: 07 (needs 05,
06), 09 (needs 05–08), 10 (needs 09), 11 (operations), 12 (cutover — also blocked
on Q1/Q6/Q7 and explicit operator approval). Keep the PR draft until renewed
contract review. Do not mark the audit complete merely because this task brief
exists.
