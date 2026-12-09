# SQLite task 04: job-repositories
Status: task scaffold only; implementation not started.
Supersedes: docs/sqlite/tasks/04-job-repositories.md as written at c082af7 (pre-contract-rewrite).
Integration base for this proposal: feature/sqlite @ ef1fb74 (PR #17 merged).
Task branch: task/sqlite-04-job-repositories   PR: #20   (branch and PR numbers retained)
Depends on: 02, 03 (PreparedArtifact type for attach_artifacts/publication)     Blocks: 05, 07, 08, 09, 11, 12 — the dependency runs one way: task 05 depends on this task, not the reverse; task 04 consumes nothing from task 05.

## Scope

- `storage/records.py`: the typed record declarations from `records.md` — single owner of shared records; no other task redeclares them.
- `storage/repository.py` and EVERY transaction entry point, exactly one owner each: `finalize_success` (§3.5), `create_run`, `claim_worker`, `authorize_deletion`, `mark_worker_stopped`, `commit_edit_revision` (§3.4a), `select_revision` (§3.4b), `attach_artifacts` (§3.4c), `resolve_artifact` (§5.5). Recovery is not a separate method: it is the internal closure that runs inside the already-declared public command `JobService.recover_startup() -> RecoveryReport` (contracts.md line 995), whose behavior §9.3 (line 1226) fixes — exactly one `BEGIN IMMEDIATE` per open run, appending `run_recovered`. The §9.5 clearing path is likewise not a separate method: it is the already-declared `confirmation: OperatorConfirmation | None = None` keyword parameter of `Repository.mark_worker_stopped` (contracts.md line 985). No new signature is added for either; both are existing declared surfaces. Task 11 decides *when* each is called; task 04 commits them.
- Task 04 owns the minimal insertion primitives its own complete atomic commands require, as PRIVATE in-transaction helpers in `storage/repository.py`: `_insert_revision_row`, `_insert_segment_rows`, `_insert_speaker_rows`. They take already-validated drafts, execute INSERTs inside the caller's BEGIN IMMEDIATE, never open or commit a transaction, and are not public commands. They are required by `finalize_success` (§3.5) and `commit_edit_revision` (§3.4a: child revision plus segment/speaker rows).
- The database-level gates `create_run`, `claim_worker`, `authorize_deletion` and their implementation tests: all three evaluate the §3.7 predicate; `claim_worker` evaluates the global form (§9.4). The predicate itself is referenced by section, never restated here or in test names.
- `finalize_success` is ONE atomic repository transaction covering job/run state, revision/segments/speakers rows, artifact rows, pointers, `row_version`, and the event, in a single BEGIN IMMEDIATE.
- Group membership and significant job-event repositories: `groups`, `jobs.group_id`, `deletion_log.entity_kind='group'` (records.md §1 "Catalog: jobs, runs, groups"; contracts.md §14 row "08 — groups/dictionaries"). Group changes are logical and must never relocate artifacts. The `services/catalog.py`-style presentation surface stays with task 08; dictionary scope repositories stay with task 05.

## Ownership and exclusions

Narrowed transcript exclusion (replaces the earlier blanket ban): task 04 must not implement transcript construction POLICY — which rows a revision, merge, or rename should produce — nor edit-precondition SEMANTICS (which state means what, the caller-facing three-state `UNSET`/explicit `None`/id contract, and the composite verdicts used by task 10), nor speaker merge/rename semantics. Task 04 DOES own the transaction that carries those rows, plus the private insertion primitives that write already-validated drafts inside it, and it DOES enforce the injected precondition inside that same `BEGIN IMMEDIATE` — a stale update is rejected there with `Conflict{code:'stale_revision', current}` against the caller-supplied expectation (§3.4), because that in-transaction enforcement is what makes `commit_edit_revision` atomic and independently testable. Task 05 (which depends on 04, never the reverse) owns the later domain behavior: speaker rename/merge semantics, dictionary scope repositories, the `stale_revision`/`expected_current_revision` precondition verdict functions, and richer/standalone revision construction used by task 10's integration; task 05 may reuse task 04's primitives. Task 04 consumes nothing from task 05: it never imports 05's verdict functions and takes the expectation as an argument. Nested or independently committing repository calls remain forbidden (§5.2): the primitives never commit and are never callable as commands.

Excludes: connection/schema/error foundations (task 02), artifact path/file bytes and `ArtifactService.prepare` (task 03, which supplies the `PreparedArtifact` type), the OS process lifecycle adapter — worker spawn, PID recording, reap, probe (task 09; task 04's gate calls an injected probe interface), recovery policy (task 11), the importer (task 07), export rendering/repair (task 10), route rewiring.

## Boundaries inherited from the contracts

- §3.5: atomic success finalization — the one legal first-completion path; preconditions are evaluated against the transaction's final state.
- §3.7 and §9.4: the "may still write" predicate and the global worker-stop confirmation gate. Referenced by section only; canonical form lives in contracts.md §3.7. No competing formula, no simplification to `current_run_id` or latest-run, and the open-run and non-queued terms are never dropped.
- §3.4a–3.4d: edit/selection/attachment commands; `row_version` increments exactly once per successful logical mutation; an idempotent no-op returns the row unchanged and writes no event.
- §5.2: two layers, one owner per layer — preparation commits nothing; the repository is the only commit; nested or independent commits are prohibited.
- §5.4: promotion authorizes nothing; superseded generations are retained while Q9 is open.
- §4.2–4.3: deletion ordering and terminal worker confirmation; `authorize_deletion` requires the §3.7 per-job predicate false before writing the tombstone.
- Caller preconditions: every command's preconditions are stated by its caller (contracts.md §3.4).

## Corrections to the superseded draft (historical)

Two defects in the superseded branch brief are recorded here rather than removed
silently, so the change is reviewable:

- The superseded draft listed recovery closure and the §9.5 clearing path as if
  they were command names, `close_interrupted_run` and
  `record_operator_confirmation`. Neither is a declared method: grep over
  `contracts.md` finds no such declarations. They are, respectively, the
  internal helper inside the declared `JobService.recover_startup()` command and
  the already-declared `confirmation: OperatorConfirmation | None` parameter of
  `Repository.mark_worker_stopped`. This is a description correction, not a new
  interface: no signature is added, and the observable surface is unchanged.
- The superseded draft had task 04 obtaining revision/segment/speaker rows by
  calling task 05's builders/inserters while task 05 depends on task 04 — a
  delivery cycle that made neither task independently acceptable. It is replaced
  by task 04's own private insertion primitives, as stated above.

Task numbers cited from `contracts.md` §14 and this file's earlier text are that
table's pre-reconciliation numbering; `docs/sqlite/ownership-matrix.md` carries
the canonical mapping.

## Acceptance

- `finalize_success` atomicity is tested over the full span: job/run state, revision/segments/speakers rows, artifact rows, pointers, `row_version`, and the event commit together or not at all.
- A failed `finalize_success` leaves no rows behind and is retryable; repeated invocation and failed-commit cases are tested per §3.5.
- Gate tests evaluate the §3.7 predicate for `create_run`/`authorize_deletion` and the global §3.7 form for `claim_worker`, including the all-runs and fail-closed claim cases required by §3.7 (including open runs); tests reference §3.7 and never restate or re-derive the predicate.
- Gate tests use a fake probe for liveness and MUST NOT claim to validate OS process lifecycle; only task 09's tests may make that claim.
- `commit_edit_revision`, `select_revision`, `attach_artifacts` roll back cleanly on stale-version/stale-revision conflicts; `attach_artifacts` uses one transaction with generation = max+1 and state `published`; `resolve_artifact` follows the §5.5 total order.
- The private insertion primitives (`_insert_revision_row`, `_insert_segment_rows`, `_insert_speaker_rows`) are exercised only through task 04's own commands and are proven never to open or commit a transaction on their own — each command's test asserts a single commit — which is what makes task 04 independently acceptable before task 05 begins.
- Synthetic temporary-database tests cover CRUD, constraints, ordering, filtering, state transitions, rollback, and error behavior; legacy application behavior is unchanged until integration tasks activate the repositories.

## Open decisions affecting this task

- Q9 — retention policy for superseded artifact generations: blocks deletion authorization beyond the §4 protocol; until decided, promotion authorizes nothing.
- Q10 — recording-deletion UI surface: §4.4 defines the protocol; exposure is undecided; does not block the gate implementation.
- Q11 — who may clear `cleanup_blocked` when liveness cannot be proven: gates task 11's recovery path and §9.5's clearing path; task 04's `mark_worker_stopped` `confirmation=` path records the liveness proof and the operator assertion record, and does not itself resolve who is eligible to assert it (Q11). Recovery and clearing timing is task 11's.

## Handoff

Not started. At completion report: head SHA recorded on draft PR #20; implemented interfaces and gates; transaction/deletion semantics; actual test commands/results/skips; limitations; downstream tasks unblocked. Do not merge, deploy, migrate live data, restart services, or change GPU/model-loading settings.