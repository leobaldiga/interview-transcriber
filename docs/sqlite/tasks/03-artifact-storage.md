# SQLite task 03: artifact-storage
Status: task scaffold only; implementation not started.
Supersedes: docs/sqlite/tasks/03-artifact-storage.md as written at c082af7 (pre-contract-rewrite).
Integration base for this proposal: feature/sqlite @ ef1fb74 (PR #17 merged).
Task branch: task/sqlite-03-artifact-storage   PR: #19   (branch and PR numbers retained)
Depends on: 02     Blocks: 06, 08, 09, 10

## Scope

- `storage/paths.py`: configured storage-root identifiers, root-relative artifact paths, and external legacy-root mapping through explicit operator mappings only.
- `storage/files.py` and `ArtifactService.prepare`: filesystem-only preparation that commits nothing; staging with `O_EXCL`, fsync, and no-clobber publication (staging → O_EXCL → fsync → no-clobber move; contracts.md §5.1–5.3).
- Hashing of published artifacts.
- Report-only orphan/missing-file detection helpers: leftovers are reported and reconciled, never deleted.
- Physical-cleanup FILE primitives: delete these paths when a caller that holds authorization asks; they never authorize deletion themselves.

## Ownership and exclusions

Owns `storage/paths.py`, `storage/files.py`, `ArtifactService.prepare`, and focused tests.

This task supplies bytes and paths; it drives NO repository command and performs NO authorization. The repository commands that attach prepared artifacts (`attach_artifacts`, `finalize_success`) are provided by task 04.

Deletion authorization is task 04's gate (`authorize_deletion`; contracts.md §5.4), and execution policy is tasks 11/12. Physical cleanup in task 03 means "delete these paths when a caller that holds authorization asks"; it must never decide that deletion is allowed.

Excludes: database schema/migrations (task 02), shared declarations (task 02 — `PreparedArtifact` is imported from 02), the importer (task 07), export rendering/repair (task 10), worker/process handling (task 09). No arbitrary request-supplied filesystem paths are accepted.

## Boundaries inherited from the contracts

- Unique immutable destinations and the two-layer sequence: contracts.md §5.1–5.2. `ArtifactService.prepare` writes bytes and commits nothing; exactly one Repository unit of work (task 04) commits. Nested or independent commits are prohibited.
- §5.4: superseded and older-generation artifacts are retained while Q9 is open; promotion authorizes nothing; cleanup requires an explicit recorded authorization.
- §4.6: reconciliation is report-first — absence of references is never deletion authority.
- No deletion authority derived from supersession (Q9).

## Acceptance

- `O_EXCL` staging, fsync, and no-clobber publication are tested; destination collisions and publication failures have documented, tested recoverable outcomes; no atomicity is promised across filesystems or between files and SQL transactions.
- Hashing round-trips; configured roots and explicit external-root mappings round-trip without persisting host-specific absolute paths; traversal, absolute-path injection, and root-escape attempts fail with the agreed diagnostics.
- Legacy files can be inspected without mutation or relocation.
- Orphan/missing reporting is report-only: no test deletes, moves, or alters files through these helpers.
- No row is ever written by this task, and no deletion decision is made here.
- Synthetic temporary-filesystem tests; platform/symlink limitations explicitly skipped or tested; no GPU, public network, or sensitive interview data.

## Open decisions affecting this task

- Q3/Q4 — max audio size / retention period and deployment storage roots: affects staging, artifact limits, and root mapping; does not block this task's start.
- Q9 — retention policy for superseded artifact generations: until decided, §5.4 retains them and promotion authorizes nothing; blocks retention execution (task 12), not task 03's acceptance.
- Q10 — recording-deletion UI surface: §4.4 defines the protocol, exposure is undecided; affects only how cleanup primitives are exposed, not their semantics.

## Handoff

Not started. At completion report: head SHA recorded on draft PR #19; delivered interfaces (`paths.py`, `files.py`, `ArtifactService.prepare`, cleanup primitives); path/security decisions; failure semantics; actual tests/skips; limitations. Do not merge, deploy, physically relocate legacy data, or claim DB/file transactions are jointly atomic.
