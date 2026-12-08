# SQLite task 09: jobs, groups, audio and pipeline integration

Status: task scaffold only; implementation not started.
Integration/PR base: feature/sqlite
Task branch: task/sqlite-09-job-integration
Dependencies: approved contracts plus task 03 artifact utilities (PR #19), task 04 job repositories (PR #20), and task 08 application storage seam (PR #24); transitive database foundation required.

## Agent instructions

Read docs/sqlite-migration-plan.md, approved contracts and prerequisite interfaces. Update from feature/sqlite after prerequisites are integrated. Implement only the agreed job/audio/pipeline integration. Coordinate app.py ownership with task 10; do not make competing storage abstractions. Keep draft.

## Scope

- Connect submission, listing/detail, status, groups, audio playback, worker-result ingestion, cancellation and deletion to the application storage service.
- Preserve public response contracts, immutable submitted model/compute settings, actual execution metadata and existing worker isolation/device routing.
- Register uploads and generated artifacts through the shared staging/publication layer; persist references and meaningful state transitions through repositories.
- Keep group membership independent of permanent file paths.
- Preserve single-host processing/GPU serialization and current scheduling semantics; persist state without enabling automatic restart replay.
- Handle worker failure/cancellation and file-publication failures without falsely completed jobs or silent data loss.
- Preserve playback range requests and safe artifact download resolution.
- Implement agreed deletion policy with shared-recording reference protection and explicit cleanup failure states.

## Ownership and exclusions

Own agreed job/group/audio routes and pipeline storage integration, plus contract/integration tests. Publish changed app.py sections and extension points for task 10. Coordinate canonical transcript ingestion through approved interfaces; do not activate an incomplete SQLite job path that discards worker results. If transcript implementation is needed, declare the additional prerequisite rather than fabricate it.

No editor/speaker/dictionary/MCP transcript rewiring, FTS, automatic queue replay, physical legacy relocation, automatic cutover/import, schema redesign, model-loading changes or live deployment operations. Preserve safe backend defaults and never fall back to JSON writes after a SQLite failure.

## Acceptance

- Agreed legacy/SQLite endpoint contracts pass; intentional differences require explicit documentation/review.
- Job lists use bounded queries without loading every transcript.
- Playback/range/download references remain valid and root-safe.
- Worker failures/cancellation cannot produce false completion or overwrite newer terminal state.
- Accepted settings remain unchanged by later defaults.
- Group moves do not relocate artifacts; shared originals survive deletion of another referencing job.
- File/DB failure injection leaves recoverable reported states, not fabricated atomicity.
- Tests use synthetic audio/files and fake workers; no GPU/network/live data required.

## Handoff

Report head SHA, wired operations and remaining blocked operations, app.py ownership, actual tests/skips, limitations and prerequisites for tasks 10-12. Do not merge, deploy, migrate live data, restart services, enable recovery replay or claim full cutover readiness.
