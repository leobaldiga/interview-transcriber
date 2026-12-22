# SQLite task 08: app-storage-seam
Status: task scaffold only; implementation not started.
Supersedes: docs/sqlite/tasks/08-app-storage-seam.md as written at c082af7 (pre-contract-rewrite).
Integration base for this proposal: feature/sqlite @ ef1fb74 (PR #17 merged).
Task branch: task/sqlite-08-app-storage-seam   PR: #24   (branch and PR numbers retained)
Depends on: 02, 03, 04     Blocks: 09

## Scope

- `storage/adapter.py`: the transitional legacy-compatibility seam that lets existing app paths read/write through the declarative storage interface while legacy files remain the authoritative data source.
- Caller preconditions at the seam: every command's preconditions are stated by its caller; the seam REQUIRES and PASSES through those caller-captured expectations (it may validate request shape) but never refreshes or rebases them onto a newer read (contracts.md §3.4). Authoritative comparison against current persisted state, conflict decisions, and the in-transaction recheck remain task 04's responsibility — task 04's commands own transactional validation; optional early rejection at the seam never replaces the repository validation.
- Presence of a catalog presentation surface (`services/catalog.py`-style) consistent with legacy semantics: it reads through the seam and presents groups/dictionaries; the underlying `groups`/`deletion_log` membership repositories and the dictionary persistence commands belong to task 04 (task 05 owns dictionary precedence policy, not the writes). Group changes must never relocate artifacts.
- Preservation of split plaintext/timed authorities through the seam (§3.6): plaintext edits and timed data remain separately served; no claim of segment-level correspondence between edited plaintext and preserved timings.
- Preservation of no-clobber publication through the seam: staging → O_EXCL → fsync → no-clobber move, using the file primitives provided by task 03.
- Explicit, deterministic backend/authority selection with safe legacy defaults; centralized storage-error translation that does not expose sensitive paths/content unnecessarily.
- Explicit detection of existing legacy data: a missing/empty SQLite file must not silently erase visible history or trigger an import; unsupported or not-yet-integrated SQLite operations fail clearly rather than falling back to JSON writes.

## Ownership and exclusions

Owns the seam module and its tests only. It does not rewire routes (that is task 09) and does not activate SQLite as the system of record. No automatic import, no production cutover, no schema changes, no behavior-changing JSON cleanup, no deployment edits; a partially implemented SQLite backend is never offered as production-ready. Repository commands and their transactions are provided by task 04 — the seam calls them and never reimplements them; artifact file primitives are provided by task 03.

## Boundaries inherited from the contracts

- §3.6: split plaintext/timed authority — the seam preserves it and makes no claim that edited plaintext is aligned with preserved timings.
- §3.4: caller preconditions are stated by callers; the seam passes those caller-stated expectations through, it does not invent new ones, and does not rebase them.
- §5.1–5.2: filesystem-first publication with the repository as the only commit; no permanent dual writes, no mixed read/write backends within an operation, and no fallback JSON writes after a SQLite failure.
- §5.2's one-owner-per-layer rule applies at the seam: preparation commits nothing.

## Acceptance

- Existing legacy-mode characterization/contract tests pass with equivalent responses and persistence semantics; backend selection and authority are explicit and deterministic.
- Seam tests prove preservation of split plaintext/timed authorities and no-clobber publication, and that caller expectations are required and passed through (with request shape validated where applicable). Seam tests must not be claimed to prove authoritative precondition enforcement, conflict decisions, or repository validation. Seam tests do not claim route rewiring or system-of-record activation.
- Missing DB plus existing legacy data produces an actionable initialization/cutover diagnostic when SQLite is explicitly requested; no automatic import and no database creation at module import.
- Storage errors map consistently; dependency injection permits isolated tests with temporary storage and fake services; unavailable SQLite integration fails safely rather than reporting false success.
- Tests use temporary storage and fake services only; no live data, no GPU, no network.

## Open decisions affecting this task

None of Q1–Q11 blocks this task's implementation. The seam stays transitional and draft: SQLite is not activated as the system of record until task 12's operator-approved cutover, and Q4 (deployment storage roots and mappings) affects root mapping at that point, not at the seam.

## Handoff

Not started. At completion report: head SHA recorded on draft PR #24; adapter/service APIs and configuration/startup behavior; exact changed app wiring sections and integration points published for tasks 09–10; actual test commands/results/skips; limitations. Do not merge, deploy, migrate live data, restart services, or claim SQLite cutover is complete.
