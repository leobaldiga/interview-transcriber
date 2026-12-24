# SQLite shared records and interface types (typed appendix)

Status: **proposed declarations for tasks 02–10.** Dependency-free
(`dataclasses`/`typing` only) so every task imports the same shapes instead of
inventing its own. Nothing here is implemented; `records.py` does not exist at
this head. Semantics, ownership and transaction boundaries live in
`docs/sqlite/contracts.md` (§3, §4, §5, §9, §10); this file defines *shape*:
required fields, optionality, defaults, identifiers and versioning.

**Ownership labels in this file are historical (§14 numbering).** Where a task is
named here (e.g. "the runtime worker adapter (task 05)", "the legacy importer
(task 03)", "proposed declarations for tasks 02–10"), it uses `contracts.md`
§14's pre-reconciliation numbering. Canonical owners and dependencies are in
`docs/sqlite/ownership-matrix.md`; §7 below carries a canonical remap table.
This file is unchanged as the declaration authority: shapes, fields, defaults,
identifiers and versioning rules are unaffected.

**Declaration format.** The `python` blocks below are *not* illustrations: read in
order they are the concatenation of one module, `storage/records.py`, and they are
meant to be materializable exactly as written. The module begins with

```python
from __future__ import annotations

from collections.abc import Mapping
from dataclasses import dataclass, field
from typing import Any, ClassVar, Final, Generic, Literal, TypeVar, Union
```

and every block that follows is appended to it in document order. This is checked
mechanically, not asserted: `tests/test_sqlite_record_declarations.py` extracts the
blocks, prepends that header, executes the result, resolves every annotation on
both the record **and** the exception declarations with `typing.get_type_hints`,
constructs every record from its required fields and every domain error through
its documented constructor, so a required-after-default field, an undefined
referenced type, a broken sentinel, or an exception whose `__init__` does not
expose its declared attributes fails the test suite instead of being discovered by
task 02. Two conventions follow from that: forward references inside
annotations are legal (`from __future__ import annotations` makes them strings),
and any name a declaration references must be declared in this file.

Conventions used below

- `T | None = None` means the field is optional and defaults to absent.
- Every *record* declaration is an ordinary `@dataclass(frozen=True)` — no
  keyword-only dataclasses — so required fields must precede defaulted ones.
  `FinalizeSuccess` broke that rule; the validation test now catches it for the
  whole file. Domain errors are the exception to that convention: they are plain
  `Exception` subclasses with an explicit `__init__` (§6), which is why ordering
  does not constrain them.
- "Omitted" vs "explicit `None`" (§3.4) is expressed with a real sentinel class,
  not `object()`: `UnsetType` has no instances other than `Unset`, so a type
  checker can exclude it from normal values. See §6.
- `us` = integer UTC epoch microseconds (internal). Public/import boundaries use
  ISO-8601 UTC strings with microseconds; both are preserved on import.
- All records are frozen value types except `*Draft` inputs and report
  accumulators.
- Schema/record versioning: `SCHEMA_VERSION` (DB) and `REPORT_SCHEMA_VERSION`
  (import report) are integers; `settings_schema_version` is stored per job/run
  so old JSON can be reinterpreted rather than guessed.
- Identifiers: `public_id` is the user-visible job ID (legacy-compatible,
  unchanged). `group_id`, `recording_id`, `run_id`, `revision_id`, `speaker_id`,
  `artifact_id`, `import_id` are UUID strings. `id` inside artifact/segment
  records is the artifact/speaker ID when it appears alone.

## 1. Catalog: jobs, runs, groups

```python
JobStatus = Literal["queued","transcribing","diarizing","merging",
                    "building_outputs","complete","failed","interrupted",
                    "canceled","cancel_requested"]

@dataclass(frozen=True)
class JobDraft:
    filename: str                        # display/original name, NOT a path
    settings_json: str                   # canonical JSON text, versioned
    settings_schema_version: int
    public_id: str | None = None         # None -> repository allocates
    recording_id: str | None = None
    group_id: str | None = None          # None -> "Ungrouped"
    language_code: str | None = None
    num_speakers: int | None = None
    created_at_us: int | None = None     # None -> now()

@dataclass(frozen=True)
class Job:
    public_id: str
    status: JobStatus
    filename: str
    settings_json: str
    settings_schema_version: int
    row_version: int                     # optimistic concurrency token (§3.4)
    created_at_us: int
    recording_id: str | None = None
    group_id: str | None = None
    language_code: str | None = None
    language_probability: float | None = None   # retained as produced, unrounded
    num_speakers: int | None = None
    completed_at_us: int | None = None
    error_code: str | None = None
    error_summary: str | None = None
    current_run_id: str | None = None
    current_revision_id: str | None = None      # TXT authority (§3.6)
    timed_revision_id: str | None = None        # words/JSON/SRT authority (§3.6)
    deletion_state: Literal["cleanup_pending"] | None = None

@dataclass(frozen=True)
class JobSummary:                        # list surface; never carries segments
    public_id: str
    status: JobStatus
    filename: str
    created_at_us: int
    group_id: str | None = None
    language_code: str | None = None
    num_speakers: int | None = None
    duration_s: float | None = None      # from selected revision, if any
    current_revision_id: str | None = None
    timed_revision_id: str | None = None  # needed to detect split pointers without a detail read
    deletion_state: Literal["cleanup_pending"] | None = None

@dataclass(frozen=True)
class JobQuery:
    group_id: str | None = None          # None = any group
    status: tuple[JobStatus, ...] = ()   # empty = any status
    text: str | None = None              # filename substring, case-insensitive
    created_from_us: int | None = None
    created_to_us: int | None = None
    include_deleted: bool = False        # tombstones excluded by default
    limit: int = 50                      # 1..200, validated
    cursor: str | None = None            # opaque, bound to this filter set
    order: Literal["created_desc","created_asc"] = "created_desc"

@dataclass(frozen=True)
class RunDraft:
    requested_settings_json: str
    settings_schema_version: int
    # Who is creating this row. The runtime worker adapter (task 05) always
    # passes "runtime"; the legacy importer (task 03) always passes
    # "legacy_import". Written once, never updated (§3.7).
    provenance: Literal["runtime","legacy_import"]   # required: no default,
                                                      # so an importer cannot silently
                                                      # mislabel a run as runtime
    model_source: str | None = None
    model_revision: str | None = None
    model_snapshot_json: str | None = None
    requested_compute_json: str | None = None

@dataclass(frozen=True)
class RunResult:                          # written by finish_run — NON-SUCCESS ONLY
    status: Literal["failed","interrupted","canceled"]
    ended_at_us: int
    observed_compute_json: str | None = None
    error_code: str | None = None
    error_summary: str | None = None
    # "complete" is deliberately not a member: a run reaches complete only via
    # Repository.finalize_success (contracts.md §3.5), which also creates and
    # selects the revision in the same transaction. Allowing RunResult to say
    # "complete" would recreate the circular prerequisite §3.5 removed.

@dataclass(frozen=True)
class Run:
    id: str
    job_id: str
    attempt: int                          # 1-based; unique per job
    status: JobStatus
    provenance: Literal["runtime","legacy_import"]   # who created this row (§3.7)
    started_at_us: int | None = None
    ended_at_us: int | None = None        # NULL == open attempt (ux_runs_one_open)
    stage: str | None = None
    worker_pid: int | None = None         # recorded at claim, for reaping (§9.4)
    worker_stopped_at_us: int | None = None   # proof no process can still write
    cancel_requested_at_us: int | None = None
    requested_settings_json: str | None = None
    settings_schema_version: int | None = None
    model_source: str | None = None
    model_revision: str | None = None
    model_snapshot_json: str | None = None
    requested_compute_json: str | None = None
    observed_compute_json: str | None = None
    error_code: str | None = None
    error_summary: str | None = None

@dataclass(frozen=True)
class Group:
    id: str
    name: str
    created_at_us: int
    updated_at_us: int

@dataclass(frozen=True)
class JobEventDraft:                      # append-only diagnostic record
    kind: str                             # "status","cancel","delete","promote",...
    at_us: int
    run_id: str | None = None
    stage: str | None = None
    message: str | None = None
    details_json: str | None = None
```

## 2. Transcript revisions, segments, speakers

```python
RevisionOrigin = Literal["machine","structured_edit","text_only_manual",
                         "text_only_import","legacy_unknown"]

def allocate_revision_id() -> str: ...     # uuid4 hex; called by the command owner
def allocate_artifact_id() -> str: ...     # uuid4 hex; called before bytes are written

@dataclass(frozen=True)
class RevisionDraft:
    id: str                               # allocated BEFORE filesystem preparation
    origin: RevisionOrigin
    run_id: str
    has_timing: bool
    # timed revisions: segments + speakers; text-only: text_body only
    segments: tuple["SegmentDraft", ...] = ()
    speakers: tuple["SpeakerDraft", ...] = ()
    text_body: str | None = None          # exact text, verbatim, no prefixes
    parent_revision_id: str | None = None
    language_code: str | None = None
    duration_s: float | None = None
    source_provenance_json: str | None = None   # parent run, selected_at_us, ...
    unknown_fields_json: str | None = None      # legacy unknowns, retained
    created_at_us: int | None = None

@dataclass(frozen=True)
class TranscriptRevision:
    id: str
    job_id: str
    run_id: str
    origin: RevisionOrigin
    created_at_us: int
    has_timing: bool
    parent_revision_id: str | None = None
    language_code: str | None = None
    duration_s: float | None = None
    num_speakers: int | None = None
    text_body: str | None = None          # set iff has_timing is False
    source_provenance_json: str | None = None
    unknown_fields_json: str | None = None

@dataclass(frozen=True)
class SpeakerDraft:
    ordinal: int
    label: str

@dataclass(frozen=True)
class Speaker:
    id: str
    revision_id: str
    ordinal: int
    label: str

@dataclass(frozen=True)
class SegmentDraft:
    ordinal: int                          # contiguous from 0 within the revision
    text: str
    start_s: float | None = None          # None only for untimed drafts
    end_s: float | None = None
    speaker_label: str | None = None      # resolved to speaker_id on insert
    word_data_json: str | None = None     # timing/probability detail, verbatim

@dataclass(frozen=True)
class Segment:
    revision_id: str
    ordinal: int
    text: str
    start_s: float | None = None
    end_s: float | None = None
    speaker_id: str | None = None
    word_data_json: str | None = None

@dataclass(frozen=True)
class SegmentQuery:
    start_after_s: float | None = None
    start_before_s: float | None = None
    limit: int = 200
    offset: int = 0                       # segment paging is offset-based,
                                          # unlike jobs/dictionary cursors
```

`has_timing=False` with a non-empty `segments` tuple, or `has_timing=True`
without timing on a segment, is a `ValidationError` (§3.1).

## 2b. Identifier allocation (before any bytes are written)

Every id used in a file path must exist before `ArtifactService.prepare` writes a
byte, and the same value must be carried into the commit unchanged.

| Id | Allocated by | When | Carried as |
|---|---|---|---|
| job | `create_job` / `accept_job` (§9.2) | job creation | `public_id` |
| run | atomic acceptance / `Repository.create_run` | inside the run-insert transaction | `Run.id` |
| revision | `allocate_revision_id()` by the **command owner** | **before** filesystem preparation | `RevisionDraft.id`, and inside `relative_path` |
| artifact | `allocate_artifact_id()` inside `ArtifactService.prepare` | before staging | `PreparedArtifact.id`, and inside `relative_path` |
| generation | the repository, **inside** the commit (`MAX(generation)+1` per `(job_id, kind)`) | during the insert | `Artifact.generation`; never in a path |

> **Amendment (approved 2026-12-22, task 04, decision B(i)).** Legacy imports
> are the one exception on the run row: `Repository.import_legacy_record` takes
> caller-allocated run ids (`allocate_run_id()`, declared here alongside
> `allocate_revision_id()`), because each transcript candidate and artifact row
> must name its target run inside the same call. The command never reallocates
> an id the caller passed, so rule 2's commit-carries-the-same-value property
> holds unchanged.

Rules:

1. `ArtifactService.prepare(public_id, run_id, revision_id, kind, data)` receives
   the already-allocated revision id and returns a `PreparedArtifact` whose
   `job_id`/`run_id`/`revision_id` name the exact target rows.
2. A commit never reallocates: the inserted revision's id **is** `draft.id`, and
   every `PreparedArtifact.revision_id` must equal it. A mismatch is
   `Conflict{code:'artifact_target_mismatch'}` and the transaction rolls back —
   the bytes stay as report-only orphans.
3. `audio_conversion` is the one kind with no revision target: `run_id` is set and
   `revision_id` is `None`, which becomes SQL `NULL` — the same value the column
   stores, so no empty-string sentinel exists anywhere (§2.1 `CHK`, §3.4c).
4. Rejected alternative: letting `prepare` mint the revision id. That would make
   the path and the row independent facts and is precisely the disagreement this
   rule prevents.

## 3. Artifacts: publication and deletion records

```python
ArtifactKind = Literal["audio_conversion","transcript_txt","subtitle_srt",
                       "transcript_json","other"]
ArtifactState = Literal["staged","published","delete_pending","deleted","missing"]

# Resolution roles (§5.5): which authority a read resolves through.
ArtifactRole = Literal["current_text","timed","run_audio"]

# Attachment roles (§3.4c): which authority `attach_artifacts` may repair. A
# repair proves the pointer it serves still names the target, so only roles that
# *have* a revision pointer are attachable. Run audio has no revision pointer, so
# it is not repairable through `attach_artifacts` (§3.4c step 2):
# `audio_conversion` rows are attached by the run-lifecycle write that produces
# them (`finalize_success`), and are resolved for reads by role `run_audio`.
AttachmentRole = Literal["current_text","timed"]

@dataclass(frozen=True)
class PreparedArtifact:                   # P1/P2 result — bytes on disk, NO row
    id: str                               # artifact_id allocated before writing
    kind: ArtifactKind
    # Target ownership: the exact rows this artifact will be attached to. The
    # commit validates these against the transaction's final state (§3.4c) and
    # rejects any mismatch with Conflict before inserting. Never inferred later.
    job_id: str
    run_id: str
    revision_id: str | None               # None iff kind="audio_conversion" (§2.1 CHK)
    root_id: str
    relative_path: str                    # unique, immutable, no generation in path
    size_bytes: int
    sha256: str
    media_type: str | None = None
    staging_path: str | None = None       # pre-rename location, reporting only
    # `generation` is deliberately absent: it is assigned inside the commit (§3.5)

@dataclass(frozen=True)
class PreparedExports:                   # ExportService.prepare_exports result (§5.5)
    public_id: str
    revision_id: str
    role: AttachmentRole
    prepared: tuple[PreparedArtifact, ...]   # () when nothing was missing
    # Pointer/version values *read* by the preparation step, for callers that are
    # repairing. A selecting caller must pass its own captured expectations
    # instead (§3.4b/§5.5) — never these, or a stale expectation would silently
    # become a fresh one. Preparation itself writes nothing, so this record is
    # evidence, not an authorization.
    observed_pointer: str | None
    observed_version: int

@dataclass(frozen=True)
class FinalizeSuccess:                    # input to Repository.finalize_success (§3.5)
    run_id: str
    revision: RevisionDraft               # origin="machine", has_timing per result
    prepared_artifacts: tuple[PreparedArtifact, ...]
    ended_at_us: int
    expected_version: int                 # jobs.row_version precondition; REQUIRED
    observed_compute_json: str | None = None
    # Field order is load-bearing: every required field precedes every defaulted
    # one, so the ordinary (non-keyword-only) dataclass is constructible. This
    # class previously failed with "non-default argument follows default argument";
    # tests/test_sqlite_record_declarations.py now materializes the whole file.

@dataclass(frozen=True)
class FinalizeOutcome:
    job: Job
    run: Run
    revision: TranscriptRevision
    artifacts: tuple[Artifact, ...]

@dataclass(frozen=True)
class RevisionOutcome:                    # result of all three §3.4 commands
    job: Job                              # post-commit row: pointers + row_version
    revision: TranscriptRevision          # created (3.4a) or pre-existing (3.4b/3.4c)
    artifacts: tuple[Artifact, ...] = ()
    created_revision: bool = False        # True only for commit_edit_revision
    pointers_changed: tuple[str, ...] = ()   # exact pointer fields mutated; () for 3.4c

# --- 3.4a: create (and optionally select) a new edit revision -------------
@dataclass(frozen=True)
class EditRevision:                       # input to Repository.commit_edit_revision
    draft: RevisionDraft                  # draft.id pre-allocated (never reallocated here)
    expected_current_revision_id: "RevisionPrecondition"
    expected_version: int                 # jobs.row_version
    prepared_artifacts: tuple[PreparedArtifact, ...] = ()
    select: bool = True                   # False = create history without moving pointers

# --- 3.4b: select an existing revision ------------------------------------
@dataclass(frozen=True)
class SelectRevision:                     # input to Repository.select_revision
    revision_id: str                      # must already exist and belong to this job
    expected_current_revision_id: "RevisionPrecondition"
    expected_version: int
    prepared_artifacts: tuple[PreparedArtifact, ...] = ()   # regenerated exports, if any

# --- 3.4c: attach regenerated artifacts to an existing revision -----------
@dataclass(frozen=True)
class ArtifactAttachment:                 # input to Repository.attach_artifacts
    revision_id: str                      # existing target; no revision is created
    role: AttachmentRole                  # authority that must already name the target
    expected_revision_id: str             # value that pointer must still hold
    expected_version: int
    prepared_artifacts: tuple[PreparedArtifact, ...]
    # `role` is AttachmentRole, not ArtifactRole: run audio has no revision
    # pointer, so it has no target this command could validate. Audio repair is
    # explicitly out of scope for task 01 (§3.4c) — do not add an optional
    # revision id here to smuggle it in.

@dataclass(frozen=True)
class Artifact:
    id: str
    job_id: str
    run_id: str
    kind: ArtifactKind
    root_id: str
    relative_path: str
    generation: int                       # >= 1, monotonic per (job,kind)
    state: ArtifactState
    created_at_us: int
    revision_id: str | None = None        # required unless audio_conversion
    media_type: str | None = None
    size_bytes: int | None = None
    sha256: str | None = None
    published_at_us: int | None = None
    deleted_at_us: int | None = None

@dataclass(frozen=True)
class DeletionTicket:                     # returned by delete_job/delete_group/
    entity_kind: Literal["job","recording","group"]   # delete_recording
    entity_id: str
    deletion_id: int                      # deletion_log.id
    state: Literal["cleanup_pending","pending","complete"]
    pending_counts: dict[str, int] = field(default_factory=dict)
    # {"artifacts": N} / {"jobs": N} / {"media_files": N}

@dataclass(frozen=True)
class CleanupReport:                      # report-first (§4.6)
    scanned: int
    completed: int                        # rows flipped to deleted + unlinked
    already_missing: int
    failed: tuple["CleanupFailure", ...] = ()
    orphans_reported: tuple[str, ...] = ()   # reported, NEVER auto-deleted

@dataclass(frozen=True)
class CleanupFailure:
    entity_kind: Literal["job","recording"]
    entity_id: str
    root_id: str
    relative_path: str
    code: str                             # "permission","io","path_escape","busy"
    message: str
```

## 4. Dictionary scope and entries

```python
@dataclass(frozen=True)
class DictionaryScope:
    kind: Literal["global","group"]
    group_id: str | None = None           # None iff kind == "global"
    # validation: (kind == "global") == (group_id is None)

@dataclass(frozen=True)
class DictionaryEntryDraft:
    source_key: str
    replacement: str
    ordinal: int = 0

@dataclass(frozen=True)
class DictionaryEntry:
    id: str
    scope_kind: Literal["global","group"]
    source_key: str
    replacement: str
    ordinal: int
    group_id: str | None = None
    created_at_us: int | None = None
    updated_at_us: int | None = None
```

Precedence (group over global) is applied by `CatalogService.resolve_dictionary`,
not by a record field; uniqueness is enforced by the two partial indexes in
`contracts.md` §11.

## 5. Legacy import records

```python
@dataclass(frozen=True)
class LegacySource:
    root_id: str                          # storage_roots row of kind 'legacy'
    path: str                             # absolute, operator-supplied
    kind: Literal["jobs_index","job_json","words_json","txt","srt","directory"]

@dataclass(frozen=True)
class RootMappings:
    media: str | None = None
    artifact: str | None = None
    work: str | None = None
    legacy: str | None = None
    extra: Mapping[str, str] = field(default_factory=dict)   # root_id -> path

# Normalized records: the importer's output, independent of public API shapes.
@dataclass(frozen=True)
class LegacyJobRecord:
    public_id: str
    filename: str
    status: str                           # raw legacy status, unmapped
    created_at_raw: str | None = None     # exact source string, unrounded
    group_name: str | None = None
    settings_json_raw: str | None = None
    unknown_fields_json: str | None = None
    source_ref: str | None = None

@dataclass(frozen=True)
class LegacyRunRecord:
    job_public_id: str
    attempt: int
    status: str
    started_at_raw: str | None = None
    ended_at_raw: str | None = None
    model_source: str | None = None
    error_summary: str | None = None

@dataclass(frozen=True)
class LegacyTranscriptCandidate:
    job_public_id: str
    origin: RevisionOrigin
    has_timing: bool
    text_body: str | None = None
    segments: tuple[SegmentDraft, ...] = ()
    language_code: str | None = None
    duration_s: float | None = None
    unknown_fields_json: str | None = None
    source_ref: str | None = None         # which file this came from

@dataclass(frozen=True)
class LegacyDictionaryRecord:
    scope_kind: Literal["global","group"]
    group_name: str | None = None
    entries: tuple[DictionaryEntryDraft, ...] = ()

@dataclass(frozen=True)
class LegacyArtifactRecord:
    job_public_id: str
    kind: ArtifactKind
    root_id: str
    relative_path: str                    # legacy path, kept immutable
    media_type: str | None = None
    size_bytes: int | None = None
    sha256: str | None = None

@dataclass(frozen=True)
class LegacyIssue:
    code: str                             # "duplicate_public_id","source_changed",
                                          # "malformed_json","unmappable_path",...
    severity: Literal["info","warning","conflict","error"]
    message: str
    source_ref: str | None = None
    job_public_id: str | None = None
    conflicting_values: dict[str, object] = field(default_factory=dict)
    proposed_action: str | None = None    # always advisory; operator decides
    blocking: bool = False                # blocks cutover (§16)

@dataclass(frozen=True)
class ImportReport:
    schema_version: int                   # REPORT_SCHEMA_VERSION = 1
    dry_run: bool
    started_at_us: int
    finished_at_us: int | None = None
    counts: dict[str, int] = field(default_factory=dict)
    # keys: seen, imported, skipped, conflict, error
    sources: tuple[LegacySource, ...] = ()
    issues: tuple[LegacyIssue, ...] = ()
    records_status: Mapping[str, str] = field(default_factory=dict)   # ref -> status
    unmappable_paths: tuple[str, ...] = ()

@dataclass(frozen=True)
class ImportCheckpoint:
    import_id: str
    cursor: str
    status: Literal["pending","done","failed"]
    updated_at_us: int
    details_json: str | None = None
```

`inspect_legacy` returns an `ImportReport` with `dry_run=True` and performs no
writes. `import_legacy` is idempotent on `(root_id, source_path, source_sha256)`
and checkpoints after each record.

## 6. Paging, errors, preconditions, and worker-safety records

```python
T = TypeVar("T")

@dataclass(frozen=True)
class Page(Generic[T]):
    items: tuple[T, ...]
    next_cursor: str | None = None        # opaque, bound to the filter set
    has_more: bool = False
    total: int | None = None              # optional count; None when not computed

@dataclass(frozen=True)
class Cursor:
    order: Literal["created_desc","created_asc","ordinal_asc"]
    created_at_us: int | None = None
    public_id: str | None = None
    ordinal: int | None = None
    filter_hash: str | None = None        # rejects a cursor reused on new filters

# Typed domain errors. One construction scheme for all six: `code` and `message`
# are the two required inputs (positional or keyword); every subtype detail is
# keyword-only with the default shown, so an instance built through this
# interface always exposes the attributes it declares. These are plain
# `Exception` subclasses, not dataclasses, so the required-before-default rule
# does not apply to them -- but they are materialized by the declaration test
# too, which constructs each one and asserts code/message/detail/str().
class DomainError(Exception):
    code: str                             # stable machine-readable code (§6.2)
    message: str                          # human text; also Exception.args[0]
    def __init__(self, code: str, message: str) -> None:
        super().__init__(message)
        self.code = code
        self.message = message
    def __str__(self) -> str:             # "<code>: <message>"
        return f"{self.code}: {self.message}"

class ValidationError(DomainError):       # -> 400
    field: str | None                     # offending caller-supplied field, if one
    def __init__(self, code: str, message: str, *,
                 field: str | None = None) -> None:
        super().__init__(code, message)
        self.field = field

class NotFound(DomainError):              # -> 404
    entity_kind: str | None               # "job", "revision", "artifact", ...
    entity_id: str | None                 # the id that was searched for
    def __init__(self, code: str, message: str, *,
                 entity_kind: str | None = None,
                 entity_id: str | None = None) -> None:
        super().__init__(code, message)
        self.entity_kind = entity_kind
        self.entity_id = entity_id

class Conflict(DomainError):              # -> 409
    current: str | int | None             # observed conflicting value: a revision
                                          # id on staleness, jobs.row_version on
                                          # stale_job, None when there is none
    detail: tuple[str, ...]               # offending ids, e.g. the unresolved runs
                                          # named by worker_unconfirmed (§3.7)
    def __init__(self, code: str, message: str, *,
                 current: str | int | None = None,
                 detail: tuple[str, ...] = ()) -> None:
        super().__init__(code, message)
        self.current = current
        self.detail = detail

class StorageError(DomainError):          # -> 500, path/publication problems
    root_id: str | None                   # configured root, if the path has one
    relative_path: str | None             # path inside that root, POSIX form
    def __init__(self, code: str, message: str, *,
                 root_id: str | None = None,
                 relative_path: str | None = None) -> None:
        super().__init__(code, message)
        self.root_id = root_id
        self.relative_path = relative_path

class StorageUnavailable(DomainError):    # -> 503, retryable or operator action
    retryable: bool                       # busy/locked True; full/readonly/corrupt False
    def __init__(self, code: str, message: str, *,
                 retryable: bool = False) -> None:
        super().__init__(code, message)
        self.retryable = retryable

# Precondition sentinel (§3.4): "omitted" must differ from "explicit None".
class UnsetType:
    """Exactly one instance, UNSET. It is not a value; a type checker can
    exclude it from anything that accepts real revision ids."""
    __slots__ = ()
    _instance: ClassVar["UnsetType | None"] = None
    def __new__(cls) -> "UnsetType":
        if cls._instance is None:
            cls._instance = super().__new__(cls)
        return cls._instance
    def __repr__(self) -> str:
        return "UNSET"

UNSET: Final[UnsetType] = UnsetType()

# str   -> the pointer must still equal exactly this revision id
# None  -> the pointer must be unset (no revision selected)
# UNSET -> this pointer is not part of the precondition
RevisionPrecondition = Union[str, None, UnsetType]
CurrentRevisionPrecondition = RevisionPrecondition   # alias used in §3.4 prose
TimedRevisionPrecondition = RevisionPrecondition

def check_precondition(actual: str | None, expected: RevisionPrecondition) -> bool:
    if isinstance(expected, UnsetType):
        return True
    return actual == expected

# Row-version precondition (§3.4): always explicit, never defaulted.
@dataclass(frozen=True)
class VersionPrecondition:
    expected: int                        # must equal jobs.row_version, else Conflict
```

### 6.1 Worker-safety records (§3.7, §9.3–9.5)

These four cross the task 02 / task 05 boundary — `Repository.claim_worker`,
`Repository.mark_worker_stopped` and `JobService.recover_startup` are declared in
`contracts.md` §6 and name them in their signatures, so task 01 owes their shared
shape rather than leaving an "exact" signature over undefined types. Task 05 owns
the behaviour that produces them; task 02 stores and returns them.

```python
@dataclass(frozen=True)
class WorkerProbe:                       # input to Repository.claim_worker (§9.4)
    claimant_id: str                     # opaque caller id, for diagnostics only
    probe_at_us: int
    live_pids: tuple[int, ...] = ()      # the OS probe positively reports these alive
    unresolved_pids: tuple[int, ...] = ()  # probe could not decide -> fail closed

@dataclass(frozen=True)
class WorkerClaim:                       # the granted single-GPU-worker slot
    run_id: str
    job_id: str
    worker_pid: int                      # recorded on the run row in the same commit
    claimed_at_us: int

@dataclass(frozen=True)
class RecoveryReport:                    # result of JobService.recover_startup (§9.3)
    runs_examined: int
    runs_interrupted: int                # closed; worker_stopped_at_us left NULL
    runs_queued_closed: int              # never launched; closed with proof
    workers_reaped: int
    unresolved_run_ids: tuple[str, ...]  # currently blocking retry and deletion (§3.7)
    errors: tuple[str, ...] = ()

@dataclass(frozen=True)
class OperatorConfirmation:              # audited human assertion (§9.5, Q11)
    run_id: str
    confirmed_by: str                    # eligibility is Q11; the record does not decide it
    confirmed_at_us: int
    reason: str
```

### 6.2 Stable error codes

One code per condition, used identically by the interfaces, the transitions in
`contracts.md` §3/§4/§9, the walkthroughs in §17, and the implementation-stage test
requirements:

| `Conflict.code` | Condition | Raised by |
|---|---|---|
| `worker_still_running` | a PID probe **positively** reports a recorded worker alive | `claim_worker` only (the only path that probes inside a claim) |
| `worker_unconfirmed` | `may_still_write(:job)` holds and liveness is **not proven** — either the probe is inconclusive or the check is database-only | `create_run`, `claim_worker`, `authorize_deletion` |
| `stale_job` | `row_version != expected_version` | every write command |
| `stale_revision` | the role-relevant pointer no longer holds `expected_revision_id` (carries `current`) | `select_revision`, `attach_artifacts` |
| `run_open` | the referenced run is not terminal in the final state | `commit_edit_revision`, `select_revision` |
| `artifact_target_mismatch` | `PreparedArtifact` ownership disagrees with the committed rows | `finalize_success`, all three §3.4 commands |

`worker_still_running` and `worker_unconfirmed` are therefore **not**
interchangeable: only the first asserts that a writer exists. A database-only
predicate can never raise `worker_still_running`, because a terminal row is not
evidence of a live process (§3.7).

**Construction (one scheme, §6).** Every domain error is built as
`Type(code, message, **details)`: `code` and `message` are required and accepted
positionally or by keyword, details are keyword-only with the defaults declared
above, and the constructor sets each attribute so an instance always exposes what
it declares. There is no default `code` — a condition without a code in this table
is an incomplete contract, not a generic error. `str(err)` renders
`"<code>: <message>"`, and `err.message` is the same text that
`Exception.args[0]` carries, so the existing `{"detail": "..."}` bodies can be
produced from the typed error without re-deriving the message. `Conflict.current`
holds the observed conflicting value (a revision id for `stale_revision`, a
`jobs.row_version` integer for `stale_job`); `Conflict.detail` carries the
offending identifiers as a tuple, e.g. `detail=('run1',)` for
`worker_unconfirmed` (§3.7, §17 W8).

Existing HTTP error bodies keep their current shape
(`{"detail": "..."}`); the typed errors above are the internal layer that
produces them, plus `code`/`current` where the API already returns a structured
conflict today (characterized in
`tests/fixtures/sqlite_contracts/api/error-responses.json`).

## 7. What each downstream task may import

> **Historical numbering.** The task numbers in this table are `contracts.md`
> §14's pre-reconciliation numbering, not the current task branches. The
> owner statements below (e.g. "it owns the schema and the `Repository`
> methods") describe that historical decomposition and are preserved for review.
> The canonical mapping of the same import sets to current tasks is given
> immediately after the table; `docs/sqlite/ownership-matrix.md` is the current
> ownership authority. Nothing here changes a record shape or declaration —
> only which current task consumes each declared type.

| Task | Imports from `records.py` |
|---|---|
| 02 | every dataclass in this file: it owns the schema and the `Repository` methods that consume them. Nothing here is "import-only" to 02. |
| 03 | `LegacySource`, `RootMappings`, `LegacyJobRecord`, `LegacyRunRecord`, `LegacyTranscriptCandidate`, `LegacyDictionaryRecord`, `LegacyArtifactRecord`, `LegacyIssue`, `ImportReport`, `ImportCheckpoint`, `PreparedArtifact`. Importer only — it does **not** call `finalize_success` and is **not** the runtime worker adapter (§14 in `contracts.md`). |
| 04 | `PreparedArtifact`, `Artifact`, `ArtifactKind`, `ArtifactRole`, `AttachmentRole`, `PreparedExports`, `allocate_artifact_id`, `CleanupReport`, `CleanupFailure`, `StorageError`. Filesystem preparation only; it never writes a row. |
| 05 | `Job*`, `Run*`, `DeletionTicket`, `JobEventDraft`, `Page`, `Conflict`, `RunResult`, `FinalizeSuccess`, `FinalizeOutcome`, `RevisionOutcome`, `WorkerProbe`, `WorkerClaim`, `RecoveryReport`, `OperatorConfirmation`. Owns the worker adapter and lifecycle, including the behaviour behind the worker-safety records in §6.1. |
| 06 | `RevisionDraft`, `TranscriptRevision`, `Segment*`, `Speaker*`, `RevisionPrecondition`, `UnsetType`, `UNSET`, `EditRevision`, `SelectRevision`, `ArtifactAttachment`, `RevisionOutcome`, `PreparedArtifact`, `PreparedExports`, `allocate_revision_id`. |
| 07 | `Artifact`, `PreparedArtifact`, `PreparedExports`, `ArtifactKind`, `ArtifactRole`, `AttachmentRole`, `ArtifactAttachment`, `RevisionOutcome`. Export render/prepare/repair only — `prepare_exports` writes nothing and `repair_exports` performs exactly one `attach_artifacts` (§5.5). |
| 08 | `Group`, `DictionaryScope`, `DictionaryEntry*` |
| 09 / 10 | only the types crossing the HTTP boundary; MCP maps, never reads the DB |

Canonical mapping of the same import sets to current tasks (derived by remapping
the rows above; no import set is widened, and no declaration changes):

| Current task | Imports from `records.py` (same sets as the historical rows) |
|---|---|
| 02 — db-foundation | Every declaration in this file: it OWNS the schema, the transaction primitive and the `records.py` / `errors.py` declaration module, and the `Repository` methods that consume them belong to 04. Materializing a declaration is not implementing the repository. |
| 03 — artifact-storage | `PreparedArtifact`, `Artifact`, `ArtifactKind`, `ArtifactRole`, `AttachmentRole`, `PreparedExports`, `allocate_artifact_id`, `CleanupReport`, `CleanupFailure`, `StorageError` (historical row 04). Writes bytes and paths; never writes a row. |
| 04 — job-repositories | Every dataclass in this file, imported from 02's `records.py`: it owns the `Repository` methods that consume them, plus the group/event repositories and the dictionary committing path (historical rows 02 repository half and 08). It declares no record and no exception. |
| 05 — transcript-repositories | `RevisionDraft`, `TranscriptRevision`, `Segment*`, `Speaker*`, `RevisionPrecondition`, `UnsetType`, `UNSET`, `EditRevision`, `SelectRevision`, `ArtifactAttachment`, `RevisionOutcome`, `PreparedArtifact`, `PreparedExports`, `allocate_revision_id`, `DictionaryScope`, `DictionaryEntry*` (historical rows 06 and 08-dictionaries). Non-committing only: it resolves dictionary precedence and prepares drafts; 04 persists them. |
| 06 — legacy-scanner | `LegacySource`, `RootMappings`, `LegacyJobRecord`, `LegacyRunRecord`, `LegacyTranscriptCandidate`, `LegacyDictionaryRecord`, `LegacyArtifactRecord`, `LegacyIssue` (declared by 02). Read-only scan and normalization; it declares none of these types, imports them from 02, and additionally depends on 03 for path/root resolution. |
| 07 — importer | `LegacySource`, `RootMappings`, `LegacyJobRecord`, `LegacyRunRecord`, `LegacyTranscriptCandidate`, `LegacyDictionaryRecord`, `LegacyArtifactRecord`, `LegacyIssue`, `ImportReport`, `ImportCheckpoint`, `PreparedArtifact` (historical row 03). Importer only — never `finalize_success`. |
| 08 — app-storage-seam | Boundary read types for the catalog presentation surface only; it reads through the seam and writes no row. |
| 09 — job-integration | `WorkerProbe`, `WorkerClaim`, `RecoveryReport`, `OperatorConfirmation`, `FinalizeSuccess`, `FinalizeOutcome`, `Run*` (historical row 05, worker-adapter half). Calls `finalize_success`; never reimplements it. |
| 10 — transcript-integration | Revision/export boundary types for `render`, `prepare_exports` and `repair_exports` (historical row 07). One `attach_artifacts` call, owned by 04. |
| 11 — queue-recovery | `WorkerProbe`, `WorkerClaim`, `RecoveryReport`, `OperatorConfirmation`, `JobEventDraft` (historical row 05, policy half). Decides timing; commits nothing itself. |
| 12 — cutover-operations | `ImportReport`, `ImportCheckpoint`, `CleanupReport`, `CleanupFailure`; drives task 07, reimplements nothing. |

Adding a field is a compatible change only if it is optional with a default; any
required-field addition or type change bumps `SCHEMA_VERSION` and must update
this file in the same commit.
