# SQLite task 04: job-repositories
Status: implemented on branch task/sqlite-04-job-repositories (PR #20); see Handoff below.
Supersedes: docs/sqlite/tasks/04-job-repositories.md as written at c082af7 (pre-contract-rewrite).
Integration base for this proposal: feature/sqlite @ ef1fb74 (PR #17 merged).
Task branch: task/sqlite-04-job-repositories   PR: #20   (branch and PR numbers retained)
Depends on: 02 (schema, declarations, errors)     Blocks: 05, 07, 08, 09, 11 — the dependency runs one way: task 05 depends on this task, not the reverse; task 04 consumes nothing from task 05. There is no dependency on task 03: the `PreparedArtifact` type is declared by task 02.

## Scope

- `storage/repository.py` and EVERY transaction entry point, exactly one owner each: `create_job`, `transition_job`, `create_run`, `finish_run`, `finalize_success` (§3.5), `claim_worker`, `authorize_deletion`, `mark_worker_stopped`, `commit_edit_revision` (§3.4a), `select_revision` (§3.4b), `attach_artifacts` (§3.4c), `set_group`, and the group/dictionary committing paths behind `CatalogService.create_group`/`delete_group`/`upsert_dictionary`. `resolve_artifact` (§5.5) is a read query on this class despite its location. Shared record declarations are NOT here: `storage/records.py` and `storage/errors.py` belong to task 02 and are imported. DECLARATION STATUS: no additional recovery method is CURRENTLY DECLARED; recovery runs inside the already-declared public command `JobService.recover_startup() -> RecoveryReport` (contracts.md line 995), whose behavior §9.3 (line 1226) fixes — exactly one `BEGIN IMMEDIATE` per open run, appending `run_recovered`. Whether a repository-level recovery command is eventually declared is the open callable-boundary decision (open decision C; the exact callable boundary between task 11's orchestration and this task's per-run closure is an open design decision, `docs/sqlite/ownership-matrix.md` §8) — so "no new method" is not an approved constraint. The §9.5 clearing path is likewise not a separate method: it is the already-declared `confirmation: OperatorConfirmation | None = None` keyword parameter of `Repository.mark_worker_stopped` (contracts.md line 985). No new signature is added by this document for either; both are existing declared surfaces, and whether open decision C adds a repository-level recovery command remains open above. Task 11 decides *when* each is called; task 04 commits them.
- Task 04 owns the minimal insertion primitives its own complete atomic commands require, as PRIVATE in-transaction helpers in `storage/repository.py`: `_insert_revision_row`, `_insert_segment_rows`, `_insert_speaker_rows`, `_insert_group_row`, `_insert_dictionary_rows`. They take already-validated drafts, execute INSERTs inside the caller's BEGIN IMMEDIATE, never open or commit a transaction, and are not public commands. They are required by `finalize_success` (§3.5), `commit_edit_revision` (§3.4a: child revision plus segment/speaker rows), and the group/dictionary catalog writes (§11). The recovery helper `_close_interrupted_run` is likewise private and internal: it is invoked from task 11's recovery orchestration of the declared `JobService.recover_startup()` entry point (the exact callable boundary between that orchestration and this helper is an open design decision, `docs/sqlite/ownership-matrix.md` §8 — not a declared interface), opens its own `BEGIN IMMEDIATE` for one open run, appends `run_recovered`, and does no file or process work.
- The database-level gates `create_run`, `claim_worker`, `authorize_deletion` and their implementation tests: all three evaluate the §3.7 predicate; `claim_worker` evaluates the global form (§9.4). The predicate itself is referenced by section, never restated here or in test names.
- `finalize_success` is ONE atomic repository transaction covering job/run state, revision/segments/speakers rows, artifact rows, pointers, `row_version`, and the event, in a single BEGIN IMMEDIATE.
- Group membership and significant job-event repositories: `groups`, `jobs.group_id`, `deletion_log.entity_kind='group'` (contracts.md §14 row "08 — groups/dictionaries"). Group changes are logical and must never relocate artifacts. Task 04 owns the group and dictionary COMMITTING commands and their persistence; the `CatalogService` presentation surface stays with task 08, and the dictionary precedence/content policy stays with task 05.

## Ownership and exclusions

Task 04 owns complete transactional validation for its own commands. It implements, inside its commands, every check those commands need to be complete and independently testable — no pre-computed verdict, callback or task-05 hook is required or permitted:

- `row_version` and the three-state pointer precondition, using the declared `VersionPrecondition` and `RevisionPrecondition`, distinguishing omitted (`UNSET`), explicit `None` and a revision id. These are EXPECTATIONS carried by the caller's `EditRevision`/`SelectRevision` (§3.4), not verdicts computed before the transaction.
- Conflict behaviour: `Conflict{code:'stale_revision', current}` for a stale pointer expectation, `Conflict{code:'stale_job', current}` for a stale `row_version` (the code declared in `records.md` §7; `version_mismatch` does not exist).
- Ownership checks (artifact, row, job, group; `artifact_target_mismatch`), terminal-run requirements for success finalization (§3.5), parent ordering/acyclicity, and the timing and segment invariants of `records.md`.
- Transactional rechecking against current state inside the same `BEGIN IMMEDIATE`; a stale expectation is never re-based on fresher values.

Task 04 must not implement transcript CONSTRUCTION POLICY — which rows a revision, merge, or rename should produce — nor speaker rename/merge semantics. It DOES own the transaction that carries those already-validated rows and the private primitives that insert them. Task 05 (which depends on 04, never the reverse) owns the later domain behaviour: speaker rename/merge semantics, text/edit draft preparation, dictionary precedence per §11, and richer/standalone revision construction used by task 10's integration. Task 04 consumes nothing from task 05: it takes expectations, drafts and content as arguments or already-validated input, and imports no 05 module. The "precondition verdict functions" split that earlier revisions placed in task 05 is withdrawn — it invented an undeclared surface and made 04 depend on 05. Nested or independently committing repository calls remain forbidden (§5.2): the primitives never commit and are never callable as commands.

Excludes: connection/schema/error foundations and the shared record/error declarations (task 02 — `PreparedArtifact` and every other record type are declared there), artifact path/file bytes and `ArtifactService.prepare` (task 03), the OS process lifecycle adapter — worker spawn, PID recording, reap, probe (task 09; task 04's gate calls an injected probe interface), recovery policy (task 11), the importer (task 07), export rendering/repair (task 10), route rewiring.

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
- Gate tests use a fake probe for liveness and MUST NOT be described as OS process-lifecycle evidence. (Task 09's adapter tests, and later integration tests, may exercise real OS processes and may claim OS process-lifecycle validation.)
- The full precondition and conflict matrix is tested in-transaction: omitted `UNSET`, explicit `None` and an expected revision id each behave as declared; stale pointer and stale `row_version` produce the declared `Conflict` codes with `current`; an idempotent no-op writes no event and returns the row unchanged.
- The remaining committing commands are covered by their own atomicity tests: `create_job`, `transition_job`, `finish_run` (success path refused), `set_group` (logical only, artifacts never relocated), and the group/dictionary paths behind `CatalogService.create_group`/`delete_group`/`upsert_dictionary`, including the §11 partial-unique constraints and the refusal to delete a referenced group.
- The recovery helper `_close_interrupted_run` is exercised directly against synthetic open-run rows before task 11 exists: one commit per open run, `run_recovered` appended, and no file or process work inside the transaction.
- `commit_edit_revision`, `select_revision`, `attach_artifacts` roll back cleanly on stale-version/stale-revision conflicts; `attach_artifacts` uses one transaction with generation = max+1 and state `published`; `resolve_artifact` follows the §5.5 total order.
- The private insertion primitives (`_insert_revision_row`, `_insert_segment_rows`, `_insert_speaker_rows`) are exercised only through task 04's own commands and are proven never to open or commit a transaction on their own — each command's test asserts a single commit — which is what makes task 04 independently acceptable before task 05 begins.
- Synthetic temporary-database tests cover CRUD, constraints, ordering, filtering, state transitions, rollback, and error behavior; legacy application behavior is unchanged until integration tasks activate the repositories.

## Open decisions affecting this task

- Q9 — retention policy for superseded artifact generations: blocks deletion authorization beyond the §4 protocol; until decided, promotion authorizes nothing.
- Q10 — recording-deletion UI surface: §4.4 defines the protocol; exposure is undecided; does not block the gate implementation.
- Q11 — who may clear `cleanup_blocked` when liveness cannot be proven: gates task 11's recovery path and §9.5's clearing path; task 04's `mark_worker_stopped` `confirmation=` path records the liveness proof and the operator assertion record, and does not itself resolve who is eligible to assert it (Q11). Recovery and clearing timing is task 11's.
- A, B and C — composition decisions on the transaction-owning side: **RESOLVED 2026-12-22, all approved**: **A(i)** `Repository.accept_job(draft, run) -> tuple[Job, Run]` (job row + run row + acceptance event + `current_run_id` pointer in one transaction), **B(i)** `Repository.import_legacy_record(...)` (one normalized legacy record + its `import_checkpoints` row in one transaction; task 07 owns mapping policy and caller-allocates run/revision ids per `records.md` §2b), **C(i) option (a)** `Repository.close_interrupted_run(run_id, result, event, *, worker_stopped_at_us=None) -> Run` (one `BEGIN IMMEDIATE` per open run, appends `run_recovered`, no file or process work). Implemented and tested.
- D — the baseline operator-confirmation wording in `contracts.md` §9.4/§3.4: a documentation clarification only. The declared field mapping and `mark_worker_stopped(confirmation=...)` behaviour are unchanged whether or not it is approved. Still open; gates nothing implemented.

## Handoff (2026-12-22, implemented)

- `storage/repository.py` implements every committing command listed under
  Scope plus the three decision-A/B/C commands above. The recovery closure is
  the PUBLIC `close_interrupted_run` (decision C(i) option (a)), not the
  internal `_close_interrupted_run` the older text describes.
- One added surface beyond the brief: `Repository.register_storage_root(root_id,
  kind, label, *, enabled=True)` — an idempotent `storage_roots` upsert needed
  because `artifacts.root_id` has a deferred FK to `storage_roots`. Flagged
  for review in PR #20.
- `storage/records.py` gained `allocate_run_id()` (exported) for the import
  caller, per the `records.md` §2b amendment.
- Tests: `tests/test_storage_repository.py` (61 tests) — accept_job atomicity
  via a `CountingDatabase` transaction counter; §3.7 gate cases (a)–(h)
  referenced by section only with fake probes; finalize_success full-span
  atomicity and failure cases; the three-state precondition matrix; idempotent
  no-ops; the W9 split-pointer attach case; §5.5 resolution ordering;
  claim/deletion/stop gates; catalog and dictionary behavior; import atomicity
  and idempotent replay; private primitives refuse to run outside a
  transaction.
- Full suite green on the task branch (370 passed, 1 skipped at the time of
  the PR).
- Not done here (correctly out of scope): task 05 transcript policy, task 07
  import orchestration, task 08 `CatalogService` seam, task 09 worker adapter,
  task 11 recovery policy.

Do not merge, deploy, migrate live data, restart services, or change GPU/model-loading settings.