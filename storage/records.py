"""Shared, dependency-free records and interface types.

Shapes are declared by docs/sqlite/records.md. This module performs no database,
filesystem, or other I/O.
"""

from __future__ import annotations

from collections.abc import Mapping
from dataclasses import dataclass, field
from typing import (
    Any,
    ClassVar,
    Final,
    Generic,
    Literal,
    TypeVar,
    Union,
)
from uuid import uuid4

from .errors import (
    Conflict,
    DomainError,
    NotFound,
    StorageError,
    StorageUnavailable,
    ValidationError,
)

JobStatus = Literal[
    "queued", "transcribing", "diarizing", "merging", "building_outputs",
    "complete", "failed", "interrupted", "canceled", "cancel_requested",
]


@dataclass(frozen=True)
class JobDraft:
    filename: str
    settings_json: str
    settings_schema_version: int
    public_id: str | None = None
    recording_id: str | None = None
    group_id: str | None = None
    language_code: str | None = None
    num_speakers: int | None = None
    created_at_us: int | None = None


@dataclass(frozen=True)
class Job:
    public_id: str
    status: JobStatus
    filename: str
    settings_json: str
    settings_schema_version: int
    row_version: int
    created_at_us: int
    recording_id: str | None = None
    group_id: str | None = None
    language_code: str | None = None
    language_probability: float | None = None
    num_speakers: int | None = None
    completed_at_us: int | None = None
    error_code: str | None = None
    error_summary: str | None = None
    current_run_id: str | None = None
    current_revision_id: str | None = None
    timed_revision_id: str | None = None
    deletion_state: Literal["cleanup_pending"] | None = None


@dataclass(frozen=True)
class JobSummary:
    public_id: str
    status: JobStatus
    filename: str
    created_at_us: int
    group_id: str | None = None
    language_code: str | None = None
    num_speakers: int | None = None
    duration_s: float | None = None
    current_revision_id: str | None = None
    timed_revision_id: str | None = None
    deletion_state: Literal["cleanup_pending"] | None = None


@dataclass(frozen=True)
class JobQuery:
    group_id: str | None = None
    status: tuple[JobStatus, ...] = ()
    text: str | None = None
    created_from_us: int | None = None
    created_to_us: int | None = None
    include_deleted: bool = False
    limit: int = 50
    cursor: str | None = None
    order: Literal["created_desc", "created_asc"] = "created_desc"


@dataclass(frozen=True)
class RunDraft:
    requested_settings_json: str
    settings_schema_version: int
    provenance: Literal["runtime", "legacy_import"]
    model_source: str | None = None
    model_revision: str | None = None
    model_snapshot_json: str | None = None
    requested_compute_json: str | None = None


@dataclass(frozen=True)
class RunResult:
    status: Literal["failed", "interrupted", "canceled"]
    ended_at_us: int
    observed_compute_json: str | None = None
    error_code: str | None = None
    error_summary: str | None = None


@dataclass(frozen=True)
class Run:
    id: str
    job_id: str
    attempt: int
    status: JobStatus
    provenance: Literal["runtime", "legacy_import"]
    started_at_us: int | None = None
    ended_at_us: int | None = None
    stage: str | None = None
    worker_pid: int | None = None
    worker_stopped_at_us: int | None = None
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
class JobEventDraft:
    kind: str
    at_us: int
    run_id: str | None = None
    stage: str | None = None
    message: str | None = None
    details_json: str | None = None


RevisionOrigin = Literal[
    "machine", "structured_edit", "text_only_manual", "text_only_import",
    "legacy_unknown",
]


def allocate_revision_id() -> str:
    return uuid4().hex


def allocate_artifact_id() -> str:
    return uuid4().hex


def allocate_run_id() -> str:
    return uuid4().hex


@dataclass(frozen=True)
class RevisionDraft:
    id: str
    origin: RevisionOrigin
    run_id: str
    has_timing: bool
    segments: tuple["SegmentDraft", ...] = ()
    speakers: tuple["SpeakerDraft", ...] = ()
    text_body: str | None = None
    parent_revision_id: str | None = None
    language_code: str | None = None
    duration_s: float | None = None
    source_provenance_json: str | None = None
    unknown_fields_json: str | None = None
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
    text_body: str | None = None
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
    ordinal: int
    text: str
    start_s: float | None = None
    end_s: float | None = None
    speaker_label: str | None = None
    word_data_json: str | None = None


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
    offset: int = 0


ArtifactKind = Literal[
    "audio_conversion", "transcript_txt", "subtitle_srt", "transcript_json", "other",
]
ArtifactState = Literal["staged", "published", "delete_pending", "deleted", "missing"]
ArtifactRole = Literal["current_text", "timed", "run_audio"]
AttachmentRole = Literal["current_text", "timed"]


@dataclass(frozen=True)
class PreparedArtifact:
    id: str
    kind: ArtifactKind
    job_id: str
    run_id: str
    revision_id: str | None
    root_id: str
    relative_path: str
    size_bytes: int
    sha256: str
    media_type: str | None = None
    staging_path: str | None = None


@dataclass(frozen=True)
class PreparedExports:
    public_id: str
    revision_id: str
    role: AttachmentRole
    prepared: tuple[PreparedArtifact, ...]
    observed_pointer: str | None
    observed_version: int


@dataclass(frozen=True)
class FinalizeSuccess:
    run_id: str
    revision: RevisionDraft
    prepared_artifacts: tuple[PreparedArtifact, ...]
    ended_at_us: int
    expected_version: int
    observed_compute_json: str | None = None


@dataclass(frozen=True)
class FinalizeOutcome:
    job: Job
    run: Run
    revision: TranscriptRevision
    artifacts: tuple[Artifact, ...]


@dataclass(frozen=True)
class RevisionOutcome:
    job: Job
    revision: TranscriptRevision
    artifacts: tuple[Artifact, ...] = ()
    created_revision: bool = False
    pointers_changed: tuple[str, ...] = ()


@dataclass(frozen=True)
class EditRevision:
    draft: RevisionDraft
    expected_current_revision_id: "RevisionPrecondition"
    expected_version: int
    prepared_artifacts: tuple[PreparedArtifact, ...] = ()
    select: bool = True


@dataclass(frozen=True)
class SelectRevision:
    revision_id: str
    expected_current_revision_id: "RevisionPrecondition"
    expected_version: int
    prepared_artifacts: tuple[PreparedArtifact, ...] = ()


@dataclass(frozen=True)
class ArtifactAttachment:
    revision_id: str
    role: AttachmentRole
    expected_revision_id: str
    expected_version: int
    prepared_artifacts: tuple[PreparedArtifact, ...]


@dataclass(frozen=True)
class Artifact:
    id: str
    job_id: str
    run_id: str
    kind: ArtifactKind
    root_id: str
    relative_path: str
    generation: int
    state: ArtifactState
    created_at_us: int
    revision_id: str | None = None
    media_type: str | None = None
    size_bytes: int | None = None
    sha256: str | None = None
    published_at_us: int | None = None
    deleted_at_us: int | None = None


@dataclass(frozen=True)
class DeletionTicket:
    entity_kind: Literal["job", "recording", "group"]
    entity_id: str
    deletion_id: int
    state: Literal["cleanup_pending", "pending", "complete"]
    pending_counts: dict[str, int] = field(default_factory=dict)


@dataclass(frozen=True)
class CleanupReport:
    scanned: int
    completed: int
    already_missing: int
    failed: tuple["CleanupFailure", ...] = ()
    orphans_reported: tuple[str, ...] = ()


@dataclass(frozen=True)
class CleanupFailure:
    entity_kind: Literal["job", "recording"]
    entity_id: str
    root_id: str
    relative_path: str
    code: str
    message: str


@dataclass(frozen=True)
class DictionaryScope:
    kind: Literal["global", "group"]
    group_id: str | None = None


@dataclass(frozen=True)
class DictionaryEntryDraft:
    source_key: str
    replacement: str
    ordinal: int = 0


@dataclass(frozen=True)
class DictionaryEntry:
    id: str
    scope_kind: Literal["global", "group"]
    source_key: str
    replacement: str
    ordinal: int
    group_id: str | None = None
    created_at_us: int | None = None
    updated_at_us: int | None = None


@dataclass(frozen=True)
class LegacySource:
    root_id: str
    path: str
    kind: Literal["jobs_index", "job_json", "words_json", "txt", "srt", "directory"]


@dataclass(frozen=True)
class RootMappings:
    media: str | None = None
    artifact: str | None = None
    work: str | None = None
    legacy: str | None = None
    extra: Mapping[str, str] = field(default_factory=dict)


@dataclass(frozen=True)
class LegacyJobRecord:
    public_id: str
    filename: str
    status: str
    created_at_raw: str | None = None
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
    source_ref: str | None = None


@dataclass(frozen=True)
class LegacyDictionaryRecord:
    scope_kind: Literal["global", "group"]
    group_name: str | None = None
    entries: tuple[DictionaryEntryDraft, ...] = ()


@dataclass(frozen=True)
class LegacyArtifactRecord:
    job_public_id: str
    kind: ArtifactKind
    root_id: str
    relative_path: str
    media_type: str | None = None
    size_bytes: int | None = None
    sha256: str | None = None


@dataclass(frozen=True)
class LegacyIssue:
    code: str
    severity: Literal["info", "warning", "conflict", "error"]
    message: str
    source_ref: str | None = None
    job_public_id: str | None = None
    conflicting_values: dict[str, object] = field(default_factory=dict)
    proposed_action: str | None = None
    blocking: bool = False


@dataclass(frozen=True)
class ImportReport:
    schema_version: int
    dry_run: bool
    started_at_us: int
    finished_at_us: int | None = None
    counts: dict[str, int] = field(default_factory=dict)
    sources: tuple[LegacySource, ...] = ()
    issues: tuple[LegacyIssue, ...] = ()
    records_status: Mapping[str, str] = field(default_factory=dict)
    unmappable_paths: tuple[str, ...] = ()


@dataclass(frozen=True)
class ImportCheckpoint:
    import_id: str
    cursor: str
    status: Literal["pending", "done", "failed"]
    updated_at_us: int
    details_json: str | None = None


T = TypeVar("T")


@dataclass(frozen=True)
class Page(Generic[T]):
    items: tuple[T, ...]
    next_cursor: str | None = None
    has_more: bool = False
    total: int | None = None


@dataclass(frozen=True)
class Cursor:
    order: Literal["created_desc", "created_asc", "ordinal_asc"]
    created_at_us: int | None = None
    public_id: str | None = None
    ordinal: int | None = None
    filter_hash: str | None = None


class UnsetType:
    __slots__ = ()
    _instance: ClassVar["UnsetType | None"] = None

    def __new__(cls) -> "UnsetType":
        if cls._instance is None:
            cls._instance = super().__new__(cls)
        return cls._instance

    def __repr__(self) -> str:
        return "UNSET"


UNSET: Final[UnsetType] = UnsetType()
RevisionPrecondition = Union[str, None, UnsetType]
CurrentRevisionPrecondition = RevisionPrecondition
TimedRevisionPrecondition = RevisionPrecondition


def check_precondition(actual: str | None, expected: RevisionPrecondition) -> bool:
    if isinstance(expected, UnsetType):
        return True
    return actual == expected


@dataclass(frozen=True)
class VersionPrecondition:
    expected: int


@dataclass(frozen=True)
class WorkerProbe:
    claimant_id: str
    probe_at_us: int
    live_pids: tuple[int, ...] = ()
    unresolved_pids: tuple[int, ...] = ()


@dataclass(frozen=True)
class WorkerClaim:
    run_id: str
    job_id: str
    worker_pid: int
    claimed_at_us: int


@dataclass(frozen=True)
class RecoveryReport:
    runs_examined: int
    runs_interrupted: int
    runs_queued_closed: int
    workers_reaped: int
    unresolved_run_ids: tuple[str, ...]
    errors: tuple[str, ...] = ()


@dataclass(frozen=True)
class OperatorConfirmation:
    run_id: str
    confirmed_by: str
    confirmed_at_us: int
    reason: str


__all__ = [
    "Any", "Artifact", "ArtifactAttachment", "ArtifactKind", "ArtifactRole",
    "ArtifactState", "AttachmentRole", "CleanupFailure", "CleanupReport",
    "Conflict", "CurrentRevisionPrecondition", "Cursor", "DeletionTicket",
    "DictionaryEntry", "DictionaryEntryDraft", "DictionaryScope", "DomainError",
    "EditRevision", "FinalizeOutcome", "FinalizeSuccess", "Group", "ImportCheckpoint",
    "ImportReport", "Job", "JobDraft", "JobEventDraft", "JobQuery", "JobStatus",
    "JobSummary", "LegacyArtifactRecord", "LegacyDictionaryRecord", "LegacyIssue",
    "LegacyJobRecord", "LegacyRunRecord", "LegacySource", "LegacyTranscriptCandidate",
    "NotFound", "OperatorConfirmation", "Page", "PreparedArtifact", "PreparedExports",
    "RecoveryReport", "RevisionDraft", "RevisionOrigin", "RevisionOutcome",
    "RevisionPrecondition", "RootMappings", "Run", "RunDraft", "RunResult",
    "Segment", "SegmentDraft", "SegmentQuery", "SelectRevision", "Speaker",
    "SpeakerDraft", "StorageError", "StorageUnavailable", "TimedRevisionPrecondition",
    "TranscriptRevision", "UNSET", "UnsetType", "ValidationError", "VersionPrecondition",
    "WorkerClaim", "WorkerProbe", "allocate_artifact_id", "allocate_revision_id",
    "allocate_run_id",
    "check_precondition",
]
