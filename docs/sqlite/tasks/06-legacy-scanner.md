# SQLite task 06: legacy-scanner
Status: task scaffold only; implementation not started.
Supersedes: docs/sqlite/tasks/06-legacy-scanner.md as written at c082af7 (pre-contract-rewrite).
Integration base for this proposal: feature/sqlite @ ef1fb74 (PR #17 merged).
Task branch: task/sqlite-06-legacy-scanner   PR: #22   (branch and PR numbers retained)
Depends on: 02, 03     Blocks: 07

## Scope

- `storage/legacy_scan.py`: read-only traversal of `jobs.json` plus per-job directories, including jobs absent from a missing or incomplete global index (unindexed jobs).
- Conflict classification: duplicate IDs, contradictory sources, malformed JSON, unknown fields, missing/unreadable files, unmappable paths, and orphan directories.
- The normalized scan/report model that the importer (task 07) consumes: deterministic normalized records plus machine-readable and human-readable reports.
- Honest provenance: source provenance, original IDs/timestamps, unknown metadata, and machine-versus-edited provenance are preserved, never fabricated.
- Ambiguous records are marked for operator resolution instead of silently choosing or fabricating content; valid records continue to be reported when individual sources are malformed, with explicit partial-scan/error status.

## Ownership and exclusions

Owns the legacy reader/normalization/report module, the dry-run scan entry point, and synthetic fixtures/tests. The legacy record types (`LegacyJobRecord`, `LegacyRunRecord`, `LegacyTranscriptCandidate`, `LegacyDictionaryRecord`, `LegacyArtifactRecord`, `LegacyIssue`) are declared by task 02 and merely used here; task 06 declares none of them. It imports them from 02 and depends on 02 and 03 — 03 supplies the path/root resolution its scan uses.

Non-destructive: no app-state writes, no deletion, no migration, report-only. Reports may be written only to an explicit safe destination outside scanned source files, rejecting collisions with source data.

Excludes: SQLite writes and importer checkpoints (task 07), application wiring, automatic repairs, file moves/deletes, checksum-based deduplication, production scanning, sensitive-data upload. Path/root utilities are provided by task 03; untrusted legacy paths outside configured roots are not followed. No worker launcher: the dry-run CLI does not launch the application or workers.

## Boundaries inherited from the contracts

- §12: legacy importer contract — the scan model must match the declared normalized import records; task 07 owns import behavior, task 06 owns only the scan.
- §8: file/path lifecycle — scanning uses task 03's root/path utilities and stays within configured roots.
- §4.6: reconciliation is report-first — scan output reports findings; it never acts on them.
- §3.7: `provenance='legacy_import'` runs can never still write; the scan records provenance honestly so task 07's run rows inherit it.
- Caller preconditions and report-only reconciliation: the scanner reports; it does not authorize or perform cleanup.

## Acceptance

- Sources remain byte-for-byte unchanged; no source files or directories are created, moved, or deleted; tests trap unexpected DB/network/worker access.
- A missing or malformed global index does not hide discoverable per-job records; unindexed jobs are traversed and reported.
- Valid records survive alongside malformed ones, with accurate partial-scan/error status.
- Conflicts, duplicate IDs, unknown fields, and inaccessible/unmappable artifacts are represented explicitly for operator resolution.
- Thai/Unicode, timing data, speaker labels, dictionary ordering, and existing edits are preserved in the normalized records.
- Normalized records and report schemas match task 01's declarations and are deterministic across repeated unchanged scans.
- Tests use temporary synthetic trees; platform-specific permissions/symlinks are handled or skipped explicitly; no GPU, public network, or sensitive interview data.

## Open decisions affecting this task

- Q1 — conflicting legacy TXT/JSON/SRT authority: the scanner classifies and reports all conflicting authorities; resolution policy is undecided and no heuristic may silently merge records.
- Q6 — same-name upload and index/per-job conflict resolution: blocks task 12 (cutover); until decided, the scanner marks ambiguous records for operator resolution.

## Handoff

Not started. At completion report: head SHA recorded on draft PR #22; supported legacy formats; CLI usage; normalized/report interfaces; actual test commands/results/skips; limitations and unresolved cases for the importer. Do not merge, deploy, scan or migrate live data, restart services, or claim import/cutover is complete.
