# SQLite task 11: queue durability and restart recovery

Status: task scaffold only; implementation not started.
Integration/PR base: feature/sqlite
Task branch: task/sqlite-11-queue-recovery

## Prerequisites

Read docs/sqlite-migration-plan.md and the approved audit/contracts from task 01 (#17). Depend on task 04 job/run repositories (#20), task 08 application storage seam (#24), task 09 pipeline integration (#25), and their transitive prerequisites. Coordinate shared app.py ownership with task 10 (#26). Update from feature/sqlite once prerequisite interfaces are integrated; do not treat scaffold PRs as implemented dependencies.

## Scope

- Persist accepted pending work and immutable submitted settings before acknowledging acceptance; define the acceptance/enqueue failure boundary.
- Use approved job/run transition contracts for queued, running, completed, failed, cancellation requested, canceled and interrupted work. Preserve public API compatibility or explicitly seek review for changes.
- Define an explicit operator-visible policy for restoring queued work after restart. Mark interrupted attempts honestly; do not imply mid-audio resume without checkpoints.
- Prevent duplicate dispatch and late/stale attempt completion from overwriting newer results or successful terminal states. Specify claim/attempt identity and transition guards using shared repository interfaces.
- Preserve cancellation/retry semantics and immutable settings across attempts, including cancellation racing with completion or restart.
- Preserve single-host GPU serialization. Document and enforce the supported application process/scheduler count; SQLite alone does not make multiple in-memory schedulers safe. Fail clearly for unsupported configurations rather than adding distributed scheduling.
- Keep ML workers isolated from database writes. Never hold a transaction during inference, conversion, streaming or long file operations.
- Use bounded meaningful transition diagnostics rather than persisting every poll or live segment.

## Ownership and exclusions

Own agreed scheduler/startup recovery and cancellation/retry integration with repository-backed state. Coordinate app.py edits with tasks 09 and 10; do not duplicate their ingestion or storage authority.

No distributed processing, new inference engine, model/GPU configuration changes, checkpoint-based audio resume, automatic live deployment recovery, importer/cutover, schema redesign without review, or unrelated UI/search work.

## Acceptance

- Synthetic restart tests prove the documented queued-work policy and honest interruption of active attempts.
- Accepted work/settings survive restart; failed acceptance is not reported as durable success.
- Duplicate scheduling, stale completion, retry and cancellation races cannot silently corrupt authoritative state.
- Single-host execution serialization and supported server process count are documented and tested where practical.
- Database unavailability/contention and dispatch failures produce bounded, explicit outcomes with no fallback JSON authority.
- Tests use temporary databases/files and fake workers; report actual commands, results, skips and platform limits.

## Handoff and safety

Report branch/head SHA, transition and restart policies, integration points, actual tests/skips, limitations and cutover blockers. Keep the PR draft. Do not merge, deploy, migrate live data, restart services, access real interviews, or claim real GPU/deployment validation from mocked tests.
