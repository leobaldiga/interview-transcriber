from __future__ import annotations

import inspect
import os
import re
import sqlite3
import subprocess
import sys
import time
import types
import typing
from pathlib import Path

import dataclasses
import pytest

from storage import errors, records
from storage.database import Database
from storage.errors import StorageError, StorageUnavailable
from storage.schema import SCHEMA_VERSION


def _database(tmp_path: Path, name: str = "test.sqlite3") -> Database:
    database = Database(tmp_path / name)
    database.initialize()
    return database


def _insert_job(conn: sqlite3.Connection, public_id: str = "job-1") -> None:
    conn.execute(
        "INSERT INTO jobs(public_id,status,filename,created_at_us,settings_json,"
        "settings_schema_version) VALUES(?,?,?,?,?,?)",
        (public_id, "queued", "synthetic.wav", 1, "{}", 1),
    )


def test_initialize_is_repeatable_and_records_schema_version(tmp_path: Path) -> None:
    database = Database(tmp_path / "foundation.sqlite3")

    first = database.initialize()
    second = database.initialize()

    assert first.version == second.version == SCHEMA_VERSION
    assert first.journal_mode == second.journal_mode == "wal"
    with database.connection() as conn:
        versions = conn.execute(
            "SELECT version FROM schema_migrations ORDER BY version"
        ).fetchall()
    assert [row[0] for row in versions] == list(range(1, SCHEMA_VERSION + 1))


def test_failed_migration_rolls_back_all_schema_changes(tmp_path: Path, monkeypatch) -> None:
    from storage import schema

    path = tmp_path / "failed.sqlite3"
    monkeypatch.setattr(schema, "_MIGRATIONS", {1: (
        "CREATE TABLE should_rollback (id INTEGER PRIMARY KEY)",
        "THIS IS NOT VALID SQL",
    )})

    with pytest.raises(StorageUnavailable) as exc_info:
        Database(path).initialize()
    assert exc_info.value.code == "schema_migration_failed"

    with sqlite3.connect(path) as conn:
        tables = conn.execute(
            "SELECT name FROM sqlite_master WHERE type='table' AND name NOT LIKE 'sqlite_%'"
        ).fetchall()
    assert tables == []


def test_newer_schema_is_rejected_without_changing_database(tmp_path: Path) -> None:
    path = tmp_path / "future.sqlite3"
    with sqlite3.connect(path) as conn:
        original_journal_mode = conn.execute("PRAGMA journal_mode").fetchone()[0]
        conn.execute("CREATE TABLE preserve_me (value TEXT NOT NULL)")
        conn.execute(
            "CREATE TABLE schema_migrations ("
            "version INTEGER PRIMARY KEY, applied_at_us INTEGER NOT NULL, checksum TEXT NOT NULL)"
        )
        conn.execute(
            "INSERT INTO schema_migrations VALUES (?, 1, 'future-checksum')",
            (SCHEMA_VERSION + 1,),
        )
        conn.execute("INSERT INTO preserve_me VALUES ('unchanged')")

    with pytest.raises(StorageError) as exc_info:
        Database(path).initialize()
    assert exc_info.value.code == "unsupported_schema"
    with sqlite3.connect(path) as conn:
        assert conn.execute("PRAGMA journal_mode").fetchone()[0] == original_journal_mode
        assert conn.execute("SELECT value FROM preserve_me").fetchone() == ("unchanged",)
        assert conn.execute("SELECT version FROM schema_migrations").fetchone() == (
            SCHEMA_VERSION + 1,
        )


def test_malformed_migration_history_is_rejected_as_unsupported(tmp_path: Path) -> None:
    path = tmp_path / "malformed.sqlite3"
    with sqlite3.connect(path) as conn:
        conn.execute("CREATE TABLE schema_migrations (version INTEGER)")
        conn.execute("INSERT INTO schema_migrations VALUES (1)")

    with pytest.raises(StorageError) as exc_info:
        Database(path).initialize()
    assert exc_info.value.code == "unsupported_schema"
    with sqlite3.connect(path) as conn:
        assert conn.execute("PRAGMA journal_mode").fetchone()[0] == "delete"
        assert conn.execute("SELECT version FROM schema_migrations").fetchone() == (1,)


def test_foreign_keys_and_constraints_are_enforced_on_every_connection(
    tmp_path: Path,
) -> None:
    database = _database(tmp_path)
    for _ in range(2):
        with database.connection() as conn:
            assert conn.execute("PRAGMA foreign_keys").fetchone()[0] == 1
        with pytest.raises(StorageUnavailable):
            with database.connection() as conn:
                conn.execute(
                    "INSERT INTO recordings(id,original_filename,root_id,relative_path,"
                    "created_at_us) VALUES('r','audio.wav','missing','audio.wav',1)"
                )

    with database.transaction() as conn:
        _insert_job(conn)
    with pytest.raises(StorageUnavailable):
        with database.transaction() as conn:
            conn.execute(
                "INSERT INTO runs(id,job_id,attempt,status) "
                "VALUES('run-1','job-1',0,'queued')"
            )
    with pytest.raises(StorageUnavailable):
        with database.transaction() as conn:
            conn.execute(
                "INSERT INTO jobs(public_id,status,filename,created_at_us,settings_json,"
                "settings_schema_version) VALUES('bad','not-a-status','x',1,'{}',1)"
            )


def test_foreign_key_delete_rules_follow_the_contract(tmp_path: Path) -> None:
    database = _database(tmp_path)
    with database.transaction() as conn:
        conn.execute(
            "INSERT INTO storage_roots(id,kind,label) VALUES('root','media','Media')"
        )
        conn.execute(
            "INSERT INTO recordings(id,original_filename,root_id,relative_path,created_at_us) "
            "VALUES('recording','audio.wav','root','audio.wav',1)"
        )
        _insert_job(conn)
        conn.execute(
            "INSERT INTO job_events(job_id,at_us,kind) VALUES('job-1',1,'created')"
        )

    with pytest.raises(StorageUnavailable):
        with database.connection() as conn:
            conn.execute("DELETE FROM storage_roots WHERE id='root'")
    with database.transaction() as conn:
        conn.execute("DELETE FROM jobs WHERE public_id='job-1'")
        assert conn.execute("SELECT count(*) FROM job_events").fetchone()[0] == 0
    with database.connection() as conn:
        assert conn.execute("SELECT count(*) FROM recordings").fetchone()[0] == 1


def test_transaction_rolls_back_on_body_exception(tmp_path: Path) -> None:
    database = _database(tmp_path)
    with database.connection() as conn:
        conn.execute("CREATE TABLE tx_test (value TEXT)")

    with pytest.raises(RuntimeError, match="abort unit"):
        with database.transaction() as conn:
            conn.execute("INSERT INTO tx_test VALUES ('uncommitted')")
            raise RuntimeError("abort unit")

    with database.connection() as conn:
        assert conn.execute("SELECT count(*) FROM tx_test").fetchone()[0] == 0


def test_busy_writer_is_rejected_after_bounded_retries(tmp_path: Path) -> None:
    path = tmp_path / "locked.sqlite3"
    holder = Database(path, busy_timeout_ms=20, busy_retries=2)
    contender = Database(path, busy_timeout_ms=20, busy_retries=2)
    holder.initialize()

    with holder.transaction():
        started = time.monotonic()
        with pytest.raises(StorageUnavailable) as exc_info:
            with contender.transaction():
                pytest.fail("contending writer unexpectedly acquired the lock")
        elapsed = time.monotonic() - started

    assert exc_info.value.code == "database_locked"
    assert exc_info.value.retryable is True
    assert elapsed < 1.0


def test_unavailable_read_only_and_corrupt_databases_have_stable_codes(
    tmp_path: Path,
) -> None:
    unavailable = Database(tmp_path / "missing-parent" / "db.sqlite3")
    with pytest.raises(StorageUnavailable) as unavailable_error:
        with unavailable.connection():
            pass
    assert unavailable_error.value.code == errors.ERROR_CODE_DATABASE_UNAVAILABLE

    _database(tmp_path, "readonly.sqlite3")
    readonly_path = (tmp_path / "readonly.sqlite3").as_uri() + "?mode=ro"
    with pytest.raises(StorageUnavailable) as readonly_error:
        with Database(readonly_path, uri=True).transaction() as conn:
            conn.execute(
                "INSERT INTO schema_migrations(version,applied_at_us,checksum) "
                "VALUES(999,1,'readonly')"
            )
    assert readonly_error.value.code == errors.ERROR_CODE_DATABASE_READ_ONLY

    corrupt_path = tmp_path / "corrupt.sqlite3"
    corrupt_path.write_bytes(b"not a sqlite database")
    with pytest.raises(StorageUnavailable) as corrupt_error:
        Database(corrupt_path).initialize()
    assert corrupt_error.value.code == errors.ERROR_CODE_DATABASE_CORRUPT


def _type_shape(annotation: object) -> object:
    origin = typing.get_origin(annotation)
    if origin is not None:
        return (
            getattr(origin, "__qualname__", str(origin)),
            tuple(_type_shape(arg) for arg in typing.get_args(annotation)),
        )
    if isinstance(annotation, type):
        return annotation.__name__
    return str(annotation)


def test_storage_declarations_match_contract_and_define_each_class_once() -> None:
    docs = Path(__file__).resolve().parents[1] / "docs/sqlite/records.md"
    blocks = re.findall(r"^```python\n(.*?)^```", docs.read_text(), re.M | re.S)
    canonical = types.ModuleType("storage_canonical_record_check")
    sys.modules[canonical.__name__] = canonical
    exec(
        compile("\n\n".join(block.rstrip() + "\n" for block in blocks), str(docs), "exec"),
        canonical.__dict__,
    )
    for name in sorted(
        item
        for item, value in vars(canonical).items()
        if isinstance(value, type)
        and (dataclasses.is_dataclass(value) or issubclass(value, Exception))
    ):
        assert hasattr(records, name), name
        source = getattr(canonical, name)
        actual = getattr(records, name)
        if dataclasses.is_dataclass(source):
            source_fields = dataclasses.fields(source)
            actual_fields = dataclasses.fields(actual)
            assert [item.name for item in actual_fields] == [
                item.name for item in source_fields
            ], name
            assert [item.default for item in actual_fields] == [
                item.default for item in source_fields
            ], name
            assert [item.default_factory for item in actual_fields] == [
                item.default_factory for item in source_fields
            ], name
            assert {
                key: _type_shape(value)
                for key, value in typing.get_type_hints(actual).items()
            } == {
                key: _type_shape(value)
                for key, value in typing.get_type_hints(source).items()
            }, name
            assert list(inspect.signature(actual).parameters) == list(
                inspect.signature(source).parameters
            ), name

    for name in (
        "DomainError", "ValidationError", "NotFound", "Conflict",
        "StorageError", "StorageUnavailable",
    ):
        assert getattr(records, name) is getattr(errors, name)
    assert errors.ERROR_CODE_DATABASE_LOCKED == "database_locked"
    assert errors.ERROR_CODE_UNSUPPORTED_SCHEMA == "unsupported_schema"
    revision_id = records.allocate_revision_id()
    artifact_id = records.allocate_artifact_id()
    assert len(revision_id) == len(artifact_id) == 32
    assert revision_id != artifact_id
    definitions: dict[str, type] = {}
    for value in vars(records).values():
        if not isinstance(value, type) or value.__module__ not in {
            "storage.records", "storage.errors",
        }:
            continue
        previous = definitions.setdefault(value.__name__, value)
        assert previous is value, f"duplicate class definition: {value.__name__}"


def test_importing_storage_modules_does_not_create_a_database(tmp_path: Path) -> None:
    database_path = tmp_path / "side-effect.sqlite3"
    script = (
        "import os; from storage.database import Database; "
        "import storage.schema, storage.records, storage.errors; "
        "Database(os.environ['DB_PATH']); "
        "assert not os.path.exists(os.environ['DB_PATH'])"
    )
    env = dict(os.environ, DB_PATH=str(database_path))
    subprocess.run(
        [sys.executable, "-c", script],
        check=True,
        cwd=Path(__file__).resolve().parents[1],
        env=env,
        timeout=10,
    )
    assert not database_path.exists()
