# SQLite task 10: transcript-integration
Status: task scaffold only; implementation not started.
Supersedes: docs/sqlite/tasks/10-transcript-integration.md as written at c082af7 (pre-contract-rewrite).
Integration base for this proposal: feature/sqlite @ ef1fb74 (PR #17 merged).
Task branch: task/sqlite-10-transcript-integration   PR: #26   (branch and PR numbers retained)
Depends on: 03, 05, 09     Blocks: — (12 is terminal)

## Scope

- Route/API adaptation for `select_revision` (§3.4b) and historical revision selection; the command, its transaction and the precondition evaluation are provided by task 04, the revision content/rows by task 05.
- `ExportService.render`: revision → PreparedArtifacts, using task 03's file primitives and the `PreparedArtifact` type declared in task 02; rendering commits nothing.
- `prepare_exports`: write-free preparation of export generations per §5.1–5.2 (filesystem first, one commit second).
- `repair_exports`: drives exactly ONE `Repository.attach_artifacts` (§3.4c) owned by task 04 — one transaction, generation = max+1, state `published`. Task 10 owns no transaction of its own; it drives 04's single commit.
- MCP/API parity validation including text-only vs timed behavior (§10.1): genuinely TXT-only jobs keep today's 404/unaligned behavior; a plaintext save on a timed job changes TXT only, with words/JSON/SRT/MCP timings still served from the unchanged timed revision.
- Preserve API/browser behavior, speaker rename/merge (semantics provided by task 05), synchronized audio navigation, and artifact download resolution per §5.5 (read path provided by task 04).

## Ownership and exclusions

Export rendering, preparation and repair are assigned HERE, individually, and only here — the old contracts.md §14 row "07 — exports" is superseded by docs/sqlite/ownership-matrix.md. Task 10 owns no transaction-spanning command: `select_revision`, `commit_edit_revision` and `attach_artifacts` are provided by task 04; row construction by task 05, with validation and preconditions evaluated inside task 04's command; file/publication primitives by task 03; route rewiring of job/pipeline surfaces by task 09.

Also excluded: transcript row construction (task 05) and precondition/validation semantics (task 04), the OS process lifecycle adapter (task 09), importer/cutover (tasks 07/12), FTS/vector indexing, schema redesign, and any API change to the words payload (adding a `revision_id`/`authority` marker is an additive API change requiring its own approval, §10.1).

## Boundaries inherited from the contracts

- §3.6: split plaintext/timed authority — a plaintext edit changes what TXT says and changes nothing about timed data availability; the served timings are not an alignment of the edited plaintext, and no segment-level correspondence is claimed.
- §3.4a–3.4c: edit/selection/attachment commands; `row_version` increments exactly once per successful logical mutation; stale-version/stale-revision conflicts are task 04's transaction behavior.
- §5.1–5.2: unique immutable destinations; preparation commits nothing; the repository is the only commit; nested or independent commits are prohibited.
- §5.4: promotion authorizes nothing; superseded generations are retained while Q9 is open.
- §10.1: the two situations (TXT-only job vs timed job receiving a plaintext edit) are distinct; no 404 is introduced for case (b), and treating plaintext as authoritative for timings is explicitly unapproved.

## Acceptance

- Selection routes drive task 04's `select_revision`; stale saves cannot silently overwrite newer edits; edits create traceable revisions.
- `prepare_exports` is provably write-free with respect to the database: export preparation writes bytes and no database rows or pointers, asserted separately from task 04's commit, and task 10 owns no transaction of its own. `repair_exports` is tested to drive exactly one `attach_artifacts` transaction — no second commit path exists.
- §10.1 parity is validated with characterization tests: text-only vs timed behavior matches the documented tables, including the re-fetched words/SRT comparison after a manual save; Thai text, speaker labels, timestamps and word payloads survive view/edit/export.
- Exports correspond to the intended revision; failures cannot advertise stale content as current; manual edits to exported files are not silently supported in competition with authoritative DB revisions.
- No competing proxy persistence authority, no fallback JSON writes, no unbounded transcript loads for list endpoints or polling; tests use temporary databases/files and fake runtime services.

## Open decisions affecting this task

- Q2 — text-only vs structured editor after cutover: blocks only the §10.1 policy change (and any additive words-payload API change announced with it), not the migration; no route may be modified to make a test pass.
- Q9 — retention policy for superseded artifact generations: blocks any UI offering "delete old exports"; until decided, §5.4 retains them and promotion authorizes nothing.
- Q10 — recording-deletion UI surface: §4.4 defines the protocol; exposure is undecided and does not block this task's integration.

## Handoff

Not started. At completion report: head SHA recorded on draft PR #26; wired routes/client contracts; export/revision consistency decisions; manual-file-edit policy; actual test commands/results/skips; limitations and cutover blockers. Do not merge, deploy, migrate live data, restart services, or claim complete offline/GPU/deployment validation from mocked tests.
