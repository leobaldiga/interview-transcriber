from __future__ import annotations

import hashlib
import os
import subprocess
import sys
from pathlib import Path

import pytest

from storage.errors import StorageError
from storage.files import (
    ArtifactService,
    PublicationError,
    delete_named_file,
    inspect_legacy_file,
    publish_staged,
    reconcile_files,
    sha256_file,
    stage_bytes,
)
from storage.paths import StoragePaths, configured_storage_roots
from storage.records import Artifact, RootMappings


def _paths(tmp_path: Path) -> StoragePaths:
    return StoragePaths({
        "media": tmp_path / "uploads",
        "artifact": tmp_path / "outputs",
        "legacy": tmp_path / "legacy",
    })


def test_configured_roots_keep_uploads_and_outputs_compatibility(tmp_path: Path) -> None:
    roots = configured_storage_roots(
        environ={"UPLOADS_DIR": str(tmp_path / "old-uploads"),
                 "OUTPUTS_DIR": str(tmp_path / "old-outputs")},
        base_dir=tmp_path,
    )
    assert roots["media"] == tmp_path / "old-uploads"
    assert roots["artifact"] == tmp_path / "old-outputs"
    assert roots["work"] == tmp_path / "old-outputs" / "work"


def test_importing_files_and_paths_has_no_filesystem_side_effects(
    tmp_path: Path,
) -> None:
    script = "import storage.files, storage.paths"
    env = dict(os.environ, UPLOADS_DIR=str(tmp_path / "uploads"),
               OUTPUTS_DIR=str(tmp_path / "outputs"))
    subprocess.run(
        [sys.executable, "-c", script],
        check=True,
        cwd=Path(__file__).resolve().parents[1],
        env=env,
        timeout=10,
    )
    assert not (tmp_path / "uploads").exists()
    assert not (tmp_path / "outputs").exists()


def test_paths_round_trip_through_explicit_legacy_root_mapping(tmp_path: Path) -> None:
    paths = _paths(tmp_path)
    root = paths.root("legacy")
    legacy_file = root / "jobs" / "old.wav"
    legacy_file.parent.mkdir(parents=True)
    legacy_file.write_bytes(b"synthetic audio")

    root_id, relative = paths.map_legacy_path(
        legacy_file,
        RootMappings(legacy=str(root)),
    )

    assert (root_id, relative) == ("legacy", "jobs/old.wav")
    assert paths.resolve(root_id, relative) == legacy_file
    assert paths.relative_to_root(root_id, legacy_file) == relative
    assert str(tmp_path) not in relative


def test_unmapped_legacy_path_has_diagnostic(tmp_path: Path) -> None:
    paths = _paths(tmp_path)
    with pytest.raises(StorageError) as error:
        paths.map_legacy_path(tmp_path / "elsewhere" / "old.wav", {})
    assert error.value.code == "unmappable_path"


@pytest.mark.parametrize(
    ("path", "code"),
    [
        ("../outside", "path_escape"),
        ("jobs/../../outside", "path_escape"),
        ("/absolute/file", "absolute_path"),
        ("C:\\outside\\file", "absolute_path"),
        ("\\\\server\\share\\file", "absolute_path"),
        ("jobs\\outside", "absolute_path"),
        ("jobs/name:stream", "invalid_relative_path"),
        ("jobs/trailing.", "invalid_relative_path"),
        ("jobs/CON.txt", "invalid_relative_path"),
    ],
)
def test_portable_paths_reject_injection_and_traversal(
    tmp_path: Path, path: str, code: str
) -> None:
    with pytest.raises(StorageError) as error:
        _paths(tmp_path).resolve("artifact", path)
    assert error.value.code == code


def test_symlink_escape_is_rejected_when_supported(tmp_path: Path) -> None:
    paths = _paths(tmp_path)
    outside = tmp_path / "outside"
    outside.mkdir()
    root = paths.root("artifact")
    root.mkdir()
    try:
        (root / "escape").symlink_to(outside, target_is_directory=True)
    except (OSError, NotImplementedError) as error:
        pytest.skip(f"symlink creation unavailable on this platform: {error}")
    with pytest.raises(StorageError) as error:
        paths.resolve("artifact", "escape/file")
    assert error.value.code == "path_escape"


def test_staging_is_exclusive_and_fsyncs_file(tmp_path: Path, monkeypatch) -> None:
    paths = _paths(tmp_path)
    fsync_calls: list[int] = []
    real_fsync = os.fsync
    def track_fsync(descriptor: int) -> None:
        fsync_calls.append(descriptor)
        real_fsync(descriptor)

    monkeypatch.setattr(os, "fsync", track_fsync)

    staged = stage_bytes(paths, "artifact", "staging/one.tmp", b"first")

    assert staged.read_bytes() == b"first"
    assert fsync_calls
    with pytest.raises(StorageError) as error:
        stage_bytes(paths, "artifact", "staging/one.tmp", b"overwrite")
    assert error.value.code == "staging_exists"
    assert staged.read_bytes() == b"first"


def test_staging_fsync_failure_cleans_its_partial_file(
    tmp_path: Path, monkeypatch
) -> None:
    paths = _paths(tmp_path)

    def fail_fsync(_descriptor: int) -> None:
        raise OSError("synthetic fsync failure")

    monkeypatch.setattr(os, "fsync", fail_fsync)

    with pytest.raises(StorageError) as error:
        stage_bytes(paths, "artifact", "staging/failure.tmp", b"partial")

    assert error.value.code == "staging_failed"
    assert not (paths.root("artifact") / "staging" / "failure.tmp").exists()


def test_publication_is_no_clobber_and_collision_preserves_both_files(
    tmp_path: Path,
) -> None:
    paths = _paths(tmp_path)
    staged = stage_bytes(paths, "artifact", "staging/one.tmp", b"new")
    destination = paths.root("artifact") / "jobs" / "existing.txt"
    destination.parent.mkdir(parents=True)
    destination.write_bytes(b"keep")

    with pytest.raises(PublicationError) as error:
        publish_staged(paths, "artifact", "staging/one.tmp", "jobs/existing.txt")

    assert error.value.code == "destination_exists"
    assert not error.value.published
    assert staged.read_bytes() == b"new"
    assert destination.read_bytes() == b"keep"


def test_publication_failure_before_link_is_recoverable(
    tmp_path: Path, monkeypatch
) -> None:
    import storage.files as files

    paths = _paths(tmp_path)
    staged = stage_bytes(paths, "artifact", "staging/one.tmp", b"new")

    def fail_link(*_args, **_kwargs):
        raise OSError("synthetic link failure")

    monkeypatch.setattr(files.os, "link", fail_link)
    with pytest.raises(PublicationError) as error:
        publish_staged(paths, "artifact", "staging/one.tmp", "jobs/new.txt")

    assert error.value.code == "publication_failed"
    assert not error.value.published
    assert staged.read_bytes() == b"new"
    assert not (paths.root("artifact") / "jobs" / "new.txt").exists()


def test_failure_after_link_reports_published_orphan(
    tmp_path: Path, monkeypatch
) -> None:
    import storage.files as files

    paths = _paths(tmp_path)
    staged = stage_bytes(paths, "artifact", "staging/one.tmp", b"new")
    real_unlink = Path.unlink

    def fail_staging_unlink(path: Path, *args, **kwargs):
        if path == staged:
            raise OSError("synthetic staging cleanup failure")
        return real_unlink(path, *args, **kwargs)

    monkeypatch.setattr(Path, "unlink", fail_staging_unlink)
    with pytest.raises(PublicationError) as error:
        publish_staged(paths, "artifact", "staging/one.tmp", "jobs/new.txt")

    assert error.value.code == "publication_cleanup_failed"
    assert error.value.published
    assert staged.exists()
    assert (paths.root("artifact") / "jobs" / "new.txt").read_bytes() == b"new"


def test_hash_round_trip_and_prepare_commits_no_database_row(
    tmp_path: Path, monkeypatch
) -> None:
    import sqlite3

    paths = _paths(tmp_path)
    service = ArtifactService(paths)
    monkeypatch.setattr(
        sqlite3, "connect",
        lambda *_args, **_kwargs: pytest.fail("prepare must not connect to SQLite"),
    )
    data = b"synthetic transcript\n"

    prepared = service.prepare("job_1", "run_1", "revision_1", "transcript_txt", data)

    assert prepared.size_bytes == len(data)
    assert prepared.sha256 == hashlib.sha256(data).hexdigest()
    assert sha256_file(paths, prepared.root_id, prepared.relative_path) == prepared.sha256
    assert service.resolve_path(Artifact(
        id=prepared.id,
        job_id=prepared.job_id,
        run_id=prepared.run_id,
        kind=prepared.kind,
        root_id=prepared.root_id,
        relative_path=prepared.relative_path,
        generation=1,
        state="published",
        created_at_us=0,
    )).read_bytes() == data
    assert not list((paths.root("artifact") / "staging").glob("*.tmp"))


def test_audio_prepare_uses_run_path_without_revision(tmp_path: Path) -> None:
    prepared = ArtifactService(_paths(tmp_path)).prepare(
        "job_1", "run_1", None, "audio_conversion", b"synthetic wav"
    )
    assert prepared.revision_id is None
    assert prepared.relative_path.startswith("jobs/job_1/run_1/")


def test_legacy_inspection_and_reconciliation_are_report_only(
    tmp_path: Path,
) -> None:
    paths = _paths(tmp_path)
    root = paths.root("artifact")
    existing = root / "jobs" / "existing.txt"
    existing.parent.mkdir(parents=True)
    existing.write_bytes(b"preserve")
    orphan = root / "orphan.bin"
    orphan.write_bytes(b"orphan")
    existing_before = (existing.read_bytes(), existing.stat().st_mtime_ns)
    orphan_before = (orphan.read_bytes(), orphan.stat().st_mtime_ns)

    assert inspect_legacy_file(paths, "artifact", "jobs/existing.txt") == (True, 8)
    report = reconcile_files(
        paths,
        "artifact",
        ["jobs/existing.txt", "jobs/missing.txt"],
    )

    assert report.missing == ("jobs/missing.txt",)
    assert report.orphans == ("orphan.bin",)
    assert (existing.read_bytes(), existing.stat().st_mtime_ns) == existing_before
    assert (orphan.read_bytes(), orphan.stat().st_mtime_ns) == orphan_before


def test_cleanup_primitive_deletes_only_explicitly_named_path(tmp_path: Path) -> None:
    paths = _paths(tmp_path)
    root = paths.root("artifact")
    named = root / "authorized.bin"
    other = root / "unrelated.bin"
    root.mkdir()
    named.write_bytes(b"named")
    other.write_bytes(b"other")

    assert delete_named_file(paths, "artifact", "authorized.bin") is True
    assert not named.exists()
    assert other.read_bytes() == b"other"
    assert delete_named_file(paths, "artifact", "authorized.bin") is False
