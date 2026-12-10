# SQLite task 07: importer
Status: task scaffold only; implementation not started.
Supersedes: docs/sqlite/tasks/07-importer.md as written at c082af7 (pre-contract-rewrite).
Integration base for this proposal: feature/sqlite @ ef1fb74 (PR #17 merged).
Task branch: task/sqlite-07-importer   PR: #23   (branch and PR numbers retained)
Depends on: 02, 04, 06     Blocks: — (12 is terminal)

## Scope

- `storage/legacy_import.py`: idempotent import from task 06's normalized scan model. The scan traversal, conflict classification and report model are provided by task 06; the importer consumes them and does not duplicate legacy parsing.
- Dry-run/report mode: dry-run is the default and read-only; apply writes only through task 04's committing repository commands — no direct transaction (contracts.md §12 entry points `inspect_legacy` / `import_legacy`, signatures as declared there).
- Every imported run row is written with `provenance='legacy_import'` (§12). Imported runs carry no live process, so they are never assigned a `worker_stopped_at_us`; a numeric PID in legacy metadata is retained as source metadata only and is never used as liveness evidence.
- Resume/repeat idempotency: import is idempotent on `(root_id, source_path, source_sha256)` and checkpoints after each record; checkpoints commit atomically with the corresponding imported data (§12) — a target, not a currently satisfiable requirement: no declared command writes `import_checkpoints`, so the owning record-plus-checkpoint transaction is `docs/sqlite/ownership-matrix.md` §6.6 open decision B and must be resolved before this acceptance item can be claimed. Resuming an interrupted import produces no duplicates; rolled-back records cannot be falsely checkpointed.
- Validation reporting: post-import count/reference/content/timing validation and the §12 report schema (version 1) with issue code/severity/message, conflicting values and per-record status. Mismatches are reported honestly; success is never claimed from row counts alone.
- Changed legacy inputs during scan/import produce a `source_changed` issue and a new reconciliation decision instead of an overwrite (§12); valid records import even when siblings are malformed.

## Ownership and exclusions

Task 07 is the IMPORTER. It does NOT own exports, export rendering, export preparation or export repair — the old contracts.md §14 row "07 — exports" is superseded by docs/sqlite/ownership-matrix.md, and those responsibilities belong to task 10.

Also excluded: the scan model (provided by task 06); the worker adapter, `finalize_success` and repository commands (provided by tasks 04/05 — the importer does not call `finalize_success` and does not act as a worker adapter, §12); connection/schema foundations (task 02). No automatic startup import, no backend activation, no live-data migration, no legacy file mutation/deletion/relocation, no checksum deduplication, no production scanning. Reports/backups/destination DB must not overwrite legacy sources.

## Boundaries inherited from the contracts

- §3.7: `legacy_import` runs are classified "cannot still write", which is how a historical job stays deletable without anyone asserting an unknown historical worker stopped. The predicate is referenced by section only; it is never restated, simplified to `current_run_id` or latest-run, and its open-run and non-queued terms are never dropped.
- §12: importer entry points, normalized record shapes (`LegacyJobRecord`, `LegacyRunRecord`, `LegacyTranscriptCandidate`, `LegacyDictionaryRecord`, `LegacyArtifactRecord`, `LegacyIssue`) and the report schema as declared there; no signature, record shape or error code is altered here.
- §5.2: import writes through the repository layer as the only commit; no nested or independently committing repository calls.
- §4.6: reconciliation is report-first; the importer reports conflicts, it does not resolve them heuristically or delete anything. Conflicts affecting identity, status, authoritative text or path require operator resolution.

## Acceptance

- Repeating an unchanged import produces no duplicate jobs, runs, revisions, dictionary entries or artifact references; interrupted imports resume consistently.
- Dry-run mode is provably read-only and produces the §12 report; apply mode is idempotent and checkpointed per record.
- Changed sources and existing SQLite edits trigger explicit safe outcomes (`source_changed` / reconciliation decision), never silent overwrite of SQLite edits.
- Public IDs, original timestamps, Unicode/Thai content, word timings and dictionary semantics match synthetic source fixtures; unindexed jobs and valid records alongside malformed/conflicting ones are handled per §12 with accurate partial results; missing/unmappable artifacts are reported honestly.
- Tests use synthetic temporary databases/filesystems built from `tests/fixtures/sqlite_contracts/legacy/` shapes; no live data, no production scanning. Tests claim import behavior only — not export behavior and not OS process lifecycle.

## Open decisions affecting this task

- Q1 — conflicting legacy TXT/JSON/SRT authority: until decided, the importer preserves and reports all candidates and sets no current revision on conflicting imports.
- Q6 — same-name upload and index/per-job conflict resolution: no heuristic may silently merge records; such conflicts are reported for operator resolution.

## Handoff

Not started. At completion report: head SHA recorded on draft PR #23; exact CLI/API usage; transaction/checkpoint policy; validation report examples; actual test commands/results/skips; limitations and cutover blockers. Do not merge, deploy, run against live data, restart services, or claim production migration is complete.
