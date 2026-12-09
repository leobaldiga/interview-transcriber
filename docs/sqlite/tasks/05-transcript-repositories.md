# SQLite task 05: transcript-repositories
Status: task scaffold only; implementation not started.
Supersedes: docs/sqlite/tasks/05-transcript-repositories.md as written at c082af7 (pre-contract-rewrite).
Integration base for this proposal: feature/sqlite @ ef1fb74 (PR #17 merged).
Task branch: task/sqlite-05-transcript-repositories   PR: #21   (branch and PR numbers retained)
Depends on: 04 — for storage/records.py declarations, the storage/repository.py transaction and its private in-transaction insertion primitives (_insert_revision_row, _insert_segment_rows, _insert_speaker_rows), and the committing commands.     Blocks: 10 — the dependency runs one way: task 04 does not depend on this task; task 05 consumes task 04's interface (the record declarations, the transaction and the private insertion primitives) and never the reverse.

## Scope

This task owns the LATER domain behavior that is NOT required for task 04's commands to be complete and testable. All of it lives in `storage/repository_transcripts.py` and is non-committing by construction.

- Speaker rename/merge semantics, consistent with the audited editor behavior (contracts.md §10: rename/merge operates on the timed revision and creates a child revision with parent ID).
- Dictionary scope repositories (global/group correction dictionaries; contracts.md §11), preserving fields, ordering, and precedence.
- The three-state `stale_revision` / `expected_current_revision` precondition verdict functions (contracts.md §3.4): they return verdicts only — they never open or commit a transaction, and the committing command that consumes them (`commit_edit_revision`, `select_revision`) stays with task 04.
- Richer/standalone revision construction consumed by task 10's integration.
- Reuse/extension of task 04's private primitives (`_insert_revision_row`, `_insert_segment_rows`, `_insert_speaker_rows`). Those remain task 04's private in-transaction helpers; this task never redeclares them and never wraps them in a transaction of its own.

## Ownership and exclusions

Task 05 explicitly does NOT own `commit_edit_revision`, `select_revision`, or `finalize_success` as COMMANDS — those entry points and their transactions belong to task 04. All row writes happen inside task 04's BEGIN IMMEDIATE: every helper here is non-committing and may never open a transaction or commit. Presenting these helpers to a command is task 04's job and the commit is task 04's alone; the helpers are called inside task 04's transaction and must never be callable as a command (contracts.md §5.2).

Excludes: `storage/records.py` (single owner is task 04), connection/schema/error foundations (task 02), route/API wiring and MCP parity (task 10, not this task), the export path — rendering/preparation/repair (task 10), the OS process lifecycle adapter (task 09), the importer (task 07), FTS/vector indexing, scheduler changes, live data access.

## Boundaries inherited from the contracts

- §3.2: parent revisions may cross runs within one job, never across jobs.
- §3.3: `current_run_id` / `current_revision_id` / `timed_revision_id` pointer semantics; a failed newer attempt does not steal selection.
- §3.4: edit-concurrency contract — three-state precondition (`UNSET` vs explicit `None` vs id); `Conflict{code:'stale_revision', current}`; stale updates are rejected, never silently overwritten. This task evaluates and returns verdicts only; the transaction that consumes them belongs to task 04 (§3.4a step 2, §3.4b step 2).
- §3.6: split plaintext/timed authorities preserved; no claim of segment-level correspondence between edited plaintext and preserved timings.
- §5.2: two layers, one owner per layer; task 05's helpers never commit and never open a transaction; task 04's repository is the only commit.
- §10: transcript revision contracts, including the two situations of §10.1 (genuinely TXT-only job vs timed job with a plaintext edit).
- §11: dictionary scope is two explicit columns (`scope_kind`, `group_id`), never a sentinel string; precedence is group-over-global with `ordinal` giving a stable order; group deletion is RESTRICTed while dictionary rows exist.

## Corrections to the superseded draft (historical)

Recorded so the change stays reviewable rather than silently removed:

- The superseded brief declared a dependency on task 04, while the superseded 04 brief demanded this task's builders/inserters first — a delivery cycle in which neither task was independently acceptable. It is resolved by task 04 owning its own minimal private insertion primitives (`_insert_revision_row`, `_insert_segment_rows`, `_insert_speaker_rows`), so this task is delivered after task 04 and depends on it; the graph has no cycle.
- Task numbers cited from `contracts.md` §14 (and any such number inside this file's superseded text) are that table's pre-reconciliation numbering; `docs/sqlite/ownership-matrix.md` carries the canonical mapping.

## Acceptance

- The precondition verdict functions return the three §3.4 states (omitted/`UNSET`, explicit `None`, id) without writing anything: asserted by a no-write check — no transaction is opened and no commit is observed through any task 05 helper.
- Speaker rename/merge semantics match the audited behavior and are tested THROUGH task 04's committing command with an injected verdict, not by committing directly; they do not alter unrelated revisions.
- Dictionary scope repositories are tested for scope isolation (global rows unique globally; group rows scoped by `group_id`; group-over-global precedence; stable `ordinal` order), matching §11 and legacy behavior.
- Reuse of task 04's private primitives leaves the single-commit guarantee intact: every test that writes rows through them asserts exactly one commit — task 04's — and none through a task 05 helper.
- Original machine revisions remain readable after edits; provenance is preserved honestly (no invented pristine original when legacy data only contains an edited result).
- Row construction round-trips without lossy conversion: text, Thai/Unicode, timing precision, and structured word-timing/confidence payloads.
- Synthetic temporary-database tests cover revision construction, speakers, dictionaries, ordering, and precondition verdicts; application behavior remains unchanged until integration activates these helpers. No test in this task claims OS process lifecycle validation — only task 09's tests may make that claim.

## Open decisions affecting this task

- Q1 — conflicting legacy TXT/JSON/SRT authority: affects how conflicting imported revisions are represented; task 05 preserves and reports all authorities rather than choosing.
- Q2 — text-only vs structured editor after cutover: blocks only the §10.1 policy change, not the migration; any change to the preserved-timed-data policy is blocked on this decision and must be announced.
- Q3/Q4 — maximum audio size / retention period, and deployment storage roots: governs staging, artifact limits, and root mapping; does not block this task's repositories.
- Q6 — same-name upload and index/per-job conflict resolution: no heuristic may silently merge records; does not block this task, and gates cutover.
- Q9 — retention policy for superseded artifact generations: does not block row construction or verdicts; until decided, superseded generations are retained and promotion authorizes nothing. Retention execution is task 12's.
- Q10 — recording-deletion UI surface: §4.4 defines the protocol; exposure is undecided; does not block this task.
- Q11 — who may clear `cleanup_blocked` when liveness cannot be proven (§9.5): this task writes no clearing path. The §9.5 clearing path is the already-declared `confirmation: OperatorConfirmation | None` parameter of `Repository.mark_worker_stopped`, committed by task 04; recovery and clearing TIMING is task 11's. With Q11 unresolved, a liveness-unproven run stays blocked — the correct safe state, not a defect.

## Handoff

Not started. At completion report: head SHA recorded on draft PR #21; delivered helper interfaces; revision/concurrency decisions; actual test commands/results/skips; limitations; downstream tasks unblocked. Do not merge, deploy, migrate live data, restart services, alter model/GPU settings, claim editor integration is complete, or claim OS process lifecycle validation — only task 09 may make that claim.
