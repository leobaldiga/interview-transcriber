# SQLite task 05: transcript revisions, speakers and dictionaries

Status: task scaffold only; implementation not started.
Integration/PR base: feature/sqlite
Task branch: task/sqlite-05-transcript-repositories
Dependencies: task 01 approved contracts (PR #17) and task 02 database foundation (PR #18). Can run alongside task 04 against shared contracts.

## Agent instructions

Read docs/sqlite-migration-plan.md and the approved task-01 audit/contracts. Update from feature/sqlite after prerequisites are integrated. Implement only transcript, speaker and dictionary repositories. Do not invent competing schema or interfaces while blocked. Keep draft.

## Scope

- Implement machine-transcript ingestion, immutable revision creation, parent/current-revision relationships and deterministic segment ordering.
- Preserve original machine output separately from human edits. Do not invent a pristine original when legacy data only contains an edited result; preserve provenance honestly.
- Preserve text, Thai/Unicode, timing precision and structured word timing/confidence payloads under the approved contract.
- Implement revision-scoped speaker identities, display names, rename/merge semantics consistent with the audited editor behavior.
- Implement global/group correction dictionary rules, preserving fields, ordering and precedence.
- Enforce edit-concurrency protection using the approved revision/version contract; reject stale updates instead of silently overwriting.
- Keep related revision/segment/speaker/current-pointer updates transactional.

## Ownership and exclusions

Own transcript/speaker/dictionary repository modules and focused tests at task-01-approved paths. Use task 02 connection/schema primitives; request coordinated schema changes rather than independently changing baseline migrations. Use fixtures or approved interfaces for job/run/group prerequisites without depending on task 04 internals.

No editor/API/MCP rewiring, export-file publication, FTS/vector indexing, legacy importer, scheduler changes, live data access, or new ORM dependencies without approved justification.

## Acceptance

- Original machine revisions remain readable after edits.
- Revision ancestry/current selection is explicit and consistent; failures roll back related changes.
- Segments/words/timestamps/Thai text round-trip without lossy conversion.
- Speaker operations match audited semantics and do not alter unrelated revisions.
- Dictionary scope, ordering and precedence match legacy behavior.
- Concurrent stale edits fail clearly and cannot overwrite a newer revision.
- Focused synthetic temporary-database tests cover ingestion, revisions, rollback, speakers, dictionaries, ordering and concurrency checks.
- Application behavior remains unchanged until integration activates these repositories.

## Handoff

Report head SHA, interfaces, revision/concurrency decisions, actual tests/skips, limitations and downstream tasks unblocked. Do not merge, deploy, migrate live data, restart services, alter model/GPU settings, or claim editor integration is complete.
