# Review record: SQLite ownership reconciliation (revision 3)

Status: documentation proposal for review. Not approved, no implementation
authorization. Canonical ownership/dependency/acceptance authority is
`docs/sqlite/ownership-matrix.md`; behavior authority is `docs/sqlite/contracts.md`
and `docs/sqlite/records.md` as merged at the baseline below. This note is a
review record only — it does not restate the matrix.

## Original behavioral baseline

- Repository: `leobaldiga/interview-transcriber`
- Base branch: `feature/sqlite` @ `ef1fb741eb924626a531cf860c9470836b6577ed`
  ("SQLite 01: persistence audit and storage contracts (#17)", PR #17 merged).
- The proposal changes documentation only. No code, schema, record shape,
  signature, error code, predicate or product policy is altered by any revision.

## Revision history

| Revision | Commit | Content |
| --- | --- | --- |
| 1 | (superseded, not preserved) | Initial `D-revision-spec.md`-derived allocation; treated as historical input, not immutable authority. |
| 2 | `afeb709` — `docs(sqlite): record ownership reconciliation revision 2` | Unapproved review snapshot of the ownership matrix, the task briefs and the corrected contract/record labels. |
| 3 | this commit — `docs(sqlite): address ownership reconciliation review findings` | Corrections for reviewer findings 1–7 and the cleanup items in section 11 of the review brief. |

Revision-2 content remains recoverable: `git show afeb709:docs/sqlite/ownership-matrix.md`.

## Explicit task-scope reallocations (revision 3)

1. **Shared declarations move to task 02.** Task 02 now delivers
   `storage/records.py` (every `records.md` §1–§6 record, enum and type alias)
   and `storage/errors.py` (the single §6 domain-error hierarchy:
   `DomainError`, `ValidationError`, `NotFound`, `Conflict`, `StorageError`,
   `StorageUnavailable`). Task 04 no longer declares either; it imports them.
   This removes the 03→04→03 delivery cycle (finding 1). Task 02 is still
   foundation-only in the entity-repository sense — materializing declarations
   is not implementing repositories.
2. **Database conditions are one taxonomy.** unavailable / locked / read-only /
   corrupt / unsupported-schema are `StorageError` / `StorageUnavailable` codes in
   the single §6 hierarchy, not a second database-only error tree.
3. **Transaction boundary restated.** Task 02 owns the transaction PRIMITIVE;
   task 04 owns every committing entity/business command. The earlier blanket
   "no transaction that spans tables" exclusion is withdrawn, because
   schema-creation and migration transactions legitimately span tables.
4. **Task 04 owns complete transactional validation.** `row_version` and the
   three-state pointer precondition (omitted `UNSET` / explicit `None` / id),
   conflict codes, ownership checks, terminal-run requirements, parent
   ordering/acyclicity, timing and segment invariants, and in-transaction
   rechecking. The "precondition verdict functions" that earlier revisions
   assigned to task 05 are withdrawn — they invented an undeclared surface and
   made 04 depend on 05 (finding 2).
5. **Dictionary persistence moves to task 04.** Group and dictionary committing
   paths (`CatalogService.create_group` / `delete_group` / `upsert_dictionary`)
   write the rows; task 05 keeps §11 precedence and content policy. Previously
   task 05 owned dictionary repositories while being forbidden to open or commit
   a transaction, leaving dictionary writes with no deliverable path
   (findings 2 and 3).
6. **Additional write paths inventoried** (finding 3): `create_job`,
   `transition_job`, `finish_run`, `set_group`, atomic job+initial-run
   acceptance, group create/delete, dictionary upserts, legacy import writes and
   checkpoints, artifact cleanup completion and final metadata removal,
   deletion recording and reference checks, and recovery closure with operator
   confirmation.
7. **Recovery internal boundary named** (finding 4): the per-run closure is task
   04's PRIVATE helper `_close_interrupted_run` inside `storage/repository.py`,
   invoked by the declared `JobService.recover_startup()` command; task 11
   decides per run and opens no transaction. Public interfaces stay
   `JobService.recover_startup()` and `Repository.mark_worker_stopped(...,
   confirmation=...)`; `close_interrupted_run` / `record_operator_confirmation`
   are not reintroduced as declared methods.
8. **Historical vs canonical labels separated** (finding 5): `contracts.md`'s
   banner now states that every `task NN` label in that file is §14 numbering,
   that matrix §3 is the only translation, and that §14 numbers must not be
   re-applied to canonical task identities (they share digits but denote
   different work: §14 `03` is the importer, canonical 03 is artifact storage).
   The matrix's own §14 table is labelled historical.
9. **Open-decision gates preserved** (finding 6): Q8 (WAL validation on the real
   local filesystem) is restored to the decision table; Q9 is scoped to
   retention EXECUTION and "delete old exports" UI only, explicitly NOT a cutover
   gate. Q1, Q5, Q6, Q7 retained. Operator approval for cutover unchanged.
10. **Confirmation mapping stated** (finding 7): the `OperatorConfirmation` input
    (`actor`, `asserted_at_us`, …) writes the `operator_confirmation` audit row;
    `runs` receives `worker_stopped_at_us` (and `ended_at_us` where an end is
    recorded). No schema field is added.

## Finding disposition

| Finding | Disposition |
| --- | --- |
| 1 — shared declarations create a delivery cycle | Fixed (reallocation 1, 2; task 06 added to the canonical import map in `records.md` §7) |
| 2 — task 04 must own complete transactional validation | Fixed (reallocation 4) |
| 3 — inventory every write path | Fixed (reallocation 6; matrix §6) |
| 4 — recovery's internal implementation boundary | Fixed (reallocation 7) |
| 5 — mixed historical and canonical labels | Fixed (reallocation 8) |
| 6 — preserve the actual open-decision gates | Fixed (reallocation 9) |
| 7 — confirmation field mapping | Fixed (reallocation 10) |
| Cleanup: task 02 "no transaction spanning tables" | Fixed (reallocation 3) |
| Cleanup: "only task 09 may claim OS process evidence" | Fixed: 04, 05, 08, 11 may not claim OS evidence from fake probes; 09's adapter tests and later integration tests may exercise real processes and claim it |
| Cleanup: task 09 acceptance vs task 10 export delivery | Fixed: 09's orchestration tests may use supplied prepared artifacts and must not claim end-to-end export behavior |
| Cleanup: canonical §3.7/§9.4 predicates | Fixed: referenced by section only, never re-derived |
| Cleanup: filesystem vs database writes | Fixed: `prepare_exports` writes bytes and no rows/pointers |

### Requiring design or operator approval (not closed by this proposal)

- **Baseline wording ambiguity (finding 7).** `contracts.md` describes operator
  confirmation as writing the run's `confirmed_by` / `confirmed_at_us`, but no
  such `runs` columns exist. The matrix documents the actual mapping; whether the
  baseline prose should be reworded is left for approval, since editing it would
  change a merged behavioral document.
- **Q1, Q5, Q6, Q7, Q8, Q9** remain open product/operator decisions; the
  proposal records which tasks each one gates and changes none of them.
- **Downstream synchronization.** The reviewed proposal must land before task
  branches are updated. No branch was rebased, merged or synchronized here, and
  history-preserving updates require separate authorization.

## Validation performed (supervisor, 2026-12-09)

Environment: `/opt/data/proposals/sqlite-ownership`, Python 3.14.7, pytest 9.2.0,
SQLite 3.53.1. No installation performed.

- `git diff --check` on the revision-3 working tree: exit 0, no whitespace errors.
- `python3 -m pytest tests/test_sqlite_record_declarations.py -q` → **15 passed**
  in 0.04s. This materializes the `records.md` declaration blocks and checks
  record/exception identity. Scope limit: it validates declaration
  materialization only — not the ownership matrix, dependency graph or briefs.
- `python3 -m pytest tests/test_sqlite_contracts.py -q` → **8 passed**, 2 warnings
  in 0.25s. Characterization of current routes/fixtures; it is not ownership
  evidence.
- Mechanical dependency check over `docs/sqlite/tasks/02–12.md` `Depends on:` /
  `Blocks:` headers: graph is acyclic; every edge appears in both directions
  (02→03,04,06,08; 03→09,10; 04→05,07,08,09,11; 06→07; 08→09; 09→10,11;
  10→12; 11→12; 12 depends on 02–11) and matches matrix §11 and §12.
- Write-path audit: every committing command named in matrix §6 has exactly one
  transaction owner (task 04) and a stated prerequisite deliverable.
- Cross-document consistency grep for withdrawn constructs (`verdict
  function`, `only task 09`, `spans tables`, `records.py … task 04`): no
  remaining stale assignments outside explicitly historical text.

Not run: no full application test suite, no route/behavior tests, no live-SQLite
migration, no GPU/model work, no Windows/WAL filesystem validation. `Rscript`
is not used by this documentation change.

## Attribution

- Revision-2 content and the mechanical label sweep across the peripheral briefs
  (01, 03, 06, 07, 09, 10, 11, 12) were produced by the delegated local coder.
- The ownership matrix rewrite, the task 02 / 04 / 05 / 08 briefs, the
  `contracts.md` banner, the `records.md` §7 import map, the boundary-and-gate
  corrections, and the final consistency fixes were supervisor edits, made after
  independently inspecting the delegated output.
- This is supervisor review, not external review. Only the matrix, revision spec,
  contracts and records — not the complete final brief set or an archive
  manifest — were available to the external reviewer.
