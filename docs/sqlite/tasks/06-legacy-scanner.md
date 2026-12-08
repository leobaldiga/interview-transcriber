# SQLite task 06: legacy scanner and migration report

Status: task scaffold only; implementation not started.
Integration/PR base: feature/sqlite
Task branch: task/sqlite-06-legacy-scanner
Dependencies: task 01 approved audit/contracts (PR #17), and task 03 shared path utilities (PR #19). Can run alongside repository implementation once these prerequisites are integrated.

## Agent instructions

Read docs/sqlite-migration-plan.md and the approved audit/contracts. Update from feature/sqlite after prerequisites are integrated. Implement only a read-only legacy scanner, normalized import records and dry-run reporting. Do not invent competing path or import contracts. Keep draft.

## Scope

- Scan outputs/jobs.json and per-job directories/job.json, including jobs absent from a missing or incomplete global index.
- Read actual transcript/edit data, speaker labels, dictionaries, execution/settings metadata, referenced audio and exports according to the audited legacy formats.
- Preserve source provenance, original IDs/timestamps, unknown metadata and honest machine-versus-edited provenance.
- Produce deterministic normalized records for task 07 and machine-readable plus human-readable reports.
- Detect duplicate IDs, contradictory sources, malformed JSON, unknown fields, missing/unreadable files, unmappable paths and orphan directories.
- Apply approved conflict rules; mark ambiguous records for operator resolution instead of silently choosing or fabricating content.
- Continue reporting valid records when individual sources are malformed, with explicit partial-scan/error status.
- Use task 03 root/path utilities; do not follow untrusted legacy paths outside configured roots.
- Provide an explicit dry-run CLI that does not launch the application or workers.

## Ownership and exclusions

Own legacy reader/normalization/report modules, dry-run entry point and synthetic fixtures/tests at approved paths.

No SQLite writes, importer checkpoints, application wiring, automatic repairs, file moves/deletes, checksum-based deduplication, production scanning or sensitive-data upload. Reports may be written only to an explicit safe destination outside scanned source files; reject collisions with source data. Avoid dumping transcript bodies or secrets into routine diagnostics.

## Acceptance

- Sources remain byte-for-byte unchanged; no source files/directories are created, moved or deleted.
- Missing/malformed global index does not hide discoverable per-job records.
- Valid records survive alongside malformed ones, with accurate partial results.
- Conflicts, duplicate IDs, unknown fields and inaccessible/unmappable artifacts are represented explicitly.
- Thai/Unicode, timing data, speaker labels, dictionary ordering and existing edits are preserved.
- Normalized records and report schemas match task 01 and are deterministic across repeated unchanged scans.
- Tests use temporary synthetic trees, trap unexpected DB/network/worker access, and handle platform-specific permissions/symlinks explicitly.

## Handoff

Report head SHA, supported legacy formats, CLI usage, normalized/report interfaces, actual tests/skips, limitations and unresolved cases for the importer. Do not merge, deploy, scan/migrate live data, restart services, or claim import/cutover is complete.
