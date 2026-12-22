"""Filesystem-only artifact staging, publication, inspection, and cleanup."""

from __future__ import annotations

import errno
import hashlib
import os
import re
import stat
from collections.abc import Iterable
from dataclasses import dataclass
from pathlib import Path

from .errors import StorageError
from .paths import StoragePaths
from .records import (
    Artifact,
    ArtifactKind,
    PreparedArtifact,
    allocate_artifact_id,
)

_EXTENSIONS: dict[str, tuple[str, str | None]] = {
    "audio_conversion": (".wav", "audio/wav"),
    "transcript_txt": (".txt", "text/plain; charset=utf-8"),
    "subtitle_srt": (".srt", "application/x-subrip"),
    "transcript_json": (".json", "application/json"),
    "other": (".bin", None),
}
_SAFE_IDENTIFIER = re.compile(r"[A-Za-z0-9_-]+\Z")


class PublicationError(StorageError):
    """Publication failure; ``published`` identifies an already-visible target."""

    def __init__(
        self,
        code: str,
        message: str,
        *,
        root_id: str,
        relative_path: str,
        published: bool = False,
    ) -> None:
        super().__init__(code, message, root_id=root_id, relative_path=relative_path)
        self.published = published


@dataclass(frozen=True)
class ReconciliationReport:
    root_id: str
    missing: tuple[str, ...]
    orphans: tuple[str, ...]


def _fsync_directory(directory: Path) -> None:
    if not hasattr(os, "O_DIRECTORY"):
        return
    descriptor: int | None = None
    try:
        descriptor = os.open(directory, os.O_RDONLY | os.O_DIRECTORY)
        os.fsync(descriptor)
    except OSError as exc:
        if exc.errno not in (errno.EINVAL, errno.ENOTSUP, errno.EBADF):
            raise
    finally:
        if descriptor is not None:
            os.close(descriptor)


def _ensure_parent(paths: StoragePaths, root_id: str, relative_path: str) -> Path:
    path = paths.resolve(root_id, relative_path)
    path.parent.mkdir(parents=True, exist_ok=True)
    return paths.resolve(root_id, relative_path)


def stage_bytes(paths: StoragePaths, root_id: str, relative_path: str, data: bytes) -> Path:
    """Create and durably write one staging file with exclusive creation."""
    if not isinstance(data, bytes):
        raise TypeError("artifact data must be bytes")
    path = _ensure_parent(paths, root_id, relative_path)
    flags = os.O_WRONLY | os.O_CREAT | os.O_EXCL
    if hasattr(os, "O_BINARY"):
        flags |= os.O_BINARY
    try:
        descriptor = os.open(path, flags, 0o600)
        with os.fdopen(descriptor, "wb") as stream:
            stream.write(data)
            stream.flush()
            os.fsync(stream.fileno())
        _fsync_directory(path.parent)
    except FileExistsError as exc:
        raise StorageError(
            "staging_exists", "Staging path already exists",
            root_id=root_id, relative_path=relative_path,
        ) from exc
    except OSError as exc:
        # Best-effort cleanup is limited to the staging path created by this call.
        try:
            path.unlink()
        except OSError:
            pass
        raise StorageError(
            "staging_failed", f"Could not stage artifact: {exc}",
            root_id=root_id, relative_path=relative_path,
        ) from exc
    return path


def publish_staged(
    paths: StoragePaths,
    root_id: str,
    staging_path: str,
    destination_path: str,
) -> Path:
    """Publish by same-filesystem hard-link then unlink; never replace a target.

    A destination collision leaves the destination and staging file unchanged.
    If a failure happens after the link succeeds, the raised error marks the
    destination as published; it is an unreferenced file for report-only repair.
    """
    source = paths.resolve(root_id, staging_path)
    destination = _ensure_parent(paths, root_id, destination_path)
    try:
        os.link(source, destination)
    except FileExistsError as exc:
        raise PublicationError(
            "destination_exists", "Publication destination already exists",
            root_id=root_id, relative_path=destination_path,
        ) from exc
    except OSError as exc:
        raise PublicationError(
            "publication_failed", f"Could not publish artifact: {exc}",
            root_id=root_id, relative_path=destination_path,
        ) from exc

    try:
        _fsync_directory(destination.parent)
        source.unlink()
        _fsync_directory(source.parent)
    except OSError as exc:
        raise PublicationError(
            "publication_cleanup_failed",
            f"Destination is visible but staging cleanup failed: {exc}",
            root_id=root_id,
            relative_path=destination_path,
            published=True,
        ) from exc
    return destination


def sha256_file(paths: StoragePaths, root_id: str, relative_path: str) -> str:
    path = paths.resolve(root_id, relative_path)
    digest = hashlib.sha256()
    try:
        with path.open("rb") as stream:
            for block in iter(lambda: stream.read(1024 * 1024), b""):
                digest.update(block)
    except OSError as exc:
        raise StorageError(
            "file_read_failed", f"Could not hash artifact: {exc}",
            root_id=root_id, relative_path=relative_path,
        ) from exc
    return digest.hexdigest()


def inspect_legacy_file(
    paths: StoragePaths, root_id: str, relative_path: str
) -> tuple[bool, int | None]:
    """Inspect an existing legacy file without changing or relocating it."""
    path = paths.resolve(root_id, relative_path)
    try:
        info = path.stat()
    except FileNotFoundError:
        return False, None
    except OSError as exc:
        raise StorageError(
            "file_inspection_failed", f"Could not inspect legacy file: {exc}",
            root_id=root_id, relative_path=relative_path,
        ) from exc
    if not stat.S_ISREG(info.st_mode):
        raise StorageError(
            "not_a_file", "Legacy artifact path is not a regular file",
            root_id=root_id, relative_path=relative_path,
        )
    return True, info.st_size


def reconcile_files(
    paths: StoragePaths,
    root_id: str,
    referenced_paths: Iterable[str],
) -> ReconciliationReport:
    """Report missing references and unreferenced files; never mutates the root."""
    root = paths.root(root_id)
    referenced = {paths.validate_relative_path(path) for path in referenced_paths}
    missing = tuple(sorted(
        relative for relative in referenced
        if not paths.resolve(root_id, relative).is_file()
    ))
    found: set[str] = set()
    if root.is_dir():
        for current, directories, filenames in os.walk(root, followlinks=False):
            current_path = Path(current)
            directories[:] = [
                name for name in directories
                if not (current_path / name).is_symlink()
            ]
            for filename in filenames:
                entry = current_path / filename
                relative = entry.relative_to(root).as_posix()
                # Do not follow symlink files when producing a report.
                if entry.is_symlink() or entry.is_file():
                    found.add(paths.validate_relative_path(relative))
    return ReconciliationReport(
        root_id=root_id,
        missing=missing,
        orphans=tuple(sorted(found - referenced)),
    )


def delete_named_file(paths: StoragePaths, root_id: str, relative_path: str) -> bool:
    """Unlink only the exact path named by a caller; authorization is external."""
    path = paths.resolve(root_id, relative_path)
    try:
        path.unlink()
        _fsync_directory(path.parent)
        return True
    except FileNotFoundError:
        return False
    except OSError as exc:
        raise StorageError(
            "file_delete_failed", f"Could not delete named artifact: {exc}",
            root_id=root_id, relative_path=relative_path,
        ) from exc


class ArtifactService:
    """Prepare immutable artifact bytes without opening or writing a database."""

    def __init__(self, paths: StoragePaths, *, root_id: str = "artifact") -> None:
        paths.root(root_id)
        self.paths = paths
        self.root_id = root_id

    def prepare(
        self,
        public_id: str,
        run_id: str,
        revision_id: str | None,
        kind: ArtifactKind,
        data: bytes,
        *,
        media_type: str | None = None,
    ) -> PreparedArtifact:
        if kind not in _EXTENSIONS:
            raise StorageError("invalid_artifact_kind", "Unsupported artifact kind")
        if (kind == "audio_conversion") != (revision_id is None):
            raise StorageError(
                "invalid_artifact_target",
                "revision_id must be absent only for audio_conversion",
            )
        for label, value in (("job id", public_id), ("run id", run_id)):
            self._validate_identifier(label, value)
        target_id = run_id if revision_id is None else revision_id
        self._validate_identifier("revision id", target_id)

        artifact_id = allocate_artifact_id()
        extension, default_media_type = _EXTENSIONS[kind]
        destination = (
            f"jobs/{public_id}/{target_id}/{kind}-{artifact_id}{extension}"
        )
        staging = f"staging/{artifact_id}.tmp"
        stage_bytes(self.paths, self.root_id, staging, data)
        publish_staged(self.paths, self.root_id, staging, destination)
        try:
            size = self.paths.resolve(self.root_id, destination).stat().st_size
            digest = sha256_file(self.paths, self.root_id, destination)
        except (OSError, StorageError) as exc:
            raise PublicationError(
                "published_artifact_unverified",
                f"Artifact is visible but could not be verified: {exc}",
                root_id=self.root_id,
                relative_path=destination,
                published=True,
            ) from exc
        return PreparedArtifact(
            id=artifact_id,
            kind=kind,
            job_id=public_id,
            run_id=run_id,
            revision_id=revision_id,
            root_id=self.root_id,
            relative_path=destination,
            size_bytes=size,
            sha256=digest,
            media_type=media_type if media_type is not None else default_media_type,
        )

    def resolve_path(self, artifact: Artifact) -> Path:
        return self.paths.resolve(artifact.root_id, artifact.relative_path)

    @staticmethod
    def _validate_identifier(label: str, value: str) -> None:
        if (
            not isinstance(value, str)
            or not _SAFE_IDENTIFIER.fullmatch(value)
        ):
            raise StorageError("invalid_artifact_target", f"Invalid {label}")
