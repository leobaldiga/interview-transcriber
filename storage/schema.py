"""Versioned SQLite schema and explicit, transactional initialization."""

from __future__ import annotations

import hashlib
import sqlite3
import time
from dataclasses import dataclass
from typing import TYPE_CHECKING

from .errors import (
    ERROR_CODE_SCHEMA_MIGRATION,
    ERROR_CODE_UNSUPPORTED_SCHEMA,
    StorageError,
    StorageUnavailable,
)

if TYPE_CHECKING:
    from .database import Database

_MIGRATIONS: dict[int, tuple[str, ...]] = {
    1: (
        """CREATE TABLE groups (
            id TEXT PRIMARY KEY,
            name TEXT NOT NULL UNIQUE,
            created_at_us INTEGER NOT NULL,
            updated_at_us INTEGER NOT NULL
        )""",
        """CREATE TABLE storage_roots (
            id TEXT PRIMARY KEY,
            kind TEXT NOT NULL CHECK (kind IN ('media','artifact','work','legacy')),
            label TEXT NOT NULL,
            enabled INTEGER NOT NULL DEFAULT 1 CHECK (enabled IN (0,1))
        )""",
        """CREATE TABLE recordings (
            id TEXT PRIMARY KEY,
            original_filename TEXT NOT NULL,
            root_id TEXT NOT NULL REFERENCES storage_roots(id) ON DELETE RESTRICT,
            relative_path TEXT NOT NULL,
            media_type TEXT,
            size_bytes INTEGER,
            sha256 TEXT,
            created_at_us INTEGER NOT NULL,
            state TEXT NOT NULL DEFAULT 'active'
                CHECK (state IN ('active','delete_pending')),
            UNIQUE (root_id, relative_path)
        )""",
        """CREATE TABLE jobs (
            public_id TEXT PRIMARY KEY,
            recording_id TEXT REFERENCES recordings(id) ON DELETE RESTRICT,
            group_id TEXT REFERENCES groups(id) ON DELETE RESTRICT,
            status TEXT NOT NULL CHECK (status IN (
                'queued','transcribing','diarizing','merging','building_outputs',
                'complete','failed','interrupted','canceled','cancel_requested'
            )),
            filename TEXT NOT NULL,
            language_code TEXT,
            language_probability REAL,
            num_speakers INTEGER,
            created_at_us INTEGER NOT NULL,
            completed_at_us INTEGER,
            error_code TEXT,
            error_summary TEXT,
            settings_json TEXT NOT NULL,
            settings_schema_version INTEGER NOT NULL,
            row_version INTEGER NOT NULL DEFAULT 0,
            deletion_state TEXT CHECK (
                deletion_state IS NULL OR deletion_state = 'cleanup_pending'
            ),
            current_run_id TEXT,
            current_revision_id TEXT,
            timed_revision_id TEXT,
            FOREIGN KEY (current_run_id, public_id)
                REFERENCES runs(id, job_id) DEFERRABLE INITIALLY DEFERRED,
            FOREIGN KEY (current_revision_id, public_id)
                REFERENCES transcript_revisions(id, job_id) DEFERRABLE INITIALLY DEFERRED,
            FOREIGN KEY (timed_revision_id, public_id)
                REFERENCES transcript_revisions(id, job_id) DEFERRABLE INITIALLY DEFERRED
        )""",
        "CREATE INDEX ix_jobs_created ON jobs(created_at_us, public_id)",
        "CREATE INDEX ix_jobs_group_created ON jobs(group_id, created_at_us, public_id)",
        """CREATE TABLE runs (
            id TEXT PRIMARY KEY,
            job_id TEXT NOT NULL REFERENCES jobs(public_id) ON DELETE RESTRICT,
            attempt INTEGER NOT NULL CHECK (attempt > 0),
            status TEXT NOT NULL CHECK (status IN (
                'queued','transcribing','diarizing','merging','building_outputs',
                'complete','failed','interrupted','canceled','cancel_requested'
            )),
            stage TEXT,
            worker_pid INTEGER,
            worker_stopped_at_us INTEGER,
            cancel_requested_at_us INTEGER,
            provenance TEXT NOT NULL DEFAULT 'runtime'
                CHECK (provenance IN ('runtime','legacy_import')),
            requested_settings_json TEXT,
            settings_schema_version INTEGER,
            model_snapshot_json TEXT,
            model_source TEXT,
            model_revision TEXT,
            requested_compute_json TEXT,
            observed_compute_json TEXT,
            started_at_us INTEGER,
            ended_at_us INTEGER,
            error_code TEXT,
            error_summary TEXT,
            UNIQUE (job_id, attempt),
            UNIQUE (id, job_id)
        )""",
        "CREATE UNIQUE INDEX ux_runs_one_open ON runs(job_id) WHERE ended_at_us IS NULL",
        "CREATE INDEX ix_runs_job_started ON runs(job_id, started_at_us)",
        """CREATE TABLE transcript_revisions (
            id TEXT PRIMARY KEY,
            job_id TEXT NOT NULL REFERENCES jobs(public_id) ON DELETE RESTRICT,
            run_id TEXT NOT NULL,
            parent_revision_id TEXT,
            origin TEXT NOT NULL CHECK (origin IN (
                'machine','structured_edit','text_only_manual','text_only_import',
                'legacy_unknown'
            )),
            created_at_us INTEGER NOT NULL,
            language_code TEXT,
            duration_s REAL,
            has_timing INTEGER NOT NULL CHECK (has_timing IN (0,1)),
            text_body TEXT,
            source_provenance_json TEXT,
            unknown_fields_json TEXT,
            num_speakers INTEGER,
            UNIQUE (id, job_id),
            UNIQUE (id, run_id),
            FOREIGN KEY (run_id, job_id)
                REFERENCES runs(id, job_id) ON DELETE RESTRICT DEFERRABLE INITIALLY DEFERRED,
            FOREIGN KEY (parent_revision_id, job_id)
                REFERENCES transcript_revisions(id, job_id) ON DELETE RESTRICT
                DEFERRABLE INITIALLY DEFERRED,
            CHECK (has_timing = 1 OR text_body IS NOT NULL),
            CHECK (has_timing = 0 OR text_body IS NULL)
        )""",
        """CREATE TABLE speakers (
            id TEXT PRIMARY KEY,
            revision_id TEXT NOT NULL
                REFERENCES transcript_revisions(id) ON DELETE RESTRICT,
            ordinal INTEGER NOT NULL CHECK (ordinal >= 0),
            label TEXT NOT NULL,
            UNIQUE (revision_id, label),
            UNIQUE (revision_id, ordinal),
            UNIQUE (revision_id, id)
        )""",
        """CREATE TABLE segments (
            revision_id TEXT NOT NULL
                REFERENCES transcript_revisions(id) ON DELETE RESTRICT,
            ordinal INTEGER NOT NULL CHECK (ordinal >= 0),
            start_s REAL,
            end_s REAL,
            speaker_id TEXT,
            text TEXT NOT NULL,
            word_data_json TEXT,
            PRIMARY KEY (revision_id, ordinal),
            CHECK (
                (start_s IS NULL AND end_s IS NULL) OR
                (start_s IS NOT NULL AND end_s IS NOT NULL AND end_s >= start_s)
            ),
            FOREIGN KEY (revision_id, speaker_id)
                REFERENCES speakers(revision_id, id) DEFERRABLE INITIALLY DEFERRED
        )""",
        "CREATE INDEX ix_segments_revision_start ON segments(revision_id, start_s, ordinal)",
        """CREATE TABLE artifacts (
            id TEXT PRIMARY KEY,
            job_id TEXT NOT NULL,
            run_id TEXT NOT NULL,
            revision_id TEXT,
            kind TEXT NOT NULL CHECK (kind IN (
                'audio_conversion','transcript_txt','subtitle_srt','transcript_json','other'
            )),
            root_id TEXT NOT NULL REFERENCES storage_roots(id) ON DELETE RESTRICT,
            relative_path TEXT NOT NULL,
            media_type TEXT,
            size_bytes INTEGER,
            sha256 TEXT,
            generation INTEGER NOT NULL CHECK (generation > 0),
            state TEXT NOT NULL CHECK (state IN (
                'staged','published','delete_pending','deleted','missing'
            )),
            created_at_us INTEGER NOT NULL,
            published_at_us INTEGER,
            deleted_at_us INTEGER,
            UNIQUE (root_id, relative_path),
            UNIQUE (job_id, revision_id, kind, generation),
            FOREIGN KEY (run_id, job_id)
                REFERENCES runs(id, job_id) ON DELETE RESTRICT DEFERRABLE INITIALLY DEFERRED,
            FOREIGN KEY (revision_id, run_id)
                REFERENCES transcript_revisions(id, run_id) ON DELETE RESTRICT
                DEFERRABLE INITIALLY DEFERRED,
            CHECK ((kind = 'audio_conversion') = (revision_id IS NULL))
        )""",
        "CREATE INDEX ix_artifacts_job_kind_generation ON artifacts(job_id, kind, generation)",
        "CREATE INDEX ix_artifacts_revision_kind_generation ON artifacts(revision_id, kind, generation DESC)",
        "CREATE INDEX ix_artifacts_revision_kind ON artifacts(revision_id, kind)",
        """CREATE TABLE dictionary_entries (
            id TEXT PRIMARY KEY,
            scope_kind TEXT NOT NULL CHECK (scope_kind IN ('global','group')),
            group_id TEXT REFERENCES groups(id) ON DELETE RESTRICT,
            source_key TEXT NOT NULL,
            replacement TEXT NOT NULL,
            ordinal INTEGER NOT NULL,
            created_at_us INTEGER,
            updated_at_us INTEGER,
            CHECK ((scope_kind = 'global') = (group_id IS NULL))
        )""",
        """CREATE UNIQUE INDEX ux_dict_global ON dictionary_entries(source_key)
            WHERE scope_kind = 'global'""",
        """CREATE UNIQUE INDEX ux_dict_group ON dictionary_entries(group_id, source_key)
            WHERE scope_kind = 'group'""",
        """CREATE TABLE job_events (
            id INTEGER PRIMARY KEY AUTOINCREMENT,
            job_id TEXT NOT NULL REFERENCES jobs(public_id) ON DELETE CASCADE,
            run_id TEXT,
            at_us INTEGER NOT NULL,
            kind TEXT NOT NULL,
            stage TEXT,
            message TEXT,
            details_json TEXT
        )""",
        "CREATE INDEX ix_job_events_job_time ON job_events(job_id, at_us, id)",
        """CREATE TABLE deletion_log (
            id INTEGER PRIMARY KEY AUTOINCREMENT,
            entity_kind TEXT NOT NULL CHECK (entity_kind IN ('job','recording','group')),
            entity_id TEXT NOT NULL,
            request_at_us INTEGER NOT NULL,
            completed_at_us INTEGER,
            state TEXT NOT NULL CHECK (state IN ('pending','complete','abandoned')),
            detail_json TEXT
        )""",
        """CREATE TABLE operator_confirmation (
            id INTEGER PRIMARY KEY AUTOINCREMENT,
            run_id TEXT NOT NULL REFERENCES runs(id) ON DELETE CASCADE,
            kind TEXT NOT NULL CHECK (kind IN ('worker_stopped')),
            actor TEXT NOT NULL,
            asserted_at_us INTEGER NOT NULL,
            note TEXT
        )""",
        """CREATE TABLE legacy_imports (
            id TEXT PRIMARY KEY,
            source_root_id TEXT NOT NULL
                REFERENCES storage_roots(id) ON DELETE RESTRICT,
            source_path TEXT NOT NULL,
            source_sha256 TEXT NOT NULL,
            source_kind TEXT,
            state TEXT,
            first_seen_at_us INTEGER,
            last_seen_at_us INTEGER,
            entity_refs_json TEXT,
            report_json TEXT,
            UNIQUE (source_root_id, source_path, source_sha256)
        )""",
        """CREATE TABLE import_checkpoints (
            import_id TEXT NOT NULL REFERENCES legacy_imports(id) ON DELETE CASCADE,
            cursor TEXT NOT NULL,
            status TEXT,
            updated_at_us INTEGER,
            details_json TEXT,
            PRIMARY KEY (import_id, cursor)
        )""",
    ),
}

SCHEMA_VERSION = max(_MIGRATIONS)


@dataclass(frozen=True)
class SchemaInfo:
    version: int
    journal_mode: str


def _migration_checksum(statements: tuple[str, ...]) -> str:
    return hashlib.sha256("\n".join(statements).encode("utf-8")).hexdigest()


def _preflight(conn: sqlite3.Connection) -> None:
    tables = {
        row["name"]
        for row in conn.execute(
            "SELECT name FROM sqlite_master WHERE type IN ('table','view')"
        )
        if not row["name"].startswith("sqlite_")
    }
    if "schema_migrations" not in tables:
        if tables:
            raise StorageError(
                ERROR_CODE_UNSUPPORTED_SCHEMA,
                "Database contains tables but no supported migration history",
            )
        return

    try:
        applied = {
            int(row["version"]): str(row["checksum"])
            for row in conn.execute(
                "SELECT version, checksum FROM schema_migrations ORDER BY version"
            )
        }
    except sqlite3.Error as exc:
        raise StorageError(
            ERROR_CODE_UNSUPPORTED_SCHEMA,
            f"Database migration history is malformed: {exc}",
        ) from exc
    if tables - {"schema_migrations"} and not applied:
        raise StorageError(
            ERROR_CODE_UNSUPPORTED_SCHEMA,
            "Database has schema objects without migration history",
        )
    if applied and sorted(applied) != list(range(1, max(applied) + 1)):
        raise StorageError(
            ERROR_CODE_UNSUPPORTED_SCHEMA,
            "Database migration history is not contiguous",
        )
    current = max(applied, default=0)
    if current > SCHEMA_VERSION:
        raise StorageError(
            ERROR_CODE_UNSUPPORTED_SCHEMA,
            f"Database schema version {current} is newer than supported version "
            f"{SCHEMA_VERSION}",
        )
    for version, checksum in applied.items():
        migration = _MIGRATIONS.get(version)
        if migration is None or _migration_checksum(migration) != checksum:
            raise StorageError(
                ERROR_CODE_UNSUPPORTED_SCHEMA,
                f"Migration {version} does not match this application",
            )


def initialize(database: "Database") -> SchemaInfo:
    """Create or upgrade schema atomically; reject unknown databases safely."""
    with database.connection() as conn:
        _preflight(conn)
        try:
            journal_mode = str(conn.execute("PRAGMA journal_mode = WAL").fetchone()[0]).lower()
        except sqlite3.Error as exc:
            raise StorageUnavailable(
                ERROR_CODE_SCHEMA_MIGRATION, f"Could not enable WAL: {exc}"
            ) from exc
        if journal_mode != "wal":
            raise StorageUnavailable(
                ERROR_CODE_SCHEMA_MIGRATION,
                f"SQLite did not enable the required WAL journal mode: {journal_mode}",
            )

    try:
        with database.transaction() as conn:
            tables = {
                row["name"]
                for row in conn.execute(
                    "SELECT name FROM sqlite_master WHERE type IN ('table','view')"
                )
                if not row["name"].startswith("sqlite_")
            }
            if "schema_migrations" not in tables:
                if tables:
                    raise StorageError(
                        ERROR_CODE_UNSUPPORTED_SCHEMA,
                        "Database contains tables but no supported migration history",
                    )
                conn.execute(
                    """CREATE TABLE schema_migrations (
                        version INTEGER PRIMARY KEY,
                        applied_at_us INTEGER NOT NULL,
                        checksum TEXT NOT NULL
                    )"""
                )
                applied: dict[int, str] = {}
            else:
                applied = {
                    int(row["version"]): str(row["checksum"])
                    for row in conn.execute(
                        "SELECT version, checksum FROM schema_migrations ORDER BY version"
                    )
                }

            if applied and sorted(applied) != list(range(1, max(applied) + 1)):
                raise StorageError(
                    ERROR_CODE_UNSUPPORTED_SCHEMA,
                    "Database migration history is not contiguous",
                )
            current = max(applied, default=0)
            if current > SCHEMA_VERSION:
                raise StorageError(
                    ERROR_CODE_UNSUPPORTED_SCHEMA,
                    f"Database schema version {current} is newer than supported version "
                    f"{SCHEMA_VERSION}",
                )

            for version, checksum in applied.items():
                migration = _MIGRATIONS.get(version)
                if migration is None or _migration_checksum(migration) != checksum:
                    raise StorageError(
                        ERROR_CODE_UNSUPPORTED_SCHEMA,
                        f"Migration {version} does not match this application",
                    )

            for version in range(current + 1, SCHEMA_VERSION + 1):
                statements = _MIGRATIONS.get(version)
                if statements is None:
                    raise StorageError(
                        ERROR_CODE_UNSUPPORTED_SCHEMA,
                        f"No migration is available for schema version {version}",
                    )
                try:
                    for statement in statements:
                        conn.execute(statement)
                    conn.execute(
                        "INSERT INTO schema_migrations(version, applied_at_us, checksum) "
                        "VALUES (?, ?, ?)",
                        (version, time.time_ns() // 1_000, _migration_checksum(statements)),
                    )
                except sqlite3.Error as exc:
                    raise StorageUnavailable(
                        ERROR_CODE_SCHEMA_MIGRATION,
                        f"Schema migration {version} failed: {exc}",
                    ) from exc
    except (StorageError, StorageUnavailable):
        raise
    except sqlite3.Error as exc:
        raise StorageUnavailable(
            ERROR_CODE_SCHEMA_MIGRATION, f"Schema initialization failed: {exc}"
        ) from exc

    return SchemaInfo(version=SCHEMA_VERSION, journal_mode=journal_mode)


__all__ = ["SCHEMA_VERSION", "SchemaInfo", "initialize"]
