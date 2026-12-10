# Review record: SQLite ownership reconciliation (revision 4)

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
| 3 | `fbb8742` — `docs(sqlite): address ownership reconciliation review findings` | Corrections for reviewer findings 1–7 and the cleanup items in section 11 of the review brief. |
| 4 | this commit — `docs(sqlite): correct ownership reconciliation inconsistencies (R1–R6)` | Independent supervisor correction pass over revision 3's published head: recovery boundary, real dependency edges, task-05 private-primitive/hook text, historical-label scope, error/field/validation ownership, and two recorded open design decisions. |

Revision-2 content remains recoverable: `git show afeb709:docs/sqlite/ownership-matrix.md`.
Revision-3 content remains recoverable at `fbb8742`.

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
   confirmation. **Revision 4 correction:** this entry claimed the inventory was
   complete. Two items in it are *named* but not actually owned by any declared
   command — atomic job acceptance and atomic import checkpoints. Both are now
   recorded as open design decisions (matrix §6.6 A and B) rather than as
   inventoried write paths, and the completeness claim is withdrawn.
7. **Recovery internal boundary named** (finding 4): the per-run closure is task
   04's PRIVATE helper `_close_interrupted_run` inside `storage/repository.py`,
   reached from task 11's orchestration of the declared
   `JobService.recover_startup()` entry point; task 11 decides per run and opens
   no transaction. **Revision 4 correction:** the callable boundary between that
   orchestration and 04's helper is *not* specified by the merged contracts, so it
   is recorded as an open design decision (matrix §8) instead of being described as
   a settled invocation inside 04's command. Revision 3 also wrongly said only a
   proven-dead result reaches the committing operation; all three §9.3 outcomes do.
   Public interfaces stay
   `JobService.recover_startup()` and `Repository.mark_worker_stopped(...,
   confirmation=...)`; `close_interrupted_run` / `record_operator_confirmation`
   are not reintroduced as declared methods.
8. **Historical vs canonical labels separated** (finding 5): `contracts.md`'s
   banner now states that most `task NN` labels in that file are §14 numbering,
   that matrix §3 is the only translation, and that §14 numbers must not be
   re-applied to canonical task identities (they share digits but denote
   different work: §14 `03` is the importer, canonical 03 is artifact storage).
   The matrix's own §14 table is labelled historical. **Revision 4 correction:**
   the banner previously claimed *every* label in that file was §14 numbering,
   which was false because §6's class comments and §9.4's Owner cells had already
   been reconciled to canonical identities. The banner now names those two
   exceptions explicitly, and §9.4's local banner was corrected from calling its
   canonical cells "historical".
9. **Open-decision gates preserved** (finding 6): Q8 (WAL validation on the real
   local filesystem) is restored to the decision table; Q9 is scoped to
   retention EXECUTION and "delete old exports" UI only, explicitly NOT a cutover
   gate. Q1, Q5, Q6, Q7 retained. Operator approval for cutover unchanged.
10. **Confirmation mapping stated** (finding 7): the declared `OperatorConfirmation`
    record carries `confirmed_by`, `confirmed_at_us` and `reason`; it is written to
    the `operator_confirmation` audit row as that table's declared columns `actor`
    and `asserted_at_us`. `runs` receives `worker_stopped_at_us` (and `ended_at_us`
    where an end is recorded). No schema field is added. **Revision 4 correction:**
    this entry previously described the input fields as `actor`/`asserted_at_us`,
    which are the *audit-table* columns, conflating input and storage layers. The
    baseline `contracts.md` §9.4/§3.4 prose that says the confirmation sets
    `confirmed_by`/`confirmed_at_us` **on the run** still exists and is preserved as
    written; it needs separate approval to reword and is flagged in matrix §13.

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

## Revision 4 — reviewer finding dispositions (R1–R6)

Each subitem was checked against the merged documents at `ef1fb74` rather than
taken as an instruction to apply.

| Subitem | Disposition | Evidence |
|---|---|---|
| R1a — matrix §6.4 calls `_close_interrupted_run` non-committing while §8 says it opens/commits one `BEGIN IMMEDIATE` per run | **Confirmed defect, fixed.** §6.4 now separates non-committing insertion helpers from the one internal operation that owns a transaction | matrix §6.4, §8 |
| R1b — §8 said only proven-dead results reach the committing operation | **Confirmed defect, fixed.** All three §9.3 outcomes reach it; unresolved liveness closes as `interrupted` with `worker_stopped_at_us` NULL | matrix §8; brief 11 Scope; `contracts.md` §9.3/§9.5 |
| R1c — brief 11 called `recover_startup` task 04's declared command; §12 said 11 "does not call it directly" while §8 gave 11 the orchestration | **Confirmed defect in attribution; the underlying gap is real and left OPEN.** `recover_startup()` is declared on `JobService` (09/11), not 04. The callable boundary between 11's orchestration and 04's per-run transaction is not specified by the merged contracts. Recorded as an open design decision with two bounded options; **no method, hook or callback added** | matrix §8, §12; briefs 11 and 04 |
| R2a — task 06 depends only on 02 but uses 03's root/path utilities | **Confirmed, fixed.** 06 now depends on 02, 03 in both the matrix and the brief | matrix §5, §12; brief 06 line 6 |
| R2b — task 08 depends on 02/04 but uses 03's publication primitives | **Confirmed, fixed.** 08 now depends on 02, 03, 04 | matrix §5, §12; brief 08 line 6 |
| R2c — matrix listed 07 as a dependent of 03 while briefs 03/07 disagreed | **Confirmed, fixed.** 03→07 removed; it was unsupported by brief 07, which takes its scan from 06 | matrix §5, §11 |
| R2d — §11 diagram and "Every edge" paragraph disagreed and omitted 08→09, 05→10 (and, as the check found, 02→05, 02→07) | **Confirmed, fixed.** One edge set now, with an explicit convention statement; the mechanical check above verifies brief-to-matrix agreement and acyclicity | matrix §11, §12; briefs 02, 03 |
| R3a — brief 05 was permitted to reuse 04's private helpers "where a 04 command exposes a draft hook" | **Confirmed, fixed.** No such hook exists; the bullet now states 05 builds drafts and passes them into 04's declared commands, with no new interface | brief 05 Scope |
| R3b — brief 05 acceptance asserted every test writing through those primitives asserts one commit | **Confirmed, fixed.** Acceptance now asserts 05 opens no transaction, commits nothing, and calls no 04 private primitive | brief 05 Acceptance |
| R3c — brief 05's real-process testing language implied a dependency on task 09 | **Confirmed, fixed.** Stated as not a prerequisite; 05 does not depend on 09 | brief 05 Acceptance |
| R4a — `contracts.md`'s banner claimed every task number in the file is historical | **Confirmed, fixed.** Banner now names the two already-canonical regions (§6 class comments, §9.4 Owner cells) | `contracts.md` head banner |
| R4b — §9.4's local banner called its canonical cells "historical" | **Confirmed, fixed.** Local banner now states the cells are canonical and the `(§14 "NN")` suffixes are preserved quotes | `contracts.md` §9.4 |
| R4c — matrix and review record described conflicting translation rules; task 01's "this list" was ambiguous | **Confirmed, fixed.** One translation rule (matrix §3); task 01's closing note now names which of its two lists it means | matrix §3; task-01 brief; this record item 8 |
| R5a — matrix used `version_mismatch` while `records.md` declares `stale_job` | **Confirmed, fixed** in the matrix and in brief 04 | matrix §7; brief 04; `records.md` line 770 |
| R5b — `OperatorConfirmation` fields vs the audit-table columns | **Confirmed in the review record (wrong field names), fixed there.** The baseline behavioral prose in `contracts.md` §9.4/§3.4 that puts `confirmed_by`/`confirmed_at_us` on the run is **preserved as written** and flagged, not reworded: that is a behavioral clarification needing approval | matrix §8, §13; `contracts.md` §9.4 |
| R5c — brief 10 assigned preconditions to task 05 | **Confirmed, fixed.** Row construction is 05's; validation and preconditions are 04's | brief 10 |
| R6a — inventory claimed atomic job+initial-run acceptance but `create_job`/`create_run` commit separately | **Confirmed unresolved.** `accept_job` is on `JobService`; composing the two `Repository` commands yields two transactions, contradicting §9.2. Recorded as open design decision A with bounded options; 09's acceptance claim is qualified as a target, not a satisfied requirement | matrix §6.6, §5 row 09; brief 09 |
| R6b — importer checkpoints were claimed atomic/inventoried, with no owning command | **Confirmed unresolved.** No declared command writes `import_checkpoints`; §6.2 has no import row. Recorded as open design decision B; the completeness claim is withdrawn; brief 07's atomicity statement is marked a target | matrix §6.6, §12; brief 07; this record item 6 |

**Decision needed from Leo:** approve one option each for open decision A (atomic
job acceptance) and open decision B (import checkpoint atomicity), and say whether
the baseline `contracts.md` operator-confirmation wording should be reworded. Until
then those three points are documented as open and are not asserted as settled
anywhere in the proposal.

## Validation performed

### Revision 4 (this correction pass, 2026-12-10)

Environment: worktree `/opt/data/proposals/sqlite-ownership`, interpreter
`/opt/data/repos/interview-transcriber/.venv/bin/python` (Python 3.14.7,
pytest 9.2.0). Nothing installed.

- `git diff --check` → exit 0, no whitespace errors.
- `pytest tests/test_sqlite_record_declarations.py tests/test_sqlite_contracts.py -q`
  → **23 passed, 3 warnings, 0.28s**. Scope limit, stated because revision 3
  overstated it: these validate that the `records.md` declaration blocks
  materialize with the declared names, and they characterize current routes and
  fixtures. They **do not** validate the ownership matrix, the dependency graph,
  or any task brief. `records.md` was not edited in this pass, so its declarations
  are untouched.
- Mechanical dependency check (inline Python over the `Depends on:` / `Blocks:`
  header line of every brief, compared against the matrix §11 edge list):
  **21 matrix edges, 20 brief-derived edges, no disagreement** (the 21st is 11→12,
  expressed in the matrix as `02..11 -> 12` and in brief 12's `Depends on:` list),
  and **no cycles**. The check found two real defects, since fixed: 02→05 and 02→07
  were missing from the graph, and the `Blocks:` lists of briefs 02 and 03 were
  incomplete.
- Stale-construct grep for `version_mismatch`, `only a proven-dead result`,
  `04's declared helper`, `Reuse of task 04's private`, `every task-number
  reference` → no live occurrences outside explicitly corrected/historical text.
  This grep surfaced a further real defect: `version_mismatch` survived in brief
  04, now corrected to the declared `stale_job`.

Not run, and not claimed: the full application suite, any route/behavior test, any
live-SQLite migration, Windows/WAL filesystem validation, GPU work, or any test of
implementation code — none exists yet, and none is required by a documentation
change. An acyclic graph is **not** evidence that prerequisites are complete; a
passing declaration test is **not** evidence about ownership.

### Revision 3 (previous pass, 2026-12-09)

Retained for the record. `git diff --check` exit 0; declaration tests 15 passed;
route characterization 8 passed; a mechanical header check reported acyclicity and
"every edge appears in both directions". That last claim was **wrong for the graph
as published**: the check compared briefs to each other, not the briefs to the
matrix §11 diagram, and did not catch the omitted 02→05, 02→07, 05→10 and 08→09
edges or the phantom 03→07. Corrected in revision 4.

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
