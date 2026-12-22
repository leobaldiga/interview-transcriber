"""Shared domain errors and stable storage error codes."""

from __future__ import annotations

from typing import Final


ERROR_CODE_DATABASE_UNAVAILABLE: Final = "database_unavailable"
ERROR_CODE_DATABASE_LOCKED: Final = "database_locked"
ERROR_CODE_DATABASE_READ_ONLY: Final = "database_read_only"
ERROR_CODE_DATABASE_FULL: Final = "database_full"
ERROR_CODE_DATABASE_CORRUPT: Final = "database_corrupt"
ERROR_CODE_DATABASE_IO: Final = "database_io"
ERROR_CODE_UNSUPPORTED_SCHEMA: Final = "unsupported_schema"
ERROR_CODE_SCHEMA_MIGRATION: Final = "schema_migration_failed"
ERROR_CODE_WORKER_STILL_RUNNING: Final = "worker_still_running"
ERROR_CODE_WORKER_UNCONFIRMED: Final = "worker_unconfirmed"
ERROR_CODE_STALE_JOB: Final = "stale_job"
ERROR_CODE_STALE_REVISION: Final = "stale_revision"
ERROR_CODE_RUN_OPEN: Final = "run_open"
ERROR_CODE_ARTIFACT_TARGET_MISMATCH: Final = "artifact_target_mismatch"


class DomainError(Exception):
    code: str
    message: str

    def __init__(self, code: str, message: str) -> None:
        super().__init__(message)
        self.code = code
        self.message = message

    def __str__(self) -> str:
        return f"{self.code}: {self.message}"


class ValidationError(DomainError):
    field: str | None

    def __init__(self, code: str, message: str, *, field: str | None = None) -> None:
        super().__init__(code, message)
        self.field = field


class NotFound(DomainError):
    entity_kind: str | None
    entity_id: str | None

    def __init__(
        self,
        code: str,
        message: str,
        *,
        entity_kind: str | None = None,
        entity_id: str | None = None,
    ) -> None:
        super().__init__(code, message)
        self.entity_kind = entity_kind
        self.entity_id = entity_id


class Conflict(DomainError):
    current: str | int | None
    detail: tuple[str, ...]

    def __init__(
        self,
        code: str,
        message: str,
        *,
        current: str | int | None = None,
        detail: tuple[str, ...] = (),
    ) -> None:
        super().__init__(code, message)
        self.current = current
        self.detail = detail


class StorageError(DomainError):
    root_id: str | None
    relative_path: str | None

    def __init__(
        self,
        code: str,
        message: str,
        *,
        root_id: str | None = None,
        relative_path: str | None = None,
    ) -> None:
        super().__init__(code, message)
        self.root_id = root_id
        self.relative_path = relative_path


class StorageUnavailable(DomainError):
    retryable: bool

    def __init__(self, code: str, message: str, *, retryable: bool = False) -> None:
        super().__init__(code, message)
        self.retryable = retryable
