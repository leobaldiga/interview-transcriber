"""Transactional job, run, revision, artifact and catalog repositories.

Every committing command opens exactly one ``BEGIN IMMEDIATE`` through
:meth:`storage.database.Database.transaction` and owns its complete
transactional validation (contracts.md §3, §4, §9). The private insertion
helpers execute inside a caller's transaction and never open or commit one
of their own. Read queries commit nothing.

Composition decisions A, B and C (ownership-matrix.md §6.6, §8) are approved
as of 2026-12-22 and materialized here as three additional committing
commands: :meth:`Repository.accept_job` (A), :meth:`Repository.import_legacy_record`
(B) and :meth:`Repository.close_interrupted_run` (C).
"""

from __future__ import annotations

import base64
import hashlib
import json
import os
import sqlite3
import time
import uuid
from dataclasses import asdict
from datetime import datetime, timezone
from typing import Any, Mapping, Sequence

from .database import Database
from .errors import (
    ERROR_CODE_ARTIFACT_TARGET_MISMATCH,
    ERROR_CODE_RUN_OPEN,
    ERROR_CODE_STALE_JOB,
    ERROR_CODE_STALE_REVISION,
    ERROR_CODE_WORKER_STILL_RUNNING,
    ERROR_CODE_WORKER_UNCONFIRMED,
    Conflict,
    NotFound,
    ValidationError,
)
from .records import (
    Artifact,
    ArtifactAttachment,
    ArtifactKind,
    ArtifactRole,
    DictionaryEntry,
    DictionaryEntryDraft,
    DictionaryScope,
    DeletionTicket,
    EditRevision,
    FinalizeOutcome,
    FinalizeSuccess,
    Group,
    ImportCheckpoint,
    Job,
    JobDraft,
    JobEventDraft,
    JobQuery,
    JobStatus,
    JobSummary,
    LegacyArtifactRecord,
    LegacyJobRecord,
    LegacyRunRecord,
    LegacySource,
    LegacyTranscriptCandidate,
    Page,
    PreparedArtifact,
    RevisionDraft,
    RevisionOutcome,
    RevisionOrigin,
    Run,
    RunDraft,
    RunResult,
    Segment,
    SegmentDraft,
    SegmentQuery,
    SelectRevision,
    SpeakerDraft,
    TranscriptRevision,
    UNSET,
    WorkerClaim,
    WorkerProbe,
    allocate_revision_id,
    allocate_run_id,
)

__all__ = ["Repository"]

_OPEN_RUN_STATUSES: tuple[str, ...] = (
    "queued", "transcribing", "diarizing", "merging", "building_outputs",
)
_TERMINMINAL_RUN_STATUSES: tuple[str, ...] = (
    "complete", "failed", "interrupted", "canceled",
)
_FINALIZE_JOB_STATUSES: tuple[str, ...] = (
    "building_outputs", "transcribing", "diarizing", "merging",
)
_RETRYABLE_JOB_STATUSES: tuple[str, ...] = (
    "failed", "interrupted", "canceled",
)
_TIMED_KINDS: tuple[str, ...] = ("transcript_json", "subtitle_srt")
_LEGACY_SETTINGS_SCHEMA_VERSION = 0


def _now_us() -> int:
    return time.time_ns() // 1_000


def _allocate_public_id() -> str:
    # Legacy-compatible shape: the JSON application used the first eight
    # characters of a uuid4 string as the user-visible job id.
    return str(uuid.uuid4())[:8]


def _allocate_run_id() -> str:
    return allocate_run_id()


def _allocate_group_id() -> str:
    return uuid.uuid4().hex


def _parse_iso_us(raw: str, *, field: str) -> int:
    text = raw.strip()
    if text.endswith("Z"):
        text = text[:-1] + "+00:00"
    try:
        parsed = datetime.fromisoformat(text)
    except ValueError as exc:
        raise ValidationError(
            "unparseable_timestamp",
            f"Legacy {field} is not an ISO-8601 timestamp: {raw!r}",
            field=field,
        ) from exc
    if parsed.tzinfo is None:
        parsed = parsed.replace(tzinfo=timezone.utc)
    return int(parsed.timestamp() * 1_000_000)


def _row_value(row: sqlite3.Row, key: str) -> Any:
    return row[key]


def _job_from_row(row: sqlite3.Row) -> Job:
    return Job(
        public_id=row["public_id"],
        status=row["status"],
        filename=row["filename"],
        settings_json=row["settings_json"],
        settings_schema_version=row["settings_schema_version"],
        row_version=row["row_version"],
        created_at_us=row["created_at_us"],
        recording_id=row["recording_id"],
        group_id=row["group_id"],
        language_code=row["language_code"],
        language_probability=row["language_probability"],
        num_speakers=row["num_speakers"],
        completed_at_us=row["completed_at_us"],
        error_code=row["error_code"],
        error_summary=row["error_summary"],
        current_run_id=row["current_run_id"],
        current_revision_id=row["current_revision_id"],
        timed_revision_id=row["timed_revision_id"],
        deletion_state=row["deletion_state"],
    )


def _run_from_row(row: sqlite3.Row) -> Run:
    return Run(
        id=row["id"],
        job_id=row["job_id"],
        attempt=row["attempt"],
        status=row["status"],
        provenance=row["provenance"],
        started_at_us=row["started_at_us"],
        ended_at_us=row["ended_at_us"],
        stage=row["stage"],
        worker_pid=row["worker_pid"],
        worker_stopped_at_us=row["worker_stopped_at_us"],
        cancel_requested_at_us=row["cancel_requested_at_us"],
        requested_settings_json=row["requested_settings_json"],
        settings_schema_version=row["settings_schema_version"],
        model_source=row["model_source"],
        model_revision=row["model_revision"],
        model_snapshot_json=row["model_snapshot_json"],
        requested_compute_json=row["requested_compute_json"],
        observed_compute_json=row["observed_compute_json"],
        error_code=row["error_code"],
        error_summary=row["error_summary"],
    )


def _revision_from_row(row: sqlite3.Row) -> TranscriptRevision:
    return TranscriptRevision(
        id=row["id"],
        job_id=row["job_id"],
        run_id=row["run_id"],
        origin=row["origin"],
        created_at_us=row["created_at_us"],
        has_timing=bool(row["has_timing"]),
        parent_revision_id=row["parent_revision_id"],
        language_code=row["language_code"],
        duration_s=row["duration_s"],
        num_speakers=row["num_speakers"],
        text_body=row["text_body"],
        source_provenance_json=row["source_provenance_json"],
        unknown_fields_json=row["unknown_fields_json"],
    )


def _segment_from_row(row: sqlite3.Row) -> Segment:
    return Segment(
        revision_id=row["revision_id"],
        ordinal=row["ordinal"],
        text=row["text"],
        start_s=row["start_s"],
        end_s=row["end_s"],
        speaker_id=row["speaker_id"],
        word_data_json=row["word_data_json"],
    )


def _artifact_from_row(row: sqlite3.Row) -> Artifact:
    return Artifact(
        id=row["id"],
        job_id=row["job_id"],
        run_id=row["run_id"],
        kind=row["kind"],
        root_id=row["root_id"],
        relative_path=row["relative_path"],
        generation=row["generation"],
        state=row["state"],
        created_at_us=row["created_at_us"],
        revision_id=row["revision_id"],
        media_type=row["media_type"],
        size_bytes=row["size_bytes"],
        sha256=row["sha256"],
        published_at_us=row["published_at_us"],
        deleted_at_us=row["deleted_at_us"],
    )


def _group_from_row(row: sqlite3.Row) -> Group:
    return Group(
        id=row["id"],
        name=row["name"],
        created_at_us=row["created_at_us"],
        updated_at_us=row["updated_at_us"],
    )


def _dictionary_from_row(row: sqlite3.Row) -> DictionaryEntry:
    return DictionaryEntry(
        id=row["id"],
        scope_kind=row["scope_kind"],
        source_key=row["source_key"],
        replacement=row["replacement"],
        ordinal=row["ordinal"],
        group_id=row["group_id"],
        created_at_us=row["created_at_us"],
        updated_at_us=row["updated_at_us"],
    )


def _filter_hash(query: JobQuery) -> str:
    payload = {
        "group_id": query.group_id,
        "status": list(query.status),
        "text": query.text,
        "created_from_us": query.created_from_us,
        "created_to_us": query.created_to_us,
        "include_deleted": query.include_deleted,
        "order": query.order,
    }
    return hashlib.sha256(
        json.dumps(payload, sort_keys=True).encode("utf-8")
    ).hexdigest()


class Repository:
    """The only transaction owner for business data (contracts.md §5.2)."""

    def __init__(self, database: Database) -> None:
        self._db = database

    # ------------------------------------------------------------------
    # Read queries (never transaction entry points)
    # ------------------------------------------------------------------

    def get_job(self, public_id: str) -> Job | None:
        with self._db.connection() as conn:
            row = conn.execute(
                "SELECT * FROM jobs WHERE public_id = ?", (public_id,)
            ).fetchone()
        return _job_from_row(row) if row is not None else None

    def list_jobs(self, query: JobQuery) -> Page[JobSummary]:
        if not 1 <= query.limit <= 200:
            raise ValidationError(
                "invalid_limit", "limit must be between 1 and 200", field="limit"
            )
        clauses: list[str] = []
        params: list[Any] = []
        if not query.include_deleted:
            clauses.append("j.deletion_state IS NULL")
        if query.group_id is not None:
            clauses.append("j.group_id = ?")
            params.append(query.group_id)
        if query.status:
            placeholders = ", ".join("?" for _ in query.status)
            clauses.append(f"j.status IN ({placeholders})")
            params.extend(query.status)
        if query.text is not None:
            clauses.append("j.filename LIKE ? COLLATE NOCASE")
            params.append(f"%{query.text}%")
        if query.created_from_us is not None:
            clauses.append("j.created_at_us >= ?")
            params.append(query.created_from_us)
        if query.created_to_us is not None:
            clauses.append("j.created_at_us <= ?")
            params.append(query.created_to_us)

        cursor_clause = ""
        if query.cursor is not None:
            cursor = self._decode_cursor(query.cursor)
            expected_hash = _filter_hash(query)
            if cursor.get("f") != expected_hash:
                raise ValidationError(
                    "cursor_filter_mismatch",
                    "Cursor was created for a different filter set",
                    field="cursor",
                )
            if query.order == "created_desc":
                cursor_clause = (
                    " AND (j.created_at_us, j.public_id) < (?, ?)"
                )
            else:
                cursor_clause = (
                    " AND (j.created_at_us, j.public_id) > (?, ?)"
                )
            params.extend((cursor["c"], cursor["p"]))

        where = (" WHERE " + " AND ".join(clauses)) if clauses else ""
        direction = "DESC" if query.order == "created_desc" else "ASC"
        final_sql = (
            "SELECT j.*, (SELECT r.duration_s FROM transcript_revisions r"
            "   WHERE r.id = j.current_revision_id) AS duration_s"
            f" FROM jobs j{where}{cursor_clause}"
            f" ORDER BY j.created_at_us {direction}, j.public_id {direction}"
            f" LIMIT ?"
        )
        bind = list(params)
        bind.append(query.limit + 1)
        with self._db.connection() as conn:
            rows = conn.execute(final_sql, bind).fetchall()
        has_more = len(rows) > query.limit
        rows = rows[: query.limit]
        items = tuple(
            JobSummary(
                public_id=row["public_id"],
                status=row["status"],
                filename=row["filename"],
                created_at_us=row["created_at_us"],
                group_id=row["group_id"],
                language_code=row["language_code"],
                num_speakers=row["num_speakers"],
                duration_s=row["duration_s"],
                current_revision_id=row["current_revision_id"],
                timed_revision_id=row["timed_revision_id"],
                deletion_state=row["deletion_state"],
            )
            for row in rows
        )
        next_cursor = None
        if has_more and rows:
            last = rows[-1]
            next_cursor = self._encode_cursor(
                {
                    "c": last["created_at_us"],
                    "p": last["public_id"],
                    "f": _filter_hash(query),
                }
            )
        return Page(items=items, next_cursor=next_cursor, has_more=has_more)

    @staticmethod
    def _encode_cursor(payload: Mapping[str, Any]) -> str:
        raw = json.dumps(payload, sort_keys=True).encode("utf-8")
        return base64.urlsafe_b64encode(raw).decode("ascii")

    @staticmethod
    def _decode_cursor(cursor: str) -> dict[str, Any]:
        try:
            raw = base64.urlsafe_b64decode(cursor.encode("ascii"))
            payload = json.loads(raw)
        except (ValueError, UnicodeError) as exc:
            raise ValidationError(
                "invalid_cursor", "Cursor is not a valid opaque token",
                field="cursor",
            ) from exc
        if not isinstance(payload, dict) or "c" not in payload or "p" not in payload:
            raise ValidationError(
                "invalid_cursor", "Cursor is not a valid opaque token",
                field="cursor",
            )
        return payload

    def get_transcript(
        self, public_id: str, revision_id: str | None = None
    ) -> TranscriptRevision | None:
        with self._db.connection() as conn:
            job_row = conn.execute(
                "SELECT * FROM jobs WHERE public_id = ?", (public_id,)
            ).fetchone()
            if job_row is None:
                return None
            if revision_id is None:
                revision_id = job_row["current_revision_id"]
                if revision_id is None:
                    revision_id = job_row["timed_revision_id"]
            row = conn.execute(
                "SELECT * FROM transcript_revisions"
                " WHERE id = ? AND job_id = ?",
                (revision_id, public_id),
            ).fetchone()
        return _revision_from_row(row) if row is not None else None

    def list_segments(self, revision_id: str, page: SegmentQuery) -> Page[Segment]:
        if page.limit < 1 or page.offset < 0:
            raise ValidationError(
                "invalid_page", "segment paging bounds are invalid", field="limit"
            )
        clauses = ["revision_id = ?"]
        params: list[Any] = [revision_id]
        if page.start_after_s is not None:
            clauses.append("start_s > ?")
            params.append(page.start_after_s)
        if page.start_before_s is not None:
            clauses.append("start_s < ?")
            params.append(page.start_before_s)
        where = " AND ".join(clauses)
        sql = (
            f"SELECT * FROM segments WHERE {where}"
            f" ORDER BY ordinal LIMIT ? OFFSET ?"
        )
        bind = [*params, page.limit + 1, page.offset]
        with self._db.connection() as conn:
            rows = conn.execute(sql, bind).fetchall()
        has_more = len(rows) > page.limit
        rows = rows[: page.limit]
        return Page(
            items=tuple(_segment_from_row(row) for row in rows),
            has_more=has_more,
        )

    def resolve_artifact(
        self, public_id: str, kind: ArtifactKind, role: ArtifactRole
    ) -> Artifact | None:
        self._validate_role(kind, role)
        with self._db.connection() as conn:
            job_row = conn.execute(
                "SELECT * FROM jobs WHERE public_id = ?", (public_id,)
            ).fetchone()
            if job_row is None:
                raise NotFound(
                    "job_not_found", f"No job {public_id!r}",
                    entity_kind="job", entity_id=public_id,
                )
            if role == "current_text":
                revision_id = job_row["current_revision_id"]
            elif role == "timed":
                revision_id = job_row["timed_revision_id"]
            else:  # run_audio
                revision_id = None
            if role == "run_audio":
                run_row = conn.execute(
                    "SELECT id FROM runs WHERE job_id = ?"
                    " ORDER BY attempt DESC LIMIT 1",
                    (public_id,),
                ).fetchone()
                if run_row is None:
                    return None
                row = conn.execute(
                    "SELECT * FROM artifacts"
                    " WHERE job_id = ? AND kind = 'audio_conversion'"
                    "   AND run_id = ? AND state = 'published'"
                    " ORDER BY generation DESC, created_at_us DESC, id DESC"
                    " LIMIT 1",
                    (public_id, run_row["id"]),
                ).fetchone()
            else:
                if revision_id is None:
                    return None
                row = conn.execute(
                    "SELECT * FROM artifacts"
                    " WHERE job_id = ? AND kind = ? AND revision_id = ?"
                    "   AND state = 'published'"
                    " ORDER BY generation DESC, created_at_us DESC, id DESC"
                    " LIMIT 1",
                    (public_id, kind, revision_id),
                ).fetchone()
        return _artifact_from_row(row) if row is not None else None

    @staticmethod
    def _validate_role(kind: ArtifactKind, role: ArtifactRole) -> None:
        if role == "current_text" and kind != "transcript_txt":
            raise ValidationError(
                "invalid_artifact_role",
                "role 'current_text' resolves transcript_txt only",
                field="kind",
            )
        if role == "timed" and kind not in _TIMED_KINDS:
            raise ValidationError(
                "invalid_artifact_role",
                "role 'timed' resolves transcript_json or subtitle_srt",
                field="kind",
            )
        if role == "run_audio" and kind != "audio_conversion":
            raise ValidationError(
                "invalid_artifact_role",
                "role 'run_audio' resolves audio_conversion only",
                field="kind",
            )

    # ------------------------------------------------------------------
    # Committing commands (each is one BEGIN IMMEDIATE; never nested)
    # ------------------------------------------------------------------

    def register_storage_root(
        self,
        root_id: str,
        kind: str,
        label: str,
        *,
        enabled: bool = True,
    ) -> None:
        """Idempotently register a storage root row (schema §2.1).

        Root paths themselves remain process configuration (task 03's
        ``StoragePaths``); this persists only the root identity so artifact
        and legacy-import foreign keys have a target. Added alongside the
        approved A–C composition decisions because no declared command
        owns these rows; flagged for review on the PR.
        """
        if kind not in ("media", "artifact", "work", "legacy"):
            raise ValidationError(
                "invalid_root_kind", "root kind must be media/artifact/work/legacy",
                field="kind",
            )
        if not isinstance(root_id, str) or not root_id:
            raise ValidationError(
                "invalid_root_id", "root id must be a non-empty string",
                field="root_id",
            )
        with self._db.transaction() as conn:
            conn.execute(
                "INSERT INTO storage_roots (id, kind, label, enabled)"
                " VALUES (?, ?, ?, ?)"
                " ON CONFLICT (id) DO UPDATE SET kind = excluded.kind,"
                " label = excluded.label, enabled = excluded.enabled",
                (root_id, kind, label, 1 if enabled else 0),
            )

    def create_job(self, draft: JobDraft) -> Job:
        now = _now_us()
        with self._db.transaction() as conn:
            job = self._insert_job_row(conn, draft, now)
        return job

    def accept_job(self, draft: JobDraft, run: RunDraft) -> tuple[Job, Run]:
        """Decision A (approved 2026-12-22): §9.2 atomic acceptance.

        Job row, initial run row, the acceptance event and the
        ``current_run_id`` pointer commit together or not at all.
        """
        now = _now_us()
        with self._db.transaction() as conn:
            job_row = self._insert_job_row(conn, draft, now)
            run_row = self._insert_run_row(
                conn, job_row['public_id'], run, attempt=1, status="queued", now=now
            )
            conn.execute(
                "UPDATE jobs SET current_run_id = ? WHERE public_id = ?",
                (run_row["id"], job_row["public_id"]),
            )
            self._append_event(
                conn,
                JobEventDraft(
                    kind="accepted",
                    at_us=now,
                    run_id=run_row["id"],
                    message="job accepted with initial run",
                ),
                job_id=job_row["public_id"],
            )
            final_job = conn.execute(
                "SELECT * FROM jobs WHERE public_id = ?",
                (job_row["public_id"],),
            ).fetchone()
        return _job_from_row(final_job), _run_from_row(run_row)

    def transition_job(
        self,
        public_id: str,
        expected: set[JobStatus],
        target: JobStatus,
        event: JobEventDraft,
        *,
        expected_version: int,
    ) -> Job:
        with self._db.transaction() as conn:
            row = self._load_job(conn, public_id)
            self._require_writable(conn, row, expected_version)
            if row["status"] not in expected:
                raise Conflict(
                    "illegal_transition",
                    f"transition {row['status']!r} -> {target!r} is not allowed",
                    current=row["status"],
                )
            conn.execute(
                "UPDATE jobs SET status = ?, row_version = row_version + 1"
                " WHERE public_id = ?",
                (target, public_id),
            )
            self._append_event(conn, event, job_id=public_id)
            row = conn.execute(
                "SELECT * FROM jobs WHERE public_id = ?", (public_id,)
            ).fetchone()
        return _job_from_row(row)

    def create_run(
        self, public_id: str, draft: RunDraft, *, expected_version: int
    ) -> Run:
        """Retry/new-attempt creation; §3.7 point 1 gate inside the transaction."""
        now = _now_us()
        with self._db.transaction() as conn:
            row = self._load_job(conn, public_id)
            self._require_writable(conn, row, expected_version)
            if row["status"] not in _RETRYABLE_JOB_STATUSES:
                raise Conflict(
                    "illegal_transition",
                    f"job status {row['status']!r} cannot be retried",
                    current=row["status"],
                )
            self._require_no_unconfirmed_writer(conn, public_id)
            attempt_row = conn.execute(
                "SELECT COALESCE(MAX(attempt), 0) + 1 AS next"
                " FROM runs WHERE job_id = ?",
                (public_id,),
            ).fetchone()
            run_row = self._insert_run_row(
                conn,
                public_id,
                draft,
                attempt=attempt_row["next"],
                status="queued",
                now=now,
            )
            conn.execute(
                "UPDATE jobs SET status = 'queued', current_run_id = ?,"
                " row_version = row_version + 1 WHERE public_id = ?",
                (run_row["id"], public_id),
            )
            self._append_event(
                conn,
                JobEventDraft(
                    kind="retry",
                    at_us=now,
                    run_id=run_row["id"],
                    message=f"attempt {attempt_row['next']} queued",
                ),
                job_id=public_id,
            )
        return _run_from_row(run_row)

    def finish_run(
        self, run_id: str, result: RunResult, *, expected_version: int
    ) -> Run:
        if result.status == "complete":
            raise ValidationError(
                "invalid_run_result",
                "complete is reachable only through finalize_success (§3.5)",
                field="status",
            )
        now = _now_us()
        with self._db.transaction() as conn:
            run_row = self._load_run(conn, run_id)
            job_row = self._load_job(conn, run_row["job_id"])
            self._require_writable(conn, job_row, expected_version)
            if run_row["ended_at_us"] is not None:
                raise Conflict(
                    "stale_state",
                    "run is already terminal",
                    current=run_row["status"],
                )
            worker_stopped = None
            if (
                result.status == "canceled"
                and run_row["worker_pid"] is None
                and run_row["status"] == "queued"
            ):
                # Queued cancellation (§4.3): no process was ever handed to a
                # worker, so ended_at_us and worker_stopped_at_us are set in
                # the same transaction.
                worker_stopped = result.ended_at_us
            conn.execute(
                "UPDATE runs SET status = ?, ended_at_us = ?,"
                " observed_compute_json = ?, error_code = ?,"
                " error_summary = ?, worker_stopped_at_us = COALESCE(?,"
                " worker_stopped_at_us)"
                " WHERE id = ?",
                (
                    result.status,
                    result.ended_at_us,
                    result.observed_compute_json,
                    result.error_code,
                    result.error_summary,
                    worker_stopped,
                    run_id,
                ),
            )
            conn.execute(
                "UPDATE jobs SET status = ?, row_version = row_version + 1"
                " WHERE public_id = ?",
                (result.status, job_row["public_id"]),
            )
            self._append_event(
                conn,
                JobEventDraft(
                    kind="run_finished",
                    at_us=now,
                    run_id=run_id,
                    message=f"run closed as {result.status}",
                ),
                job_id=job_row["public_id"],
            )
            run_row = conn.execute(
                "SELECT * FROM runs WHERE id = ?", (run_id,)
            ).fetchone()
        return _run_from_row(run_row)

    def finalize_success(
        self, public_id: str, run_id: str, attempt: FinalizeSuccess
    ) -> FinalizeOutcome:
        """§3.5 atomic success finalization — the one legal first-completion path."""
        now = _now_us()
        revision = attempt.revision
        if revision.origin != "machine":
            raise ValidationError(
                "invalid_revision_origin",
                "finalize_success requires origin='machine'",
                field="origin",
            )
        with self._db.transaction() as conn:
            job_row = self._load_job(conn, public_id)
            if job_row["deletion_state"] is not None:
                raise Conflict(
                    "job_deleted",
                    "job is tombstoned for cleanup",
                    current=job_row["deletion_state"],
                )
            if job_row["row_version"] != attempt.expected_version:
                raise Conflict(
                    "stale_state",
                    "row_version precondition failed",
                    current=job_row["row_version"],
                )
            if job_row["status"] not in _FINALIZE_JOB_STATUSES:
                raise Conflict(
                    "stale_state",
                    f"job status {job_row['status']!r} cannot finalize",
                    current=job_row["status"],
                )
            run_row = conn.execute(
                "SELECT * FROM runs WHERE id = ? AND job_id = ?",
                (run_id, public_id),
            ).fetchone()
            if run_row is None:
                raise NotFound(
                    "run_not_found", f"No run {run_id!r} for job {public_id!r}",
                    entity_kind="run", entity_id=run_id,
                )
            if (
                run_row["ended_at_us"] is not None
                or run_row["status"] not in _OPEN_RUN_STATUSES
            ):
                if run_row["status"] == "cancel_requested":
                    raise Conflict(
                        "run_canceled",
                        "cancellation was requested before finalization",
                        current=run_row["status"],
                    )
                raise Conflict(
                    "stale_state", "run is already terminal",
                    current=run_row["status"],
                )
            self._validate_prepared_artifacts(
                conn, attempt.prepared_artifacts,
                job_id=public_id, run_id=run_id, revision_id=revision.id,
            )
            self._insert_revision_row(conn, revision, job_id=public_id)
            inserted_artifacts = self._insert_published_artifacts(
                conn,
                attempt.prepared_artifacts,
                job_id=public_id,
                run_id=run_id,
                revision_id=revision.id,
                now=now,
            )
            conn.execute(
                "UPDATE runs SET status = 'complete', stage = NULL,"
                " ended_at_us = ?, observed_compute_json = ?"
                " WHERE id = ?",
                (attempt.ended_at_us, attempt.observed_compute_json, run_id),
            )
            timed_pointer = (
                revision.id if revision.has_timing
                else job_row["timed_revision_id"]
            )
            conn.execute(
                "UPDATE jobs SET current_run_id = ?, current_revision_id = ?,"
                " timed_revision_id = ?, status = 'complete',"
                " completed_at_us = ?, error_code = NULL, error_summary = NULL,"
                " num_speakers = ?, row_version = row_version + 1"
                " WHERE public_id = ?",
                (
                    run_id, revision.id, timed_pointer, attempt.ended_at_us,
                    len(self._speaker_labels(revision)) or None, public_id,
                ),
            )
            self._append_event(
                conn,
                JobEventDraft(
                    kind="run_completed",
                    at_us=now,
                    run_id=run_id,
                    message="run completed and revision selected",
                ),
                job_id=public_id,
            )
            job_row = conn.execute(
                "SELECT * FROM jobs WHERE public_id = ?", (public_id,)
            ).fetchone()
            run_row = conn.execute(
                "SELECT * FROM runs WHERE id = ?", (run_id,)
            ).fetchone()
            revision_row = conn.execute(
                "SELECT * FROM transcript_revisions WHERE id = ?",
                (revision.id,),
            ).fetchone()
        return FinalizeOutcome(
            job=_job_from_row(job_row),
            run=_run_from_row(run_row),
            revision=_revision_from_row(revision_row),
            artifacts=tuple(inserted_artifacts),
        )

    def commit_edit_revision(
        self, public_id: str, edit: EditRevision
    ) -> RevisionOutcome:
        """§3.4a — create (and optionally select) a new revision."""
        now = _now_us()
        draft = edit.draft
        with self._db.transaction() as conn:
            job_row = self._load_job(conn, public_id)
            self._require_writable(
                conn, job_row, edit.expected_version
            )
            if edit.select:
                self._check_revision_precondition(
                    job_row["current_revision_id"],
                    edit.expected_current_revision_id,
                )
            existing = conn.execute(
                "SELECT 1 FROM transcript_revisions WHERE id = ? AND job_id = ?",
                (draft.id, public_id),
            ).fetchone()
            if existing is not None:
                raise Conflict(
                    "revision_exists",
                    f"revision id {draft.id!r} is already used",
                    current=draft.id,
                )
            run_id = self._validate_edit_parent(conn, public_id, draft)
            self._insert_revision_row(conn, draft, job_id=public_id)
            inserted = self._insert_published_artifacts(
                conn, edit.prepared_artifacts, job_id=public_id,
                run_id=run_id, revision_id=draft.id, now=now,
            )
            pointers_changed: list[str] = []
            if edit.select:
                conn.execute(
                    "UPDATE jobs SET current_revision_id = ?,"
                    " timed_revision_id = CASE WHEN ? THEN ?"
                    " ELSE timed_revision_id END,"
                    " num_speakers = ?, row_version = row_version + 1"
                    " WHERE public_id = ?",
                    (
                        draft.id,
                        1 if draft.has_timing else 0,
                        draft.id,
                        len(self._speaker_labels(draft)) or None,
                        public_id,
                    ),
                )
                pointers_changed.append("current_revision_id")
                if draft.has_timing:
                    pointers_changed.append("timed_revision_id")
            else:
                conn.execute(
                    "UPDATE jobs SET num_speakers = ?,"
                    " row_version = row_version + 1 WHERE public_id = ?",
                    (len(self._speaker_labels(draft)) or None, public_id),
                )
            event_kind = "edit" if edit.select else "edit_unselected"
            details = None
            if edit.select and edit.expected_current_revision_id is UNSET:
                details = json.dumps({"promote": "unconditional"})
            self._append_event(
                conn,
                JobEventDraft(
                    kind=event_kind,
                    at_us=now,
                    run_id=run_id,
                    message=f"revision {draft.id} committed",
                    details_json=details,
                ),
                job_id=public_id,
            )
            job_row, revision_row = self._reload_after_revision(
                conn, public_id, draft.id
            )
        return RevisionOutcome(
            job=_job_from_row(job_row),
            revision=_revision_from_row(revision_row),
            artifacts=tuple(inserted),
            created_revision=True,
            pointers_changed=tuple(pointers_changed),
        )

    def select_revision(
        self, public_id: str, sel: SelectRevision
    ) -> RevisionOutcome:
        """§3.4b — select an existing revision; the only selection path."""
        now = _now_us()
        with self._db.transaction() as conn:
            job_row = self._load_job(conn, public_id)
            self._require_writable(conn, job_row, sel.expected_version)
            self._check_revision_precondition(
                job_row["current_revision_id"],
                sel.expected_current_revision_id,
            )
            revision_row = conn.execute(
                "SELECT * FROM transcript_revisions"
                " WHERE id = ? AND job_id = ?",
                (sel.revision_id, public_id),
            ).fetchone()
            if revision_row is None:
                raise NotFound(
                    "revision_not_found",
                    f"No revision {sel.revision_id!r} for job {public_id!r}",
                    entity_kind="revision", entity_id=sel.revision_id,
                )
            run_row = conn.execute(
                "SELECT * FROM runs WHERE id = ? AND job_id = ?",
                (revision_row["run_id"], public_id),
            ).fetchone()
            if (
                run_row is None
                or run_row["ended_at_us"] is None
                or run_row["status"] not in _TERMINMINAL_RUN_STATUSES
            ):
                raise Conflict(
                    ERROR_CODE_RUN_OPEN,
                    "the selected revision's run is not terminal",
                    current=revision_row["run_id"],
                )
            inserted = self._insert_published_artifacts(
                conn, sel.prepared_artifacts, job_id=public_id,
                run_id=revision_row["run_id"], revision_id=sel.revision_id,
                now=now,
            )
            has_timing = bool(revision_row["has_timing"])
            would_change = (
                job_row["current_revision_id"] != sel.revision_id
                or bool(inserted)
                or (has_timing and job_row["timed_revision_id"] != sel.revision_id)
            )
            if not would_change:
                # Idempotent no-op: same row, same row_version, no event.
                job_row, revision_row = self._reload_after_revision(
                    conn, public_id, sel.revision_id
                )
                return RevisionOutcome(
                    job=_job_from_row(job_row),
                    revision=_revision_from_row(revision_row),
                    artifacts=(),
                    created_revision=False,
                    pointers_changed=(),
                )
            conn.execute(
                "UPDATE jobs SET current_revision_id = ?,"
                " timed_revision_id = CASE WHEN ? THEN ?"
                " ELSE timed_revision_id END,"
                " row_version = row_version + 1 WHERE public_id = ?",
                (
                    sel.revision_id,
                    1 if has_timing else 0,
                    sel.revision_id,
                    public_id,
                ),
            )
            self._append_event(
                conn,
                JobEventDraft(
                    kind="select",
                    at_us=now,
                    run_id=revision_row["run_id"],
                    message=f"revision {sel.revision_id} selected",
                ),
                job_id=public_id,
            )
            job_row, revision_row = self._reload_after_revision(
                conn, public_id, sel.revision_id
            )
        pointers = ["current_revision_id"]
        if has_timing:
            pointers.append("timed_revision_id")
        return RevisionOutcome(
            job=_job_from_row(job_row),
            revision=_revision_from_row(revision_row),
            artifacts=tuple(inserted),
            created_revision=False,
            pointers_changed=tuple(pointers),
        )

    def attach_artifacts(
        self, public_id: str, att: ArtifactAttachment
    ) -> RevisionOutcome:
        """§3.4c — attach regenerated artifacts; no pointer ever moves."""
        now = _now_us()
        if att.role not in ("current_text", "timed"):
            raise ValidationError(
                "invalid_attachment_role",
                "AttachmentRole is 'current_text' or 'timed' only",
                field="role",
            )
        with self._db.transaction() as conn:
            job_row = self._load_job(conn, public_id)
            self._require_writable(conn, job_row, att.expected_version)
            pointer = (
                job_row["timed_revision_id"]
                if att.role == "timed"
                else job_row["current_revision_id"]
            )
            if pointer != att.expected_revision_id or pointer != att.revision_id:
                raise Conflict(
                    ERROR_CODE_STALE_REVISION,
                    f"role {att.role!r} no longer names revision"
                    f" {att.revision_id!r}",
                    current=pointer,
                )
            for prepared in att.prepared_artifacts:
                if prepared.kind == "audio_conversion":
                    raise ValidationError(
                        "invalid_artifact_kind",
                        "audio_conversion is attached by finalize_success only",
                        field="kind",
                    )
                if att.role == "timed" and prepared.kind not in _TIMED_KINDS:
                    raise ValidationError(
                        "invalid_artifact_kind",
                        "role 'timed' attaches transcript_json/subtitle_srt",
                        field="kind",
                    )
                if att.role == "current_text" and prepared.kind != "transcript_txt":
                    raise ValidationError(
                        "invalid_artifact_kind",
                        "role 'current_text' attaches transcript_txt only",
                        field="kind",
                    )
            revision_row = conn.execute(
                "SELECT * FROM transcript_revisions"
                " WHERE id = ? AND job_id = ?",
                (att.revision_id, public_id),
            ).fetchone()
            if revision_row is None:
                raise NotFound(
                    "revision_not_found",
                    f"No revision {att.revision_id!r} for job {public_id!r}",
                    entity_kind="revision", entity_id=att.revision_id,
                )
            if not att.prepared_artifacts:
                # Idempotent no-op: nothing was missing.
                job_row, revision_row = self._reload_after_revision(
                    conn, public_id, att.revision_id
                )
                return RevisionOutcome(
                    job=_job_from_row(job_row),
                    revision=_revision_from_row(revision_row),
                    created_revision=False,
                )
            inserted = self._insert_published_artifacts(
                conn, att.prepared_artifacts, job_id=public_id,
                run_id=revision_row["run_id"], revision_id=att.revision_id,
                now=now,
            )
            conn.execute(
                "UPDATE jobs SET row_version = row_version + 1"
                " WHERE public_id = ?",
                (public_id,),
            )
            self._append_event(
                conn,
                JobEventDraft(
                    kind="artifact_repair",
                    at_us=now,
                    run_id=revision_row["run_id"],
                    message=f"artifacts regenerated for {att.revision_id}",
                ),
                job_id=public_id,
            )
            job_row, revision_row = self._reload_after_revision(
                conn, public_id, att.revision_id
            )
        return RevisionOutcome(
            job=_job_from_row(job_row),
            revision=_revision_from_row(revision_row),
            artifacts=tuple(inserted),
            created_revision=False,
            pointers_changed=(),
        )

    def claim_worker(
        self, *, probe: WorkerProbe, worker_pid: int | None = None
    ) -> WorkerClaim | None:
        """§9.4 claim gate: global §3.7 form plus PID probe; fails closed."""
        pid = os.getpid() if worker_pid is None else worker_pid
        with self._db.transaction() as conn:
            unresolved = conn.execute(
                "SELECT * FROM runs r WHERE r.provenance = 'runtime'"
                "   AND r.status <> 'queued'"
                "   AND (r.ended_at_us IS NULL OR r.worker_stopped_at_us IS NULL)"
            ).fetchall()
            if unresolved:
                self._fail_closed_or_running(unresolved, probe)
            target = conn.execute(
                "SELECT r.* FROM runs r JOIN jobs j ON j.public_id = r.job_id"
                " WHERE r.status = 'queued' AND r.provenance = 'runtime'"
                " ORDER BY j.created_at_us, j.public_id, r.attempt LIMIT 1"
            ).fetchone()
            if target is None:
                return None
            if target["worker_pid"] is not None:
                raise Conflict(
                    "stale_state",
                    "claim target already carries a worker pid",
                    current=target["worker_pid"],
                )
            conn.execute(
                "UPDATE runs SET worker_pid = ?, status = 'transcribing',"
                " started_at_us = ? WHERE id = ?",
                (pid, probe.probe_at_us, target["id"]),
            )
            conn.execute(
                "UPDATE jobs SET status = 'transcribing',"
                " row_version = row_version + 1 WHERE public_id = ?"
                " AND status = 'queued'",
                (target["job_id"],),
            )
            self._append_event(
                conn,
                JobEventDraft(
                    kind="worker_claimed",
                    at_us=probe.probe_at_us,
                    run_id=target["id"],
                    message=f"claimed by worker pid {pid}",
                ),
                job_id=target["job_id"],
            )
        return WorkerClaim(
            run_id=target["id"],
            job_id=target["job_id"],
            worker_pid=pid,
            claimed_at_us=probe.probe_at_us,
        )

    @staticmethod
    def _fail_closed_or_running(
        unresolved: Sequence[sqlite3.Row], probe: WorkerProbe
    ) -> None:
        live = {pid for pid in probe.live_pids}
        undecided = {pid for pid in probe.unresolved_pids}
        recorded = [row["worker_pid"] for row in unresolved]
        run_ids = tuple(str(row["id"]) for row in unresolved)
        positively_live = [p for p in recorded if p is not None and p in live]
        if positively_live:
            raise Conflict(
                ERROR_CODE_WORKER_STILL_RUNNING,
                "probe positively reports a recorded worker alive",
                detail=tuple(str(p) for p in positively_live),
            )
        no_probe_data = not probe.live_pids and not probe.unresolved_pids
        unprovable = (
            any(p is None for p in recorded)
            or any(p is not None and p in undecided for p in recorded)
            or no_probe_data
        )
        if unprovable:
            raise Conflict(
                ERROR_CODE_WORKER_UNCONFIRMED,
                "worker liveness is unproven; claim fails closed",
                detail=run_ids,
            )
        # Every recorded pid was probed and found dead: the claim may proceed.

    def authorize_deletion(
        self, public_id: str, *, expected_version: int
    ) -> DeletionTicket:
        """§4.2 step 1: gate and tombstone in one BEGIN IMMEDIATE."""
        now = _now_us()
        with self._db.transaction() as conn:
            row = self._load_job(conn, public_id)
            if row["deletion_state"] is not None:
                # Idempotent: a tombstoned job returns the same ticket.
                log_row = conn.execute(
                    "SELECT * FROM deletion_log WHERE entity_kind = 'job'"
                    "   AND entity_id = ? ORDER BY id DESC LIMIT 1",
                    (public_id,),
                ).fetchone()
                pending = conn.execute(
                    "SELECT COUNT(*) AS n FROM artifacts WHERE job_id = ?"
                    "   AND state = 'delete_pending'",
                    (public_id,),
                ).fetchone()["n"]
                return DeletionTicket(
                    entity_kind="job",
                    entity_id=public_id,
                    deletion_id=log_row["id"] if log_row is not None else 0,
                    state="cleanup_pending",
                    pending_counts={"artifacts": pending},
                )
            self._require_writable(conn, row, expected_version)
            open_runs = conn.execute(
                "SELECT id FROM runs WHERE job_id = ? AND ended_at_us IS NULL",
                (public_id,),
            ).fetchall()
            if open_runs:
                raise Conflict(
                    "job_active",
                    "job has an open run",
                    detail=tuple(str(r["id"]) for r in open_runs),
                )
            self._require_no_unconfirmed_writer(conn, public_id)
            artifact_count = conn.execute(
                "SELECT COUNT(*) AS n FROM artifacts WHERE job_id = ?"
                "   AND state = 'published'",
                (public_id,),
            ).fetchone()["n"]
            log_cursor = conn.execute(
                "INSERT INTO deletion_log (entity_kind, entity_id,"
                " request_at_us, state, detail_json)"
                " VALUES ('job', ?, ?, 'pending', ?)",
                (public_id, now, json.dumps({"requested_via": "repository"})),
            )
            conn.execute(
                "UPDATE jobs SET deletion_state = 'cleanup_pending',"
                " row_version = row_version + 1 WHERE public_id = ?",
                (public_id,),
            )
            conn.execute(
                "UPDATE artifacts SET state = 'delete_pending'"
                " WHERE job_id = ? AND state = 'published'",
                (public_id,),
            )
            self._append_event(
                conn,
                JobEventDraft(
                    kind="delete_requested",
                    at_us=now,
                    message="deletion authorized; cleanup pending",
                ),
                job_id=public_id,
            )
            deletion_id = log_cursor.lastrowid
        return DeletionTicket(
            entity_kind="job",
            entity_id=public_id,
            deletion_id=int(deletion_id or 0),
            state="cleanup_pending",
            pending_counts={"artifacts": artifact_count},
        )

    def mark_worker_stopped(
        self,
        run_id: str,
        *,
        expected_version: int,
        confirmation=None,
    ) -> Run:
        """§9.4 durable worker-stop confirmation for one run."""
        from .records import OperatorConfirmation

        now = _now_us()
        with self._db.transaction() as conn:
            run_row = self._load_run(conn, run_id)
            job_row = self._load_job(conn, run_row["job_id"])
            self._require_writable(conn, job_row, expected_version)
            if run_row["worker_stopped_at_us"] is not None:
                raise Conflict(
                    "stale_state",
                    "worker stop is already confirmed for this run",
                    current=run_row["worker_stopped_at_us"],
                )
            stopped_at = (
                confirmation.confirmed_at_us if confirmation is not None else now
            )
            ended_at = run_row["ended_at_us"]
            if ended_at is None:
                ended_at = stopped_at
            target_status = (
                "canceled"
                if run_row["cancel_requested_at_us"] is not None
                else "interrupted"
            )
            if confirmation is not None:
                conn.execute(
                    "INSERT INTO operator_confirmation (run_id, kind,"
                    " actor, asserted_at_us, note)"
                    " VALUES (?, 'worker_stopped', ?, ?, ?)",
                    (
                        run_id,
                        confirmation.confirmed_by,
                        confirmation.confirmed_at_us,
                        confirmation.reason,
                    ),
                )
            conn.execute(
                "UPDATE runs SET worker_stopped_at_us = ?, ended_at_us = ?,"
                " status = CASE WHEN status IN ('queued','transcribing',"
                " 'diarizing','merging','building_outputs','cancel_requested')"
                " THEN ? ELSE status END WHERE id = ?",
                (stopped_at, ended_at, target_status, run_id),
            )
            conn.execute(
                "UPDATE jobs SET status = ?, row_version = row_version + 1"
                " WHERE public_id = ? AND status NOT IN ('complete')",
                (target_status, job_row["public_id"]),
            )
            self._append_event(
                conn,
                JobEventDraft(
                    kind="worker_stopped",
                    at_us=now,
                    run_id=run_id,
                    message="worker stop confirmed"
                    + (" by operator assertion" if confirmation else ""),
                ),
                job_id=job_row["public_id"],
            )
            run_row = conn.execute(
                "SELECT * FROM runs WHERE id = ?", (run_id,)
            ).fetchone()
        return _run_from_row(run_row)

    def close_interrupted_run(
        self,
        run_id: str,
        result: RunResult,
        event: JobEventDraft,
        *,
        worker_stopped_at_us: int | None = None,
    ) -> Run:
        """Decision C (approved 2026-12-22): declared recovery closure.

        One ``BEGIN IMMEDIATE`` per open run (§9.3), appending the caller's
        ``run_recovered`` event. Recovery policy — which runs to close and
        with what outcome — is task 11's; this command only commits the
        decided closure. It performs no file or process work and never
        touches another run's ``worker_stopped_at_us``.
        """
        if event.kind != "run_recovered":
            raise ValidationError(
                "invalid_recovery_event",
                "close_interrupted_run requires a run_recovered event",
                field="kind",
            )
        if result.status == "complete":
            raise ValidationError(
                "invalid_run_result",
                "recovery never completes a run; use finalize_success",
                field="status",
            )
        now = _now_us()
        with self._db.transaction() as conn:
            run_row = self._load_run(conn, run_id)
            if run_row["ended_at_us"] is not None:
                raise Conflict(
                    "stale_state",
                    "recovery never writes to a run that is already terminal",
                    current=run_row["ended_at_us"],
                )
            if event.run_id is not None and event.run_id != run_id:
                raise ValidationError(
                    "invalid_recovery_event",
                    "event run_id does not match the closed run",
                    field="run_id",
                )
            conn.execute(
                "UPDATE runs SET status = ?, ended_at_us = ?,"
                " worker_stopped_at_us = COALESCE(?, worker_stopped_at_us),"
                " observed_compute_json = ?, error_code = ?,"
                " error_summary = ? WHERE id = ?",
                (
                    result.status,
                    result.ended_at_us,
                    worker_stopped_at_us,
                    result.observed_compute_json,
                    result.error_code,
                    result.error_summary,
                    run_id,
                ),
            )
            conn.execute(
                "UPDATE jobs SET status = ?, row_version = row_version + 1"
                " WHERE public_id = ?",
                (result.status, run_row["job_id"]),
            )
            self._append_event(conn, event, job_id=run_row["job_id"])
            run_row = conn.execute(
                "SELECT * FROM runs WHERE id = ?", (run_id,)
            ).fetchone()
        return _run_from_row(run_row)

    def set_group(
        self, public_id: str, group_id: str | None, *, expected_version: int
    ) -> Job:
        """Logical group membership only; artifacts never relocate (§8)."""
        now = _now_us()
        with self._db.transaction() as conn:
            row = self._load_job(conn, public_id)
            self._require_writable(conn, row, expected_version)
            if group_id is not None:
                exists = conn.execute(
                    "SELECT 1 FROM groups WHERE id = ?", (group_id,)
                ).fetchone()
                if exists is None:
                    raise NotFound(
                        "group_not_found", f"No group {group_id!r}",
                        entity_kind="group", entity_id=group_id,
                    )
            if row["group_id"] == group_id:
                return _job_from_row(row)  # no-op: no event, no increment
            conn.execute(
                "UPDATE jobs SET group_id = ?, row_version = row_version + 1"
                " WHERE public_id = ?",
                (group_id, public_id),
            )
            self._append_event(
                conn,
                JobEventDraft(
                    kind="set_group",
                    at_us=now,
                    message=f"group set to {group_id!r}",
                ),
                job_id=public_id,
            )
            row = conn.execute(
                "SELECT * FROM jobs WHERE public_id = ?", (public_id,)
            ).fetchone()
        return _job_from_row(row)

    # -- catalog: groups and dictionaries (§11) ------------------------

    def create_group(self, name: str, *, now_us: int | None = None) -> Group:
        now = now_us if now_us is not None else _now_us()
        if not isinstance(name, str) or not name.strip():
            raise ValidationError(
                "invalid_group_name", "group name must be non-empty",
                field="name",
            )
        group_id = _allocate_group_id()
        with self._db.transaction() as conn:
            existing = conn.execute(
                "SELECT 1 FROM groups WHERE name = ?", (name,)
            ).fetchone()
            if existing is not None:
                raise ValidationError(
                    "duplicate_group_name",
                    f"group name {name!r} already exists",
                    field="name",
                )
            conn.execute(
                "INSERT INTO groups (id, name, created_at_us, updated_at_us)"
                " VALUES (?, ?, ?, ?)",
                (group_id, name, now, now),
            )
            row = conn.execute(
                "SELECT * FROM groups WHERE id = ?", (group_id,)
            ).fetchone()
        return _group_from_row(row)

    def list_groups(self) -> tuple[Group, ...]:
        with self._db.connection() as conn:
            rows = conn.execute(
                "SELECT * FROM groups ORDER BY name"
            ).fetchall()
        return tuple(_group_from_row(row) for row in rows)

    def delete_group(self, group_id: str) -> DeletionTicket:
        """Refused while any job or dictionary row references the group."""
        now = _now_us()
        with self._db.transaction() as conn:
            row = conn.execute(
                "SELECT * FROM groups WHERE id = ?", (group_id,)
            ).fetchone()
            if row is None:
                raise NotFound(
                    "group_not_found", f"No group {group_id!r}",
                    entity_kind="group", entity_id=group_id,
                )
            referencing_jobs = conn.execute(
                "SELECT public_id FROM jobs WHERE group_id = ?"
                " ORDER BY public_id",
                (group_id,),
            ).fetchall()
            dictionary_rows = conn.execute(
                "SELECT COUNT(*) AS n FROM dictionary_entries"
                " WHERE group_id = ?",
                (group_id,),
            ).fetchone()["n"]
            if referencing_jobs or dictionary_rows:
                detail = tuple(str(r["public_id"]) for r in referencing_jobs)
                raise Conflict(
                    "group_in_use",
                    f"group is referenced by {len(referencing_jobs)} job(s)"
                    f" and {dictionary_rows} dictionary entr(ies)",
                    detail=detail,
                )
            log_cursor = conn.execute(
                "INSERT INTO deletion_log (entity_kind, entity_id,"
                " request_at_us, completed_at_us, state, detail_json)"
                " VALUES ('group', ?, ?, ?, 'complete', ?)",
                (group_id, now, now, json.dumps({"hard_delete": True})),
            )
            conn.execute("DELETE FROM groups WHERE id = ?", (group_id,))
            deletion_id = log_cursor.lastrowid
        return DeletionTicket(
            entity_kind="group",
            entity_id=group_id,
            deletion_id=int(deletion_id or 0),
            state="complete",
        )

    def upsert_dictionary(
        self,
        scope: DictionaryScope,
        entries: Sequence[DictionaryEntryDraft],
        *,
        now_us: int | None = None,
    ) -> None:
        """§11 dictionary commit; precedence policy itself is task 05/08's."""
        now = now_us if now_us is not None else _now_us()
        if (scope.kind == "global") != (scope.group_id is None):
            raise ValidationError(
                "invalid_dictionary_scope",
                "(kind == 'global') must equal (group_id is None)",
                field="scope",
            )
        seen_keys: set[str] = set()
        for entry in entries:
            if entry.source_key in seen_keys:
                raise ValidationError(
                    "duplicate_source_key",
                    f"duplicate source key {entry.source_key!r} in one upsert",
                    field="source_key",
                )
            seen_keys.add(entry.source_key)
        with self._db.transaction() as conn:
            if scope.group_id is not None:
                exists = conn.execute(
                    "SELECT 1 FROM groups WHERE id = ?", (scope.group_id,)
                ).fetchone()
                if exists is None:
                    raise NotFound(
                        "group_not_found", f"No group {scope.group_id!r}",
                        entity_kind="group", entity_id=scope.group_id,
                    )
            self._insert_dictionary_rows(conn, scope, entries, now)

    def resolve_dictionary(
        self, group_id: str | None
    ) -> tuple[DictionaryEntry, ...]:
        """Group-over-global precedence (contracts.md §11); read-only."""
        with self._db.connection() as conn:
            if group_id is not None:
                rows = conn.execute(
                    "SELECT * FROM dictionary_entries"
                    " WHERE scope_kind = 'group' AND group_id = ?"
                    " ORDER BY ordinal, source_key",
                    (group_id,),
                ).fetchall()
                group_keys = {row["source_key"] for row in rows}
                global_rows = [
                    row
                    for row in conn.execute(
                        "SELECT * FROM dictionary_entries"
                        " WHERE scope_kind = 'global'"
                        " ORDER BY ordinal, source_key"
                    ).fetchall()
                    if row["source_key"] not in group_keys
                ]
                combined = sorted(
                    [*rows, *global_rows],
                    key=lambda r: (r["scope_kind"] != "group", r["ordinal"], r["source_key"]),
                )
            else:
                combined = conn.execute(
                    "SELECT * FROM dictionary_entries"
                    " WHERE scope_kind = 'global' ORDER BY ordinal, source_key"
                ).fetchall()
        return tuple(_dictionary_from_row(row) for row in combined)

    # -- decision B: atomic imported-record checkpoint -------------------

    def import_legacy_record(
        self,
        import_id: str,
        record: LegacyJobRecord,
        *,
        mapped_status: JobStatus,
        created_at_us: int,
        cursor: str,
        source: LegacySource,
        source_sha256: str,
        runs: tuple[tuple[LegacyRunRecord, str, JobStatus], ...] = (),
        transcripts: tuple[tuple[LegacyTranscriptCandidate, str, str], ...] = (),
        artifacts: tuple[tuple[LegacyArtifactRecord, str, str | None], ...] = (),
        group_id: str | None = None,
        now_us: int | None = None,
    ) -> ImportCheckpoint:
        """Decision B (approved 2026-12-22): one normalized legacy record.

        Writes the job row, its imported runs, revisions and artifact rows,
        and the record's ``import_checkpoints`` row in a single
        ``BEGIN IMMEDIATE`` so a crash can never leave an imported record
        without its checkpoint or vice versa. The importer (task 07)
        orchestrates per-record calls and owns mapping policy; this command
        takes the already-resolved decisions as explicit arguments: each run
        and each transcript candidate carries its caller-allocated id
        (records.md §2b), and each artifact row names the run — and, when
        its kind requires one, the revision — it attaches to. Imported runs
        carry ``provenance='legacy_import'`` and are never assigned a
        ``worker_stopped_at_us`` (§12).
        """
        now = now_us if now_us is not None else _now_us()
        with self._db.transaction() as conn:
            import_row = conn.execute(
                "SELECT * FROM legacy_imports WHERE source_root_id = ?"
                "   AND source_path = ? AND source_sha256 = ?",
                (source.root_id, source.path, source_sha256),
            ).fetchone()
            if import_row is None:
                try:
                    conn.execute(
                        "INSERT INTO legacy_imports (id, source_root_id,"
                        " source_path, source_sha256, source_kind, state,"
                        " first_seen_at_us, last_seen_at_us)"
                        " VALUES (?, ?, ?, ?, ?, 'active', ?, ?)",
                        (
                            import_id, source.root_id, source.path,
                            source_sha256, source.kind, now, now,
                        ),
                    )
                except sqlite3.IntegrityError:
                    existing = conn.execute(
                        "SELECT id FROM legacy_imports WHERE id = ?",
                        (import_id,),
                    ).fetchone()
                    if existing is None:
                        raise
                import_row = conn.execute(
                    "SELECT * FROM legacy_imports WHERE id = ?", (import_id,)
                ).fetchone()
            else:
                import_id = import_row["id"]
                conn.execute(
                    "UPDATE legacy_imports SET last_seen_at_us = ? WHERE id = ?",
                    (now, import_id),
                )
            existing_checkpoint = conn.execute(
                "SELECT * FROM import_checkpoints WHERE import_id = ?"
                "   AND cursor = ?",
                (import_id, cursor),
            ).fetchone()
            if existing_checkpoint is not None and existing_checkpoint["status"] == "done":
                # Idempotent replay: nothing is re-imported.
                return ImportCheckpoint(
                    import_id=import_id,
                    cursor=cursor,
                    status="done",
                    updated_at_us=existing_checkpoint["updated_at_us"],
                    details_json=existing_checkpoint["details_json"],
                )
            if conn.execute(
                "SELECT 1 FROM jobs WHERE public_id = ?", (record.public_id,)
            ).fetchone() is not None:
                raise Conflict(
                    "duplicate_public_id",
                    f"job {record.public_id!r} already exists",
                    current=record.public_id,
                )
            if group_id is not None and conn.execute(
                "SELECT 1 FROM groups WHERE id = ?", (group_id,)
            ).fetchone() is None:
                raise NotFound(
                    "group_not_found", f"No group {group_id!r}",
                    entity_kind="group", entity_id=group_id,
                )
            settings_json = record.settings_json_raw or "{}"
            conn.execute(
                "INSERT INTO jobs (public_id, recording_id, group_id,"
                " status, filename, created_at_us, settings_json,"
                " settings_schema_version)"
                " VALUES (?, NULL, ?, ?, ?, ?, ?, ?)",
                (
                    record.public_id, group_id, mapped_status,
                    record.filename, created_at_us, settings_json,
                    _LEGACY_SETTINGS_SCHEMA_VERSION,
                ),
            )
            run_ids: list[str] = []
            for legacy_run, run_id, run_status in runs:
                self._insert_legacy_run(conn, legacy_run, run_id, run_status, now)
                run_ids.append(run_id)
            revision_ids: list[str] = []
            for candidate, run_id, revision_id in transcripts:
                if run_id not in run_ids:
                    raise ValidationError(
                        "invalid_transcript_target",
                        f"transcript candidate names run {run_id!r},"
                        " which is not part of this record",
                        field="run_id",
                    )
                self._insert_legacy_transcript(
                    conn, record.public_id, candidate, run_id, revision_id, now
                )
                revision_ids.append(revision_id)
            for artifact_record, run_id, revision_id in artifacts:
                if run_id not in run_ids:
                    raise ValidationError(
                        "invalid_artifact_target",
                        f"artifact names run {run_id!r}, which is not part"
                        " of this record",
                        field="run_id",
                    )
                if revision_id is not None and revision_id not in revision_ids:
                    raise ValidationError(
                        "invalid_artifact_target",
                        f"artifact names revision {revision_id!r}, which is"
                        " not part of this record",
                        field="revision_id",
                    )
                self._insert_legacy_artifact(
                    conn, record.public_id, artifact_record, run_id,
                    revision_id, now,
                )
            self._append_event(
                conn,
                JobEventDraft(
                    kind="legacy_imported",
                    at_us=now,
                    message=f"imported from {source.path}",
                    details_json=json.dumps(
                        {"source_ref": record.source_ref or None},
                        sort_keys=True,
                    ),
                ),
                job_id=record.public_id,
            )
            details = json.dumps(
                {
                    "runs": len(runs),
                    "transcripts": len(transcripts),
                    "artifacts": len(artifacts),
                },
                sort_keys=True,
            )
            conn.execute(
                "INSERT INTO import_checkpoints (import_id, cursor, status,"
                " updated_at_us, details_json) VALUES (?, ?, 'done', ?, ?)"
                " ON CONFLICT (import_id, cursor) DO UPDATE SET"
                " status = 'done', updated_at_us = excluded.updated_at_us,"
                " details_json = excluded.details_json",
                (import_id, cursor, now, details),
            )
        return ImportCheckpoint(
            import_id=import_id,
            cursor=cursor,
            status="done",
            updated_at_us=now,
            details_json=details,
        )

    # ------------------------------------------------------------------
    # Private in-transaction helpers (never open or commit a transaction)
    # ------------------------------------------------------------------

    @staticmethod
    def _require_in_transaction(conn: sqlite3.Connection) -> None:
        if not conn.in_transaction:
            raise RuntimeError(
                "insertion helpers require the caller's open transaction"
                " (contracts.md §5.2)"
            )

    def _insert_job_row(
        self, conn: sqlite3.Connection, draft: JobDraft, now: int
    ) -> sqlite3.Row:
        self._require_in_transaction(conn)
        if draft.recording_id is not None:
            recording = conn.execute(
                "SELECT state FROM recordings WHERE id = ?",
                (draft.recording_id,),
            ).fetchone()
            if recording is None:
                raise NotFound(
                    "recording_not_found",
                    f"No recording {draft.recording_id!r}",
                    entity_kind="recording", entity_id=draft.recording_id,
                )
            if recording["state"] != "active":
                raise Conflict(
                    "recording_unavailable",
                    "recording is not active",
                    current=recording["state"],
                )
        if draft.group_id is not None:
            if conn.execute(
                "SELECT 1 FROM groups WHERE id = ?", (draft.group_id,)
            ).fetchone() is None:
                raise NotFound(
                    "group_not_found", f"No group {draft.group_id!r}",
                    entity_kind="group", entity_id=draft.group_id,
                )
        public_id = draft.public_id
        for _ in range(8):
            if public_id is None:
                public_id = _allocate_public_id()
            if conn.execute(
                "SELECT 1 FROM jobs WHERE public_id = ?", (public_id,)
            ).fetchone() is None:
                break
            if draft.public_id is not None:
                raise Conflict(
                    "duplicate_public_id",
                    f"job {public_id!r} already exists",
                    current=public_id,
                )
            public_id = None
        created_at = draft.created_at_us if draft.created_at_us is not None else now
        conn.execute(
            "INSERT INTO jobs (public_id, recording_id, group_id, status,"
            " filename, language_code, num_speakers, created_at_us,"
            " settings_json, settings_schema_version)"
            " VALUES (?, ?, ?, 'queued', ?, ?, ?, ?, ?, ?)",
            (
                public_id, draft.recording_id, draft.group_id, draft.filename,
                draft.language_code, draft.num_speakers, created_at,
                draft.settings_json, draft.settings_schema_version,
            ),
        )
        return conn.execute(
            "SELECT * FROM jobs WHERE public_id = ?", (public_id,)
        ).fetchone()

    def _insert_run_row(
        self,
        conn: sqlite3.Connection,
        job_id: str,
        draft: RunDraft,
        *,
        attempt: int,
        status: JobStatus,
        now: int,
    ) -> sqlite3.Row:
        self._require_in_transaction(conn)
        run_id = _allocate_run_id()
        conn.execute(
            "INSERT INTO runs (id, job_id, attempt, status, provenance,"
            " requested_settings_json, settings_schema_version,"
            " model_snapshot_json, model_source, model_revision,"
            " requested_compute_json)"
            " VALUES (?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?)",
            (
                run_id, job_id, attempt, status, draft.provenance,
                draft.requested_settings_json, draft.settings_schema_version,
                draft.model_snapshot_json, draft.model_source,
                draft.model_revision, draft.requested_compute_json,
            ),
        )
        return conn.execute(
            "SELECT * FROM runs WHERE id = ?", (run_id,)
        ).fetchone()

    def _insert_revision_row(
        self,
        conn: sqlite3.Connection,
        draft: RevisionDraft,
        *,
        job_id: str,
    ) -> None:
        """Private insertion primitive (§ task-04 scope); never commits."""
        self._require_in_transaction(conn)
        created_at = draft.created_at_us if draft.created_at_us is not None else _now_us()
        if draft.has_timing:
            if draft.text_body is not None:
                raise ValidationError(
                    "invalid_revision",
                    "a timed revision must not carry text_body",
                    field="text_body",
                )
            if not draft.segments:
                raise ValidationError(
                    "invalid_revision",
                    "a timed revision requires segments",
                    field="segments",
                )
        else:
            if draft.text_body is None:
                raise ValidationError(
                    "invalid_revision",
                    "a text-only revision requires text_body",
                    field="text_body",
                )
            if draft.segments:
                raise ValidationError(
                    "invalid_revision",
                    "a text-only revision must not carry segments",
                    field="segments",
                )
        labels = self._speaker_labels(draft)
        conn.execute(
            "INSERT INTO transcript_revisions (id, job_id, run_id,"
            " parent_revision_id, origin, created_at_us, language_code,"
            " duration_s, has_timing, text_body, source_provenance_json,"
            " unknown_fields_json, num_speakers)"
            " VALUES (?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?)",
            (
                draft.id, job_id, draft.run_id, draft.parent_revision_id,
                draft.origin, created_at, draft.language_code,
                draft.duration_s, 1 if draft.has_timing else 0,
                draft.text_body, draft.source_provenance_json,
                draft.unknown_fields_json, len(labels) or None,
            ),
        )
        id_map = self._speaker_id_map(draft)
        self._insert_speaker_rows(conn, draft, labels, id_map)
        self._insert_segment_rows(conn, draft, labels, id_map)

    def _insert_segment_rows(
        self,
        conn: sqlite3.Connection,
        draft: RevisionDraft,
        labels: Sequence[str],
        speaker_ids: Mapping[str, str],
    ) -> None:
        self._require_in_transaction(conn)
        previous_end: float | None = None
        for index, segment in enumerate(draft.segments):
            if segment.ordinal != index:
                raise ValidationError(
                    "invalid_segment_ordinal",
                    "segment ordinals must be contiguous from 0",
                    field="segments",
                )
            if draft.has_timing:
                if segment.start_s is None or segment.end_s is None:
                    raise ValidationError(
                        "invalid_segment_timing",
                        "a timed revision requires start_s/end_s on every"
                        " segment",
                        field="segments",
                    )
                if segment.end_s < segment.start_s:
                    raise ValidationError(
                        "invalid_segment_timing",
                        "segment end_s precedes start_s",
                        field="segments",
                    )
            elif segment.start_s is not None or segment.end_s is not None:
                raise ValidationError(
                    "invalid_segment_timing",
                    "a text-only revision must not carry segment timing",
                    field="segments",
                )
            if segment.speaker_label is not None and segment.speaker_label not in labels:
                raise ValidationError(
                    "invalid_speaker_label",
                    f"segment references undeclared speaker"
                    f" {segment.speaker_label!r}",
                    field="speaker_label",
                )
            conn.execute(
                "INSERT INTO segments (revision_id, ordinal, start_s, end_s,"
                " speaker_id, text, word_data_json) VALUES (?, ?, ?, ?, ?, ?, ?)",
                (
                    draft.id, segment.ordinal, segment.start_s, segment.end_s,
                    speaker_ids.get(segment.speaker_label)
                    if segment.speaker_label is not None else None,
                    segment.text, segment.word_data_json,
                ),
            )
            previous_end = segment.end_s

    def _insert_speaker_rows(
        self,
        conn: sqlite3.Connection,
        draft: RevisionDraft,
        labels: Sequence[str],
        speaker_ids: Mapping[str, str],
    ) -> None:
        self._require_in_transaction(conn)
        for ordinal, label in enumerate(labels):
            conn.execute(
                "INSERT INTO speakers (id, revision_id, ordinal, label)"
                " VALUES (?, ?, ?, ?)",
                (speaker_ids[label], draft.id, ordinal, label),
            )

    def _insert_group_row(
        self, conn: sqlite3.Connection, name: str, now: int
    ) -> sqlite3.Row:
        """Private insertion primitive used by catalog commands."""
        self._require_in_transaction(conn)
        group_id = _allocate_group_id()
        conn.execute(
            "INSERT INTO groups (id, name, created_at_us, updated_at_us)"
            " VALUES (?, ?, ?, ?)",
            (group_id, name, now, now),
        )
        return conn.execute(
            "SELECT * FROM groups WHERE id = ?", (group_id,)
        ).fetchone()

    def _insert_dictionary_rows(
        self,
        conn: sqlite3.Connection,
        scope: DictionaryScope,
        entries: Sequence[DictionaryEntryDraft],
        now: int,
    ) -> None:
        """Private insertion primitive; partial unique indexes enforce §11."""
        self._require_in_transaction(conn)
        for entry in entries:
            existing = conn.execute(
                "SELECT id FROM dictionary_entries WHERE scope_kind = ?"
                "   AND COALESCE(group_id, '') = ? AND source_key = ?",
                (scope.kind, scope.group_id or "", entry.source_key),
            ).fetchone()
            if existing is not None:
                conn.execute(
                    "UPDATE dictionary_entries SET replacement = ?,"
                    " ordinal = ?, updated_at_us = ? WHERE id = ?",
                    (entry.replacement, entry.ordinal, now, existing["id"]),
                )
            else:
                conn.execute(
                    "INSERT INTO dictionary_entries (id, scope_kind,"
                    " group_id, source_key, replacement, ordinal,"
                    " created_at_us, updated_at_us)"
                    " VALUES (?, ?, ?, ?, ?, ?, ?, ?)",
                    (
                        uuid.uuid4().hex, scope.kind, scope.group_id,
                        entry.source_key, entry.replacement, entry.ordinal,
                        now, now,
                    ),
                )

    # -- shared validation helpers --------------------------------------

    @staticmethod
    def _speaker_labels(draft: RevisionDraft) -> tuple[str, ...]:
        if draft.speakers:
            labels = [speaker.label for speaker in draft.speakers]
            if len(set(labels)) != len(labels):
                raise ValidationError(
                    "invalid_speaker_labels",
                    "speaker labels must be unique within a revision",
                    field="speakers",
                )
            ordinals = sorted(speaker.ordinal for speaker in draft.speakers)
            if ordinals != list(range(len(ordinals))):
                raise ValidationError(
                    "invalid_speaker_labels",
                    "speaker ordinals must be contiguous from 0",
                    field="speakers",
                )
            return tuple(labels)
        seen: list[str] = []
        for segment in draft.segments:
            label = segment.speaker_label
            if label is not None and label not in seen:
                seen.append(label)
        return tuple(seen)

    def _speaker_id_map(self, draft: RevisionDraft) -> dict[str, str]:
        mapping: dict[str, str] = {}
        for label in self._speaker_labels(draft):
            mapping[label] = uuid.uuid4().hex
        return mapping

    def _load_job(
        self, conn: sqlite3.Connection, public_id: str
    ) -> sqlite3.Row:
        row = conn.execute(
            "SELECT * FROM jobs WHERE public_id = ?", (public_id,)
        ).fetchone()
        if row is None:
            raise NotFound(
                "job_not_found", f"No job {public_id!r}",
                entity_kind="job", entity_id=public_id,
            )
        return row

    @staticmethod
    def _load_run(conn: sqlite3.Connection, run_id: str) -> sqlite3.Row:
        row = conn.execute(
            "SELECT * FROM runs WHERE id = ?", (run_id,)
        ).fetchone()
        if row is None:
            raise NotFound(
                "run_not_found", f"No run {run_id!r}",
                entity_kind="run", entity_id=run_id,
            )
        return row

    @staticmethod
    def _require_writable(
        conn: sqlite3.Connection, job_row: sqlite3.Row, expected_version: int
    ) -> None:
        if job_row["deletion_state"] is not None:
            raise Conflict(
                "job_deleted",
                "job is tombstoned for cleanup",
                current=job_row["deletion_state"],
            )
        if job_row["row_version"] != expected_version:
            raise Conflict(
                ERROR_CODE_STALE_JOB,
                "row_version precondition failed",
                current=job_row["row_version"],
            )

    @staticmethod
    def _require_no_unconfirmed_writer(
        conn: sqlite3.Connection, public_id: str
    ) -> None:
        # contracts.md §3.7: evaluated over ALL runs of the job, never
        # narrowed to current_run_id or the latest attempt.
        rows = conn.execute(
            "SELECT id FROM runs r WHERE r.job_id = ?"
            "   AND r.provenance = 'runtime'"
            "   AND r.ended_at_us IS NOT NULL"
            "   AND r.worker_stopped_at_us IS NULL"
            "   AND r.status <> 'queued'",
            (public_id,),
        ).fetchall()
        if rows:
            raise Conflict(
                ERROR_CODE_WORKER_UNCONFIRMED,
                "a run of this job may still write; worker liveness is"
                " unproven",
                detail=tuple(str(row["id"]) for row in rows),
            )

    @staticmethod
    def _check_revision_precondition(
        current: str | None, expected: object
    ) -> None:
        if expected is UNSET or isinstance(expected, type(UNSET)):
            return  # omitted: the caller does not care
        if expected is None:
            if current is not None:
                raise Conflict(
                    "unexpected_current_revision",
                    "a revision is already selected",
                    current=current,
                )
            return
        if current != expected:
            raise Conflict(
                ERROR_CODE_STALE_REVISION,
                "the current revision pointer moved",
                current=current,
            )

    def _validate_edit_parent(
        self,
        conn: sqlite3.Connection,
        public_id: str,
        draft: RevisionDraft,
    ) -> str:
        run_row = conn.execute(
            "SELECT * FROM runs WHERE id = ? AND job_id = ?",
            (draft.run_id, public_id),
        ).fetchone()
        if run_row is None:
            raise NotFound(
                "run_not_found",
                f"revision draft names run {draft.run_id!r} of another job",
                entity_kind="run", entity_id=draft.run_id,
            )
        if draft.parent_revision_id is not None:
            parent = conn.execute(
                "SELECT * FROM transcript_revisions"
                " WHERE id = ? AND job_id = ?",
                (draft.parent_revision_id, public_id),
            ).fetchone()
            if parent is None:
                raise NotFound(
                    "revision_not_found",
                    f"parent revision {draft.parent_revision_id!r} does not"
                    " belong to this job",
                    entity_kind="revision", entity_id=draft.parent_revision_id,
                )
            child_created = (
                draft.created_at_us if draft.created_at_us is not None
                else _now_us()
            )
            if parent["created_at_us"] >= child_created:
                raise ValidationError(
                    "invalid_parent_revision",
                    "parent revision is not older than its child",
                    field="parent_revision_id",
                )
            if parent["run_id"] != draft.run_id:
                raise ValidationError(
                    "invalid_parent_revision",
                    "a child revision reuses its parent's run_id (§3.4a)",
                    field="run_id",
                )
        if run_row["ended_at_us"] is None or run_row["status"] not in (
            "complete", "failed", "interrupted", "canceled",
        ):
            raise Conflict(
                ERROR_CODE_RUN_OPEN,
                "the revision's run is not terminal",
                current=draft.run_id,
            )
        return draft.run_id

    def _validate_prepared_artifacts(
        self,
        conn: sqlite3.Connection,
        prepared: Sequence[PreparedArtifact],
        *,
        job_id: str,
        run_id: str,
        revision_id: str | None,
    ) -> None:
        for artifact in prepared:
            if (
                artifact.job_id != job_id
                or artifact.run_id != run_id
                or artifact.revision_id != revision_id
            ):
                raise Conflict(
                    ERROR_CODE_ARTIFACT_TARGET_MISMATCH,
                    "prepared artifact ownership disagrees with the"
                    " committed rows",
                    current=artifact.id,
                )
            claimed = conn.execute(
                "SELECT 1 FROM artifacts WHERE root_id = ? AND relative_path = ?",
                (artifact.root_id, artifact.relative_path),
            ).fetchone()
            if claimed is not None:
                raise Conflict(
                    ERROR_CODE_ARTIFACT_TARGET_MISMATCH,
                    "prepared artifact path is already claimed by a live"
                    " artifact row",
                    current=artifact.relative_path,
                )

    def _insert_published_artifacts(
        self,
        conn: sqlite3.Connection,
        prepared: Sequence[PreparedArtifact],
        *,
        job_id: str,
        run_id: str,
        revision_id: str | None,
        now: int,
    ) -> tuple[Artifact, ...]:
        self._require_in_transaction(conn)
        self._validate_prepared_artifacts(
            conn, prepared, job_id=job_id, run_id=run_id,
            revision_id=revision_id,
        )
        inserted: list[Artifact] = []
        generation_cache: dict[str, int] = {}
        for artifact in prepared:
            cache_key = f"{job_id}:{artifact.kind}"
            if cache_key in generation_cache:
                generation = generation_cache[cache_key] + 1
            else:
                current = conn.execute(
                    "SELECT COALESCE(MAX(generation), 0) AS g FROM artifacts"
                    " WHERE job_id = ? AND kind = ?",
                    (job_id, artifact.kind),
                ).fetchone()["g"]
                generation = current + 1
            generation_cache[cache_key] = generation
            conn.execute(
                "INSERT INTO artifacts (id, job_id, run_id, revision_id,"
                " kind, root_id, relative_path, media_type, size_bytes,"
                " sha256, generation, state, created_at_us, published_at_us)"
                " VALUES (?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, 'published', ?, ?)",
                (
                    artifact.id, job_id, artifact.run_id, artifact.revision_id,
                    artifact.kind, artifact.root_id, artifact.relative_path,
                    artifact.media_type, artifact.size_bytes, artifact.sha256,
                    generation, now, now,
                ),
            )
            inserted.append(
                Artifact(
                    id=artifact.id,
                    job_id=job_id,
                    run_id=artifact.run_id,
                    kind=artifact.kind,
                    root_id=artifact.root_id,
                    relative_path=artifact.relative_path,
                    generation=generation,
                    state="published",
                    created_at_us=now,
                    revision_id=artifact.revision_id,
                    media_type=artifact.media_type,
                    size_bytes=artifact.size_bytes,
                    sha256=artifact.sha256,
                    published_at_us=now,
                )
            )
        return tuple(inserted)

    def _reload_after_revision(
        self, conn: sqlite3.Connection, public_id: str, revision_id: str
    ) -> tuple[sqlite3.Row, sqlite3.Row]:
        job_row = conn.execute(
            "SELECT * FROM jobs WHERE public_id = ?", (public_id,)
        ).fetchone()
        revision_row = conn.execute(
            "SELECT * FROM transcript_revisions WHERE id = ?",
            (revision_id,),
        ).fetchone()
        return job_row, revision_row

    def _append_event(
        self,
        conn: sqlite3.Connection,
        event: JobEventDraft,
        *,
        job_id: str,
    ) -> None:
        self._require_in_transaction(conn)
        conn.execute(
            "INSERT INTO job_events (job_id, run_id, at_us, kind, stage,"
            " message, details_json) VALUES (?, ?, ?, ?, ?, ?, ?)",
            (
                job_id, event.run_id, event.at_us, event.kind,
                event.stage, event.message, event.details_json,
            ),
        )

    # -- legacy import private helpers (inside the import transaction) ----

    def _insert_legacy_run(
        self,
        conn: sqlite3.Connection,
        legacy_run: LegacyRunRecord,
        run_id: str,
        mapped_status: JobStatus,
        now: int,
    ) -> str:
        self._require_in_transaction(conn)
        started = (
            _parse_iso_us(legacy_run.started_at_raw, field="started_at_raw")
            if legacy_run.started_at_raw else None
        )
        ended = (
            _parse_iso_us(legacy_run.ended_at_raw, field="ended_at_raw")
            if legacy_run.ended_at_raw else None
        )
        conn.execute(
            "INSERT INTO runs (id, job_id, attempt, status, provenance,"
            " model_source, started_at_us, ended_at_us, error_summary)"
            " VALUES (?, ?, ?, ?, 'legacy_import', ?, ?, ?, ?)",
            (
                run_id, legacy_run.job_public_id, legacy_run.attempt,
                mapped_status, legacy_run.model_source, started, ended,
                legacy_run.error_summary,
            ),
        )
        return run_id

    def _insert_legacy_transcript(
        self,
        conn: sqlite3.Connection,
        job_id: str,
        candidate: LegacyTranscriptCandidate,
        run_id: str,
        revision_id: str,
        now: int,
    ) -> str:
        self._require_in_transaction(conn)
        draft = RevisionDraft(
            id=revision_id,
            origin=candidate.origin,
            run_id=run_id,
            has_timing=candidate.has_timing,
            segments=candidate.segments,
            text_body=candidate.text_body,
            language_code=candidate.language_code,
            duration_s=candidate.duration_s,
            unknown_fields_json=candidate.unknown_fields_json,
            created_at_us=now,
        )
        self._insert_revision_row(conn, draft, job_id=job_id)
        return revision_id

    def _insert_legacy_artifact(
        self,
        conn: sqlite3.Connection,
        job_id: str,
        artifact: LegacyArtifactRecord,
        run_id: str,
        revision_id: str | None,
        now: int,
    ) -> None:
        self._require_in_transaction(conn)
        if (artifact.kind == "audio_conversion") != (revision_id is None):
            raise ValidationError(
                "invalid_artifact_target",
                "legacy artifact revision target contradicts its kind",
                field="revision_id",
            )
        current = conn.execute(
            "SELECT COALESCE(MAX(generation), 0) AS g FROM artifacts"
            " WHERE job_id = ? AND kind = ?",
            (job_id, artifact.kind),
        ).fetchone()["g"]
        conn.execute(
            "INSERT INTO artifacts (id, job_id, run_id, revision_id, kind,"
            " root_id, relative_path, media_type, size_bytes, sha256,"
            " generation, state, created_at_us, published_at_us)"
            " VALUES (?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, 'published', ?, ?)",
            (
                uuid.uuid4().hex, job_id, run_id, revision_id, artifact.kind,
                artifact.root_id, artifact.relative_path, artifact.media_type,
                artifact.size_bytes, artifact.sha256, current + 1, now, now,
            ),
        )
