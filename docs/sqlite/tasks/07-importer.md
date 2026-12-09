# SQLite task 07: idempotent legacy importer

Status: task scaffold only; implementation not started.
Integration/PR base: feature/sqlite
Task branch: task/sqlite-07-importer
Dependencies: approved contracts and tasks 02-06 (PRs #17-22).

## Agent instructions

Read docs/sqlite-migration-plan.md, approved audit/contracts, scanner record/report formats and repository interfaces. Update from feature/sqlite after prerequisites are integrated. Implement only explicit, non-destructive import into SQLite. Keep draft.

## Scope

- Consume task 06 normalized records through the agreed repositories, without duplicating legacy parsing.
- Import recordings, public job IDs, execution attempts/settings, transcript revisions, speakers, dictionaries and artifact references in place.
- Preserve original timestamps, Unicode/Thai, word timings, edited content and unknown recovery metadata. Do not fabricate unavailable original transcripts or execution provenance.
- Implement provenance, source fingerprints, checkpoints and idempotent transaction boundaries. Checkpoints must commit atomically with corresponding imported data.
- Resume interrupted imports without duplication; detect changed legacy inputs and require explicit reconciliation for conflicts rather than overwriting SQLite edits.
- Apply approved conflict rules; quarantine/report ambiguous records without losing valid independent records.
- Provide explicit dry-run/apply/resume CLI behavior, human and machine reports, and post-import count/reference/content/timing validation.
- Detect source changes during a scan/import and fail/report inconsistent inputs; document the final cutover requirement to stop legacy writes.

## Ownership and exclusions

Own importer orchestration, provenance/checkpoint integration, explicit CLI and focused tests at approved paths. Reuse shared schema, repositories, scanner and artifact utilities; coordinate any interface changes.

No automatic startup import, backend activation, live-data migration, legacy file mutation/deletion/relocation, checksum deduplication, production scanning or service changes. Reports/backups/destination DB must not overwrite legacy sources.

## Acceptance

- Repeating unchanged imports produces no duplicate jobs, runs, revisions, dictionary entries or artifact references.
- Interrupted imports resume consistently; rolled-back records cannot be falsely checkpointed.
- Changed sources and existing SQLite edits trigger explicit safe outcomes.
- Public IDs, timestamps, transcript/edit content, timing and dictionary semantics match synthetic source fixtures.
- Unindexed jobs and valid records alongside malformed/conflicting ones are handled according to contracts, with accurate partial results.
- Source files remain unchanged; missing/unmappable artifacts are reported honestly.
- Validation identifies mismatches rather than claiming success based only on row counts.
- Synthetic temporary-database/filesystem tests cover repeat/resume/failure injection/source changes/conflicts and platform limits.

## Handoff

Report head SHA, exact CLI usage, transaction/checkpoint policy, validation examples, actual tests/skips, limitations and cutover blockers. Do not merge, deploy, run against live data, restart services, or claim production migration is complete.
