# SQLite persistence audit

Audit scope: the checked-in application and its tests at the task-01 head. This
documents observed behavior, including gaps; it does not assert anything about
uninspected deployment data. Paths below are repository-relative.

## Persistence map

| Data | Current location and readers/writers | Authority, risks, lifecycle and consumers | Proposed destination |
|---|---|---|---|
| Uploaded audio | `UPLOADS_DIR` (default `uploads/`). `/api/transcribe` writes `<8-char-job-id>_<filename>` (`app.py:46-49,1661-1680`). MCP enumerates this directory and submits selected files (`mcp_proxy.py:261-292, list_audio_files/transcribe_audio`). | The file is the audio representation; the job keeps a path in `audio_path` and `files.audio`. Files are not removed when the job is deleted (`app.py:1779-1793`). MCP correlates uploads to completed jobs by normalized filename, not by an audio identity (`mcp_proxy.py:224-290`), so same-name files and copies can be ambiguous. | `recordings` plus a root ID and relative media path. Keep file bytes outside SQLite; allow multiple jobs to refer to one recording without automatically deduplicating. |
| Converted audio and processing intermediates | Converted WAV is written under `outputs/<group>/<job_id>/` and reused if it exists (`app.py:1011-1028`). Whisper chunks use a temporary directory (`whisper_worker.py:270-336`); worker argument/result JSON and live-segment NDJSON use system temporary files and are removed in `finally` (`app.py:421-520,543-582`, `diarize_worker.py:53-55,253-263`). | Converted WAV is an unindexed output and is deleted with the job directory. Temporary IPC is transient; there is no recovery/import contract for it. | `work/<run_id>/` for disposable intermediates. Record retained conversion as an artifact only if policy says it is durable. Stage and clean work dirs after terminal runs. |
| Job metadata and queue | In-memory `jobs`, `_queue_order`, `asyncio.Queue`, `_active_pids`, and `_live_segments` (`app.py:263-295`). Durable index `outputs/jobs.json` plus `outputs/<group>/<job_id>/job.json` (`app.py:338-400`). Job submission writes both; startup reads the index then uses per-job JSON when present, and marks in-progress jobs as errors after restart (`app.py:360-399,411-418`). | `job.json` contains fuller metadata; `jobs.json` is the index and MCP's source for listings/group counts. The copies can conflict, and startup chooses per-job JSON without conflict reporting. If the index is absent, startup does not scan job directories. Deleting a job removes its output directory and index entry but leaves uploaded audio. No retry endpoint exists; resubmission creates a new public ID. | `jobs` and `job_events` with one transactional authority; preserve public IDs and settings snapshot. Queue state is durable; treat interrupted runs honestly and do not claim mid-audio resume. |
| Generated transcript and edits | Initial `*_words.json`, TXT, and SRT are written by `_process_job_inner` (`app.py:1090-1127`). Editor reads `/api/words/{id}` and audio (`app.py:1933-1954`, `templates/editor.html`). Speaker rename/merge mutates JSON `words`/`speakers` and regenerates TXT/SRT (`app.py:1966-1993,2000-2074`). Manual `/api/transcript/{id}` writes only TXT (`app.py:1957-1964`). | At creation, JSON `words` is the only structured, timed representation; it includes diarized speaker labels. It is not preserved as immutable machine output: speaker edits overwrite it. Manual TXT edits are independent and do not update JSON/SRT. Therefore there is no single canonical representation for all edits and the machine-vs-human boundary is lost. MCP preview reads TXT, while timestamped MCP retrieval reads JSON (`mcp_proxy.py:576-670`, `search_transcripts` around `1266-1460`). **Migration decision:** preserve each legacy artifact as-is; if a valid word JSON exists, import it as a structured revision and keep any differing TXT as a separate text-only revision/conflict candidate. Never synthesize timed words or edited text. New machine output becomes immutable; structured editor changes create a child revision; text-only edits remain explicitly unaligned until reviewed. | `transcript_revisions` plus ordered `segments` with embedded versioned word payloads and revision-scoped speakers. `jobs.current_revision_id` is the selected authority. Exports are derived artifacts, not authorities. A text-only revision may have no timing. |
| Speakers | There is no separate durable speaker store. Names are in `*_words.json` `speakers` and each word's `speaker` field. Rename/merge updates these, then rebuilds exports (`app.py:1966-2074`). | Speaker labels have meaning only within a transcript; the UI expects rename-everywhere behavior (`templates/editor.html`). Source IDs/labels and display names are conflated in the file. | Revision-scoped speaker identities/labels; word references remain stable within their revision. A rename/merge is a new revision, not an overwrite. |
| Text/subtitle exports | TXT, SRT and timestamped JSON are under each output job directory. `/api/preview` reads text, `/api/download` streams files; editor manual save changes TXT and speaker edits regenerate TXT/SRT (`app.py:1829-1852,1957-1996`). | Files are visible through browser and MCP. TXT can diverge from JSON/SRT after manual edits; JSON can diverge from machine output after speaker edits. Job deletion removes these files. Manual editing of exports is currently supported only for TXT through the API. | `artifacts` metadata points to root-relative export files. Define exports as generated from a chosen revision; retain separately imported legacy exports and surface mismatch rather than silently choosing one. |
| Groups | Group names live in each job's metadata and are inferred from directories (`app.py:399-408`). Create makes a directory; move physically moves the job directory and updates paths (`app.py:1860-1927`). MCP derives groups/counts from the jobs index (`mcp_proxy.py:295-302`). | Group identity is a mutable display name tied to a filesystem path; empty groups can disappear from MCP's job-derived listing. Moving a job can fail between directory move and metadata save. | Stable `groups.id` and display name; job-to-group FK. Group changes update metadata only and never relocate stored media/artifacts. |
| Dictionaries | Global `outputs/dictionary.json` and group `outputs/<group>/dictionary.json`; group entries overlay global entries (`app.py:920-945`). API reads/writes JSON (`app.py:2040-2089`); transcription applies merged corrections before diarization (`app.py:1061-1071`). | Global and group same-key values conflict by current precedence: group wins. JSON shape/order and malformed-file handling are weakly validated. No delete/retention API. | `dictionary_entries` with scope, key, replacement and stable order; keep group-over-global precedence and preserve source provenance during import. |
| Compute settings and reports | `COMPUTE_SETTINGS_PATH` (default `config/compute.json`), validated and atomically replaced by `ComputeSettingsStore` (`compute_settings.py:151-260`; app API `app.py:1382-1433`). Latest compatibility report is best-effort `compute-report.json`; report lookup is only in-memory (`app.py:1440-1609`). | Compute settings are operator configuration, not job records. Accepted jobs snapshot compute settings; reports are diagnostics and may disappear on restart. | Keep these outside the SQLite migration. Job snapshots and observed execution details belong with job/run records; do not move operator config or latest probe report into the app DB in task 01. |
| Model catalogue and verification | Packaged `config/models.json` is read by `model_registry.py`; model cache/inventory comes from configured model caches. Catalogue is not mutated by runtime. Smoke verification is in-memory (`app.py:55-89,1218-1304`). | Packaged model definitions and external model cache have distinct ownership; job stores selected model ID and execution metadata. | Keep catalogue/cache separate. Snapshot model ID/source/revision in a run so later catalogue edits do not rewrite history. |
| MCP search/retrieval state | Search scans output directories and TXT; timestamped reads request `/api/jobs/{id}` and `/api/preview/{id}/json` (`mcp_proxy.py:576-670,1360-1460`). Model catalogue cache is in memory (`mcp_proxy.py:91-104`). | Search has bounded substring scanning and cursor state; segment hashes/cursors derive from current JSON content. Proxy has no durable job/transcript authority. | Keep the proxy an API client. Preserve scoped search, response limits, cursor semantics, segment content/hash contract and revision-aware cursor invalidation in the app/repository boundary. |
| Worker IPC and temporary files | Parent creates argument/result JSON and segments NDJSON via `NamedTemporaryFile`; workers consume/write those files; parent removes them (`app.py:421-520`, `whisper_worker.py`, `diarize_worker.py`). Conversion/chunk temporaries are separate. | These are transient coordination, not records. A crash may leave temporary files; no repository-level cleanup/recovery process exists. | Keep IPC outside the DB. Use run-scoped work roots and best-effort startup reconciliation; never mistake partial IPC for completed output. |
| Chat, analysis, annotations, backups | No durable chat/analysis/annotation persistence or SQLite-aware backup tooling found in inspected app, proxy, UI, or tests. | Do not invent records or import features from outside the checkout. Filesystem/DB backups remain an operator gap. | No chat tables in initial schema. Add backup/restore and report-only media reconciliation to operations work before cutover. |

## Legacy conflict and authority rules

1. Do not select one of `jobs.json` and `job.json` silently when their shared
   fields disagree. Record both source hashes/paths, report field-level
   conflicts, and require an explicit resolution policy. Preserve unknown
   fields in versioned source provenance.
2. Do not infer edited transcript content from a TXT/JSON/SRT mismatch.
   Preserve each readable source independently. Word JSON is structured and
   timestamped; TXT is the text currently returned by the plaintext endpoint;
   neither proves which one is the latest human edit.
3. Keep malformed/unreadable records isolated and report them; continue
   importing unrelated valid records. Report unindexed directories, missing
   files, duplicate IDs, same-name audio, and external paths that lack a root
   mapping. Do not deduplicate or delete by checksum.
4. Importing is non-destructive and repeatable. Source files remain untouched;
   changed sources after a checkpoint require a new report/reconciliation, not
   an implicit overwrite of imported rows.

## Deletion and publication design (review findings 1 and 2)

The audit above describes current behavior. The migration design for the two
gaps it exposes is specified in `docs/sqlite/contracts.md`:

- **Deletion (§4).** There is no cascading metadata deletion. The chosen protocol
  is durable tombstones: a job becomes `deletion_state='cleanup_pending'`, its
  artifact rows flip to `state='delete_pending'` while retaining
  `root_id`/`relative_path`, and rows are removed only after every file is
  confirmed gone. Recording (media) deletion is a separate operation guarded by
  a reference count re-checked inside `BEGIN IMMEDIATE`, which is the
  serialization boundary that prevents a reference/deletion race. Active jobs
  require terminal worker confirmation before any output is unlinked.
  Reconciliation is report-first: an unreferenced file is never authorization to
  delete it. This replaces the earlier prose that promised a cascade over rows
  the cleanup path still needed.
- **Publication (§5).** Every revision/export generation is written to a unique
  immutable path (no group name, no reuse across generations). Bytes are staged
  and renamed outside any transaction; promotion of artifact rows and
  `current_revision_id` is a single `BEGIN IMMEDIATE` commit. A DB failure
  therefore leaves the previously selected revision pointing at its own
  untouched files — the new bytes are orphans, never the target of old metadata.
  `(root_id, relative_path)` uniqueness makes an accidental overwrite a
  constraint error. Preview/download resolve through artifact metadata, and
  legacy imports keep their original filenames as immutable artifact rows, so
  those routes no longer depend on a mutable job filename.

Ownership and concurrency invariants are in §3, the typed record/service surface
in §6 plus `docs/sqlite/records.md`.

## Second contract-review revisions (findings 1–5)

The design changed, not just its wording; the sections below replace earlier
statements that contradicted each other.

- **Success finalization (§3.5).** The old trio of prerequisites was circular
  (selecting a revision required its run to be terminal, terminalizing a run
  required a promoted revision, and completing the job required both). Resolution:
  `Repository.finalize_success` validates ownership and `row_version`, inserts the
  revision/segments/speakers/artifact rows, marks the run terminal, selects the
  revision, updates job status and pointers, and appends the event in **one**
  `BEGIN IMMEDIATE`; every precondition is evaluated against that transaction's
  final state, and no step requires a pre-existing selection. Artifact bytes are
  already on disk at unique immutable paths (§5.1–5.2), so a failed commit leaves
  the job in `building_outputs` with no rows and only unreferenced orphan files —
  never a half-finalized success. `RunResult` no longer admits `complete`; it is
  the non-success type for `finish_run`, which is now explicitly *not* the success
  path. Editing, reselecting, and repairing exports on a terminal run are the three
  separate commands in §3.4a–c.
- **Plaintext vs timed authority (§3.6, §10.1).** `jobs.current_revision_id` is the
  plaintext authority for TXT; `jobs.timed_revision_id` is the authority for
  words/JSON/SRT/MCP timings. A genuinely TXT-only job has no timed revision and
  keeps today's words/SRT 404s. A **timed** job receiving a plaintext edit keeps
  `timed_revision_id` unchanged, so words/SRT remain available exactly as today;
  the preserved timings belong to the structured source and are explicitly not an
  alignment of the edited text. Changing that is an unapproved API change blocked
  on Q2. The route characterization test now asserts this behavior directly.
- **Cancellation recovery and worker confirmation (§4.3, §9.1, §9.3–9.5).**
  `cancel_requested` can now end in `canceled`, `failed`, or `interrupted`
  depending on durable process facts, with startup recovery specified per case
  (queued/no worker, worker dead, worker alive, dead-mid-cancel, liveness
  unknowable). `runs.worker_stopped_at_us` is affirmative proof that no process can
  still write, obtained by reap→wait→probe, and it is the gate evaluated inside the
  deletion transaction; a status label alone authorizes nothing. Unprovable
  liveness yields `interrupted`, `409 worker_unconfirmed` on deletion, and an
  auditable `operator_confirmation` row (Q11) to clear the block.
- **Composable filesystem/DB layers (§5.1–5.2, §6).** `ArtifactService.prepare`
  writes bytes and commits nothing, returning `PreparedArtifact` with the
  `artifact_id` already fixed (and no `generation` in the path); exactly one
  `Repository` unit of work commits rows, pointers and run/job state.
  `ArtifactService.publish` was removed because it could not express whether it
  committed, which is how independently committing layers appear. Overwrite
  protection is the no-clobber staging→final move; `UQ(root_id,relative_path)` is
  only an after-the-fact check.
- **Supersession vs deletion authorization (§5.4–5.5, Q9).** Promotion no longer
  marks superseded artifacts `delete_pending`; it authorizes nothing. Superseded
  exports are retained while Q9 is unresolved, resolution is deterministic
  (`generation DESC, created_at_us DESC, id DESC`), and a selected historical
  revision with missing exports is regenerated from immutable revision data by
  `ExportService.prepare_exports` (write-free) followed by one
  `Repository.select_revision`, conditional on the pointer not moving. Genuinely
  unreferenced leftovers stay report-only.

Ten design walkthroughs (first success, stale edit, plaintext save + timed
retrieval, queued-cancel crash, active-cancel crash, partial publication/failed
commit, historical reselection with regeneration, cross-attempt unresolved worker,
split-pointer timed-export repair, concurrent pointer change during preparation)
are in `contracts.md` §17. They are design checks against the written contract,
not fault-injection results.

## Third contract-review revisions (findings 1–4)

- **Worker safety across attempts (§3.7, §4.2–4.3, §9.1, §9.3–9.5).** The previous
  contract checked worker confirmation on the latest run only. A recovery could
  close Run 1 as `interrupted` with `worker_stopped_at_us` NULL, retry could then
  create Run 2 (the one-open-run index does not block it, because Run 1 already has
  `ended_at_us`), Run 2 could complete with its own confirmation, and deletion
  would inspect only Run 2 while Run 1's writer might still be alive. Resolution:
  one named predicate, canonical in `contracts.md` §3.7 (SQL in §9.4), evaluated
  over **every** run of the job inside the retry-insert, worker-claim and deletion
  transactions:
  `provenance='runtime' AND ended_at_us IS NOT NULL AND worker_stopped_at_us IS NULL
  AND status <> 'queued'`. (An earlier draft of this section printed only
  `ended_at_us IS NOT NULL AND worker_stopped_at_us IS NULL`; that fragment is
  superseded — it dropped `provenance` and `status`.) Confirmation is
  never copied between runs, so a newer attempt cannot clear an older block. Run
  provenance is typed (`runtime` vs `legacy_import`): imported historical rows
  cannot still write and need no `worker_stopped_at_us`, so a legacy job stays
  deletable without asserting that an unknown historical worker is stopped, while
  a never-launched `queued` run is closed with the field set because nothing was
  ever handed to a worker. The single-GPU-worker guarantee is enforced at the
  claim: a slot is handed out only when no unresolved row exists anywhere **and**
  each recorded PID probes dead; an unexecutable probe means "not stopped".
- **Edit creation vs selection vs export repair (§3.4a–c, §5.5, §6, §17 W9/W10).**
  `commit_revision` both inserted a new `RevisionDraft` and was used in prose to
  select or repair existing revisions. Split into three commands with separate
  input records (`EditRevision`, `SelectRevision`, `ArtifactAttachment`), each with
  its own transaction, preconditions and conflict behavior. Repair now validates
  the **role's own** pointer — `timed_revision_id` for JSON/SRT,
  `current_revision_id` for TXT — so after a plaintext save
  (`current_revision_id=R2`, `timed_revision_id=R1`) repairing R1's SRT succeeds
  instead of comparing against R2 and failing, and it never creates a revision or
  silently reselects plaintext.
- **Typed records carry what the workflow needs (§5–6, `records.md`).**
  `timed_revision_id` added to `JobDetail`, `JobSummary` and `RevisionOutcome`
  consumers; `PreparedArtifact` names its `job_id`/`run_id`/`revision_id` so the
  commit can validate target ownership transactionally instead of inferring it;
  revision ids are allocated before filesystem preparation and carried through
  draft → preparation → commit; `Unset` is a concrete single-instance sentinel type
  (not `object()`, which would accept any value in a union); `expected_version` is
  explicit everywhere and the `FinalizeSuccess.expected_version = 0` default is
  gone.
- **Smaller contradictions.** `row_version` increments exactly once per successful
  logical mutation and not at all for an idempotent no-op; transcript selection is
  no longer a status transition, so a `failed` job whose older revision is
  selected stays `failed` (the matrix row that turned `failed` into `complete` is
  removed); task 03 is the legacy importer only, with the runtime worker adapter in
  task 05, artifact preparation in 04 and export rendering/repair in 07; §10.1 no
  longer claims a `revision_id` field that the characterized words fixture does not
  contain — that is recorded as a separate, unapproved additive API proposal.

## Fourth contract-review revisions (findings 1–4)

- **Declarations are materializable, and that is now checked (§`records.md`, new
  `tests/test_sqlite_record_declarations.py`).** `FinalizeSuccess` declared the
  required `expected_version` after the defaulted `observed_compute_json`, so the
  ordinary dataclass raised `TypeError: non-default argument follows default
  argument` — it could not be constructed as written. Fixed by ordering, not by
  keyword-only dataclasses: the file's documented format is now explicit ("these
  blocks are the concatenation of `storage/records.py`, header first"), and the
  new test materializes all 8 blocks as one module, resolves every annotation with
  `typing.get_type_hints` (so a reference to an undeclared type fails rather than
  hiding behind `from __future__ import annotations`), and constructs every one of
  the 48 records from its required fields. `expected_version` is still mandatory
  and asserted to be the last required field.
- **Repair and historical selection are separate service paths (§3.4b, §5.5, §6,
  W7, W9).** `ensure_exports(public_id, revision_id, role, kinds)` meant two
  different things with identical arguments: W7 repaired *and* selected, W9
  repaired without selecting. Replaced by `ExportService.prepare_exports`
  (read/render/prepare only — no row, no pointer, returns `PreparedExports` with
  the observed pointer/version, empty `prepared` when nothing was missing) and
  `ExportService.repair_exports` (prepare + exactly one `attach_artifacts`).
  Selection is `TranscriptService.select_revision`, which now takes
  `prepared_artifacts` and is the only place a pointer moves; the caller's
  `expected_current_revision_id`/`expected_version` are preserved, never re-based
  from freshly observed values, and a race surfaces as `stale_job`/
  `stale_revision`. Selection never calls a repair helper that commits first.
- **Run-audio repair is explicitly out of scope (§3.4c, `records.md`).**
  `ArtifactAttachment` accepted `role='run_audio'` while demanding
  `revision_id`/`expected_revision_id` — a precondition no audio row can satisfy,
  since audio has no revision pointer. Fixed by type, not by prose: a new
  `AttachmentRole = Literal['current_text','timed']` is the attachment surface,
  `ArtifactRole` (including `run_audio`) remains the *resolution* role for reads,
  `role='run_audio'` is a `ValidationError` in `attach_artifacts`, and
  `PreparedArtifact.revision_id` is `str | None` with `None` → SQL `NULL`. The
  schema CHECK was tightened to `(kind='audio_conversion') = (revision_id IS
  NULL)`, so audio cannot masquerade as revision-targeted. Audio rows are attached
  by `finalize_success`, i.e. by the run lifecycle that produces them; no
  converted-audio repair feature was invented to justify the interface.
- **Missing boundary types defined; one code per condition (§`records.md` 6.1–6.2,
  §3.7).** `WorkerProbe`, `WorkerClaim`, `RecoveryReport` and
  `OperatorConfirmation` were named in "exact" signatures but declared nowhere;
  all four are now typed cross-task records owned behaviourally by task 05.
  Error codes are now stable and distinct: `worker_unconfirmed` is the single
  code for "the may-still-write predicate blocks this, liveness unproven"
  (`create_run`, `authorize_deletion`, inconclusive claim probe), while
  `worker_still_running` is reserved for the claim path's *positive* PID evidence
  of a live writer. The retry row, transition matrix, §3.7 and W8 previously mixed
  the two; they now agree. The implementation-stage worker-safety test list was
  extended to open-run global blocking, terminal-unconfirmed blocking, fail-closed
  claim/spawn/PID crash windows, provenance-based import exclusion, and
  newer-run-cannot-hide-older-run.

## Fifth contract-review revisions (findings 1–4)

- **Domain errors now have one construction scheme that a test enforces
  (`records.md` §6, `tests/test_sqlite_record_declarations.py`).** `§6` declared
  the six error types with annotated attributes only
  (`class DomainError(Exception): code: str; message: str`). Such a class defines
  no `__init__`, so `DomainError(code=..., message=...)` raises `TypeError` and
  an instance built through the documented form never exposes `code`/`message` —
  verified directly before the fix. Every downstream task would have had to
  invent its own constructor. Fixed with one minimal scheme, no framework and no
  new dependency: `code` and `message` are required (positional or keyword),
  each subtype's details are keyword-only with the default shown
  (`Conflict.current`, `Conflict.detail`, `ValidationError.field`,
  `NotFound.entity_kind`/`entity_id`, `StorageError.root_id`/`relative_path`,
  `StorageUnavailable.retryable`), the constructor assigns every declared
  attribute, `str(err)` renders `"<code>: <message>"` and `Exception.args[0]` is
  the message. The taxonomy and HTTP mapping (400/404/409/500/503) are unchanged.
  The declaration test now resolves annotations on the exception classes as well
  as the records, constructs all six errors through that interface, asserts
  `code`/`message`/details/defaults/`str()`, and checks every type is a
  `DomainError` subclass. A mutation check (restoring the annotation-only
  declarations) fails two of the new tests with
  `TypeError: ValidationError() takes no keyword arguments`.
- **The obsolete worker-safety formula is gone from the handoff (§3.7/§9.4
  canonical).** `tasks/01-contracts.md` still carried an earlier one-line
  `may_still_write` fragment that omitted `provenance`, omitted
  `status <> 'queued'` and said nothing about open runs. The fragment is removed
  rather than reproduced: the handoff now cites the canonical definition in
  `contracts.md` §3.7 and §9.4 instead of maintaining a second copy, and the
  distinctions it must keep (per-job vs global claim, open vs terminal-unconfirmed,
  claim target vs other blocking runs, runtime vs `legacy_import`, positive PID
  evidence vs unproven liveness) are written out.
- **"Last required field" is now asserted, not implied.** Renaming was not
  needed: the test keeps its name and states both claims — `expected_version`
  precedes the first defaulted field and is the final field whose default is
  `MISSING`. Field order and optionality are unchanged.
- **Bounded consistency audit (no redesign).** Checked `§3.4c`/`§5.5` (repair vs
  selection, empty preparation, role-specific pointer checks, races), `§3.7`/
  `§9.4` (global blocking, claim/spawn/PID windows), `§6` (signatures against
  `records.md`) and `§17` W7/W9/W10 (command choice, transaction count, caller
  preconditions). Findings: repair never selects, selection never calls a
  committing repair helper, preparation never re-bases the selecting caller's
  expectations, and run-audio repair stays out of scope
  (`AttachmentRole = Literal['current_text','timed']`, `ArtifactRole` keeps
  `run_audio` for reads). One stale shape did surface — `Conflict{..., detail:
  {runs: ['run1']}}` in §17 W8 was a JSON-ish mapping where the declared field is
  a tuple — and was corrected to `detail=('run1',)`. No new architectural
  conflict was found; nothing here is a functional test of the declared
  interfaces.

## Completion review before merge (full source, not truncated)

Read in full at the reviewed head (`ef8a2df`) rather than in the excerpts the
earlier reviews saw: `contracts.md`, `records.md`, this audit,
`tasks/01-contracts.md`, `sqlite-migration-plan.md` and both test modules.

| Area | Conclusion |
|---|---|
| §3.4c / §5.5 repair vs selection | Repair sets no pointer (`attach_artifacts` step 6: "Both pointers are unchanged"); selection calls `prepare_exports` (write-free) then exactly one `Repository.select_revision` and never `repair_exports`; empty preparation is a no-op that still checks the version once (§3.4d, W7); each logical write is one `BEGIN IMMEDIATE`; the caller's captured expectations are never re-based by preparation (§3.4b); repair resolves the **role's own** pointer (W9's split-pointer case); run-audio repair is excluded by `AttachmentRole` and rejected in step 2/4. |
| §3.7 / §9.4 worker claim gate | Per-job retry/deletion and the global claim stay distinct; the claim target cannot bypass blockers on other runs; claim/spawn/PID windows fail closed; `legacy_import` exclusion rests on the §16 quiesced boundary; a newer confirmed run cannot hide an older unresolved one; `worker_still_running` (positive PID) and `worker_unconfirmed` (unproven) stay separated. **One gap found and fixed** (below). |
| §6 against `records.md` | Every cross-task input/output type is declared and reachable; required/default/nullable fields match the method semantics; errors have one construction and one serialization contract; transaction ownership is single-owner per command. **One drift found and fixed** (below). |
| §17 W7 / W9 / W10 | Each follows the declared commands and preconditions, never refreshes a caller expectation, and never conflates selection, editing and repair. Design checks only — no functional claim. |

Two corrections were required by that review, both inside task-01 scope and
neither a new architectural decision:

1. **The global claim gate omitted open runs.** §3.7 required (test (d)/(f)) that
   an open active run block a worker claim *globally*, and §3.7's classification
   table already marked open runs "true, via the open-run check", but the
   executable SQL in §9.4 — and the invariant-table row derived from it — only
   ranged over terminal runs (`ended_at_us IS NOT NULL`). Since
   `ux_runs_one_open` is per job, an open `transcribing` run in job A with a live
   writer did not block a claim for job B, and an open run that died before
   recording `worker_pid` freed the slot. The claim gate is now stated once, in
   §3.7 point 2 and §9.4, as `may_still_write` over all jobs **plus** every open
   `status<>'queued'` runtime run, with the queued claim target excluded by the
   `status <> 'queued'` term. `may_still_write(job)` itself is unchanged; the
   per-job retry/deletion checks keep relying on the one-open-run index and
   deletion's explicit no-open-run clause.
2. **Task 04's ownership row still claimed it "drives `attach_artifacts`
   repairs."** §3.4c and §6/§14 give repair to task 07's
   `ExportService.repair_exports`; task 04 prepares bytes and drives no
   repository command. The §14 row now says so.

No other substantive blocker was found, and neither correction changes a record
shape, an interface signature or a product decision. Finishing nits applied in
the same revision: the handoff and this audit no longer reproduce a second
"current" formulation of the worker predicate (they cite §3.7/§9.4), and two
negative declaration tests were added —
`test_domain_error_code_and_message_cannot_be_omitted` and
`test_domain_error_details_are_keyword_only`. Both were mutation-checked: giving
`DomainError.__init__` defaults for `code`/`message` failed the first, and
dropping the `*,` keyword-only marker from `Conflict.__init__` failed the second
(1 failed / 14 passed each time, `records.md` restored from a copy, tree clean).

## Current validation and limitations

- Focused source inspection completed for app persistence/API code, worker IPC,
  compute/model stores, browser editor calls, MCP reads/search, and existing
  tests.
- No production behavior was changed by task 01.
- **Final validation run for this head** — one captured run, Linux, Python 3.14.7,
  pytest 9.2.0, FastAPI 0.165.2, repository virtualenv (`.venv/bin/python -m
  pytest`):
  - `.venv/bin/python -m pytest tests/test_sqlite_contracts.py -v` → **8 passed,
    0 failed, 0 skipped** (0.24s), 3 warnings (ROUTE CHARACTERIZATION).
  - `.venv/bin/python -m pytest tests/test_sqlite_record_declarations.py -q` →
    **15 passed, 0 failed, 0 skipped** (0.04s), 0 warnings (DECLARATION
    VALIDATION; imports no application module, opens no database, writes
    nothing). The +2 over the previous round are the negative construction tests.
  - `.venv/bin/python -m pytest tests/ -q` → **276 passed, 0 failed, 0 skipped,
    0 errors** (4.12s), 4 warnings.
  - `git diff --check` → clean.
- The counts quoted in *earlier* rounds of this file (8 / 13 / 274 and the
  11-test declaration stage) are prior runs at earlier heads, not evidence for
  this one; they are retained only as history of the mutation checks.
- Warnings are all pre-existing and unrelated to this change: `app.py:411` and
  `fastapi/applications.py` `on_event` deprecations, a `starlette.testclient`
  `httpx2` deprecation, and a `pydantic_settings` incomplete-field-definition
  warning.
- The words characterization now also asserts the **absence** of a
  `revision_id` field at the top level and in every word object, matching
  `words-response.json`. This pins §10.1's separation of characterized current
  behavior from the proposed additive API change; it is not a claim that the field
  should exist.
- Manual-save characterization asserts the §10.1 behavior directly:
  words, SRT preview and SRT download are retrieved **after** a plaintext edit and
  compared to their pre-edit responses (identical, including `0.125001`-precision
  timings), while TXT serves the edited text.
- The 3 focused tests present before this revision grew to 8: two new route
  tests (speaker rename, speaker merge) plus preview/download resolution, and
  the previous helper-level speaker test was relabelled as a helper test rather
  than an API test.
- Drift detection was verified by mutation: changing `0.125001` to `0.125002` in
  `tests/fixtures/sqlite_contracts/api/words-response.json` failed two tests;
  the fixture was restored immediately and `git status` confirmed clean.
- Test isolation verified: `app.BASE_DIR`, `app.OUTPUT_DIR`, `app.JOBS_INDEX_PATH`
  and `app.UPLOAD_DIR` are redirected to a temporary root before the test
  client's startup event runs, so no real jobs index is read or rewritten and no
  repository `outputs/` pollution appears after a run.
- **A fresh base-branch baseline was captured for the previous review round**
  (base unchanged since: `feature/sqlite` is still `c082af7`, re-checked with
  `git ls-remote` for this head, so it is not re-run here and is labelled prior
  evidence, not fresh). A detached worktree at `feature/sqlite` = `c082af7b6f0ae5e24e32b5e9b56be857b6826686` was
  created (`git worktree add --detach`) and the same virtualenv interpreter was
  run against it: **252 passed, 1 skipped, 0 failed** (0.75s), 4 warnings. The
  skip is `tests/test_app_compute.py:344` (no worker interpreter in this sandbox),
  which is why the earlier symlinked-venv measurement read 253 passed. The task
  branch at this revision is 276 passed / 0 failed / 0 skipped; the difference is
  the +15 declaration-validation tests and the +8 route-characterization tests,
  and no base test regressed. The worktree
  was removed afterwards; no branch was modified.
- Drift detection for the declaration test was verified by mutation: moving
  `expected_version` back below `observed_compute_json` in `records.md`
  reproduced the original `TypeError` and failed 10 of the 11 declaration tests
  (the materialization fixture is shared); the file was restored from a copy and
  the suite returned to green. This is the same class of check used for the
  `words-response.json` mutation.
- Second declaration mutation check, for the §6 error scheme: restoring the
  annotation-only declarations (`class ValidationError(DomainError): field: str |
  None = None`, no `__init__`) failed
  `test_every_domain_error_constructs_through_the_documented_scheme` and
  `test_domain_error_details_carry_their_documented_values` with
  `TypeError: ValidationError() takes no keyword arguments` (2 failed, 11 passed
  at that moment); the file was restored from a copy and the suite returned to
  green at 13 passed.
- This is a source audit, not a deployment/data audit. No live filesystem,
  real interview, backup, cross-platform runtime, lock-contention, disk-full,
  migration, or crash-recovery behavior was exercised. The SQLite designs in
  `contracts.md` are proposed, not implemented, and are not validated by any run
  recorded here.
