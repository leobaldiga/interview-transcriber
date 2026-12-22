"""Short-lived, thread-owned SQLite connections and transactions."""

from __future__ import annotations

import contextlib
import sqlite3
import time
from collections.abc import Iterator
from pathlib import Path
from typing import TYPE_CHECKING

from .errors import (
    ERROR_CODE_DATABASE_CORRUPT,
    ERROR_CODE_DATABASE_FULL,
    ERROR_CODE_DATABASE_IO,
    ERROR_CODE_DATABASE_LOCKED,
    ERROR_CODE_DATABASE_READ_ONLY,
    ERROR_CODE_DATABASE_UNAVAILABLE,
    StorageError,
    StorageUnavailable,
)

if TYPE_CHECKING:
    from .schema import SchemaInfo

DEFAULT_BUSY_TIMEOUT_MS = 100
DEFAULT_BUSY_RETRIES = 3
MAX_BUSY_TIMEOUT_MS = 1_000
MAX_BUSY_RETRIES = 5
_BACKOFF_SECONDS = (0.01, 0.02, 0.04)


def _is_busy(exc: sqlite3.OperationalError) -> bool:
    code = getattr(exc, "sqlite_errorcode", None)
    if code is not None:
        primary = code & 0xFF
        return primary in (sqlite3.SQLITE_BUSY, sqlite3.SQLITE_LOCKED)
    message = str(exc).lower()
    return "locked" in message or "busy" in message


def _translate_sqlite_error(exc: sqlite3.Error) -> StorageError:
    code = getattr(exc, "sqlite_errorcode", None)
    primary = code & 0xFF if code is not None else None
    message = str(exc)
    if primary == sqlite3.SQLITE_READONLY or "readonly" in message.lower():
        return StorageUnavailable(ERROR_CODE_DATABASE_READ_ONLY, message)
    if primary == sqlite3.SQLITE_FULL:
        return StorageUnavailable(ERROR_CODE_DATABASE_FULL, message)
    if primary in (sqlite3.SQLITE_CORRUPT, sqlite3.SQLITE_NOTADB):
        return StorageUnavailable(ERROR_CODE_DATABASE_CORRUPT, message)
    if primary == sqlite3.SQLITE_IOERR:
        return StorageUnavailable(ERROR_CODE_DATABASE_IO, message)
    if primary == sqlite3.SQLITE_CANTOPEN:
        return StorageUnavailable(ERROR_CODE_DATABASE_UNAVAILABLE, message)
    if isinstance(exc, sqlite3.OperationalError) and _is_busy(exc):
        return StorageUnavailable(ERROR_CODE_DATABASE_LOCKED, message, retryable=True)
    return StorageUnavailable(ERROR_CODE_DATABASE_UNAVAILABLE, message)


class Database:
    """Owns connection creation; each context opens and closes its own connection.

    Connections remain on the thread that opened them. Async callers should
    offload a complete synchronous unit of work with ``asyncio.to_thread``.
    WAL is selected explicitly by :meth:`initialize` and is supported only on a
    local filesystem with working SQLite locking/shared memory. NFS and SMB are
    unsupported. Synchronous durability is FULL on every connection.
    """

    def __init__(
        self,
        path: str | Path,
        *,
        busy_timeout_ms: int = DEFAULT_BUSY_TIMEOUT_MS,
        busy_retries: int = DEFAULT_BUSY_RETRIES,
        uri: bool = False,
    ) -> None:
        if not 0 <= busy_timeout_ms <= MAX_BUSY_TIMEOUT_MS:
            raise ValueError(f"busy timeout must be between 0 and {MAX_BUSY_TIMEOUT_MS} ms")
        if not 0 <= busy_retries <= MAX_BUSY_RETRIES:
            raise ValueError(f"busy retries must be between 0 and {MAX_BUSY_RETRIES}")
        self.path = str(path)
        self.busy_timeout_ms = busy_timeout_ms
        self.busy_retries = busy_retries
        self.uri = uri

    @contextlib.contextmanager
    def connection(self) -> Iterator[sqlite3.Connection]:
        """Yield a configured connection and always close it on context exit."""
        try:
            conn = sqlite3.connect(
                self.path,
                timeout=self.busy_timeout_ms / 1000,
                isolation_level=None,
                uri=self.uri,
            )
        except sqlite3.Error as exc:
            raise _translate_sqlite_error(exc) from exc
        try:
            conn.row_factory = sqlite3.Row
            conn.execute("PRAGMA foreign_keys = ON")
            conn.execute(f"PRAGMA busy_timeout = {self.busy_timeout_ms}")
            conn.execute("PRAGMA synchronous = FULL")
            if conn.execute("PRAGMA foreign_keys").fetchone()[0] != 1:
                raise StorageUnavailable(
                    ERROR_CODE_DATABASE_UNAVAILABLE,
                    "SQLite foreign-key enforcement could not be enabled",
                )
            yield conn
        except sqlite3.Error as exc:
            raise _translate_sqlite_error(exc) from exc
        finally:
            conn.close()

    @contextlib.contextmanager
    def transaction(self) -> Iterator[sqlite3.Connection]:
        """Open a short, explicit BEGIN IMMEDIATE unit of work.

        Contention retries are bounded. The transaction body is never retried,
        because its side effects may not be safe to repeat.
        """
        with self.connection() as conn:
            for attempt in range(self.busy_retries + 1):
                try:
                    conn.execute("BEGIN IMMEDIATE")
                    break
                except sqlite3.OperationalError as exc:
                    if not _is_busy(exc) or attempt >= self.busy_retries:
                        raise _translate_sqlite_error(exc) from exc
                    time.sleep(_BACKOFF_SECONDS[min(attempt, len(_BACKOFF_SECONDS) - 1)])
            try:
                yield conn
            except BaseException:
                if conn.in_transaction:
                    conn.rollback()
                raise
            else:
                try:
                    conn.commit()
                except sqlite3.Error as exc:
                    if conn.in_transaction:
                        conn.rollback()
                    raise _translate_sqlite_error(exc) from exc

    def initialize(self) -> "SchemaInfo":
        """Explicitly create or upgrade this database to the supported schema."""
        from .schema import initialize

        return initialize(self)


__all__ = [
    "Database",
    "DEFAULT_BUSY_RETRIES",
    "DEFAULT_BUSY_TIMEOUT_MS",
    "MAX_BUSY_RETRIES",
    "MAX_BUSY_TIMEOUT_MS",
]
