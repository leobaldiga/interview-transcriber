# SQLite task 08: legacy adapter and application storage seam

Status: task scaffold only; implementation not started.
Integration/PR base: feature/sqlite
Task branch: task/sqlite-08-app-storage-seam
Dependency: task 01 approved audit/contracts (PR #17). Can run alongside foundation modules after contract approval.

## Agent instructions

Read docs/sqlite-migration-plan.md and the approved audit/contracts. Update from feature/sqlite after task 01 is integrated. Introduce the application-facing storage boundary while preserving legacy behavior. Keep draft. Do not invent competing repository contracts.

## Scope

- Define/use the approved application storage service and explicit backend selection with safe legacy defaults.
- Adapt existing JSON persistence behind that interface without changing audited external behavior.
- Extract only the agreed persistence calls/seams from app.py; avoid unrelated route or pipeline rewrites.
- Centralize storage-error translation, backend construction and startup validation.
- Detect existing legacy data explicitly; missing/empty SQLite files must not silently erase visible history or trigger import.
- Fail clearly for unsupported or not-yet-integrated SQLite operations rather than falling back to JSON writes.
- Make authority explicit: no permanent dual writes and no mixed read/write backends within an operation.
- Keep long/blocking storage operations off the event loop under the agreed interface.
- Document which legacy behaviors are preserved and which future integration tasks remain required.

## Ownership and exclusions

Own application storage service/legacy adapter/backend selection and narrowly scoped app.py wiring approved in task 01. Publish exact changed sections and integration points for tasks 09-10 to avoid parallel app.py conflicts.

No automatic SQLite activation, production cutover/import, SQLite entity repository implementation, full job/editor/MCP rewiring, queue recovery, behavior-changing JSON cleanup, schema changes or deployment edits. Do not offer a partially implemented SQLite backend as production-ready.

## Acceptance

- Existing legacy-mode regression/contract tests pass with equivalent responses and persistence semantics.
- Backend selection/authority is explicit and deterministic.
- Missing DB plus existing legacy data produces an actionable initialization/cutover diagnostic when SQLite is explicitly requested.
- No automatic import, database creation at module import, fallback writes or dual writes.
- Storage errors map consistently without exposing sensitive paths/content unnecessarily.
- Dependency injection permits isolated tests with temporary storage/fake services.
- Unavailable SQLite integration fails safely rather than reporting false success.

## Handoff

Report head SHA, service/adapter APIs, configuration/startup behavior, exact app.py ownership boundaries, actual tests/skips, limitations and tasks 09-10 integration instructions. Do not merge, deploy, migrate live data, restart services, or claim SQLite cutover is complete.
