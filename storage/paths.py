"""Portable storage-root and root-relative path handling."""

from __future__ import annotations

import os
import re
from collections.abc import Mapping
from pathlib import Path, PureWindowsPath

from .errors import StorageError
from .records import RootMappings

_ROOT_ID = re.compile(r"[A-Za-z][A-Za-z0-9_-]*\Z")
_WINDOWS_RESERVED_NAMES = {
    "CON", "PRN", "AUX", "NUL",
    *(f"COM{index}" for index in range(1, 10)),
    *(f"LPT{index}" for index in range(1, 10)),
}


def _storage_error(
    code: str,
    message: str,
    root_id: str | None = None,
    relative_path: str | None = None,
) -> StorageError:
    return StorageError(
        code,
        message,
        root_id=root_id,
        relative_path=relative_path,
    )


class StoragePaths:
    """Resolve portable paths against explicitly configured roots.

    Relative paths are canonical POSIX strings. Configured absolute locations
    are process-local configuration and are never included in returned paths.
    """

    def __init__(self, roots: Mapping[str, str | os.PathLike[str]]) -> None:
        configured: dict[str, Path] = {}
        for root_id, path in roots.items():
            if not isinstance(root_id, str) or not _ROOT_ID.fullmatch(root_id):
                raise _storage_error("invalid_root_id", f"Invalid storage root id: {root_id!r}")
            if not os.fspath(path):
                raise _storage_error(
                    "invalid_root", f"Storage root {root_id!r} is empty", root_id
                )
            configured[root_id] = Path(path).expanduser().resolve()
        self._roots = configured

    @property
    def roots(self) -> Mapping[str, Path]:
        return self._roots.copy()

    def root(self, root_id: str) -> Path:
        try:
            return self._roots[root_id]
        except KeyError as exc:
            raise _storage_error(
                "unknown_root", f"Storage root {root_id!r} is not configured", root_id
            ) from exc

    @staticmethod
    def validate_relative_path(relative_path: str) -> str:
        if not isinstance(relative_path, str) or not relative_path or "\x00" in relative_path:
            raise _storage_error(
                "invalid_relative_path", "A non-empty root-relative path is required",
                relative_path=relative_path if isinstance(relative_path, str) else None,
            )
        if (
            relative_path.startswith("/")
            or "\\" in relative_path
            or PureWindowsPath(relative_path).drive
            or PureWindowsPath(relative_path).is_absolute()
        ):
            raise _storage_error(
                "absolute_path", "Absolute and host-specific paths are not portable",
                relative_path=relative_path,
            )
        components = relative_path.split("/")
        if any(part == ".." for part in components):
            raise _storage_error(
                "path_escape", "Parent traversal is not allowed",
                relative_path=relative_path,
            )
        if any(
            any(character in '<>:"|?*' for character in part)
            or part.endswith((" ", "."))
            or part.split(".", 1)[0].upper() in _WINDOWS_RESERVED_NAMES
            for part in components
        ):
            raise _storage_error(
                "invalid_relative_path",
                "Path contains a component not portable to Windows",
                relative_path=relative_path,
            )
        if any(part in ("", ".") for part in components):
            raise _storage_error(
                "invalid_relative_path", "Path components must be canonical",
                relative_path=relative_path,
            )
        return "/".join(components)

    def resolve(self, root_id: str, relative_path: str) -> Path:
        """Return a path only after checking lexical and symlink containment."""
        root = self.root(root_id)
        portable = self.validate_relative_path(relative_path)
        candidate = root.joinpath(*portable.split("/"))
        try:
            resolved = candidate.resolve()
            resolved.relative_to(root)
        except (OSError, RuntimeError, ValueError) as exc:
            raise _storage_error(
                "path_escape", "Path resolves outside its configured storage root",
                root_id, portable,
            ) from exc
        # Return the lexical path so unlinking a contained symlink never
        # accidentally unlinks the symlink's target.
        return candidate

    def relative_to_root(self, root_id: str, path: str | os.PathLike[str]) -> str:
        """Convert an absolute path under a configured root to POSIX form."""
        root = self.root(root_id)
        candidate = Path(path).expanduser()
        if not candidate.is_absolute():
            raise _storage_error(
                "absolute_path", "Legacy source paths must be absolute", root_id
            )
        try:
            relative = candidate.resolve().relative_to(root).as_posix()
        except (OSError, RuntimeError, ValueError) as exc:
            raise _storage_error(
                "path_escape", "Path is outside its configured storage root", root_id
            ) from exc
        return self.validate_relative_path(relative)

    def map_legacy_path(
        self,
        path: str | os.PathLike[str],
        mappings: RootMappings | Mapping[str, str | os.PathLike[str]],
    ) -> tuple[str, str]:
        """Map an absolute legacy path using operator-supplied root mappings."""
        candidate = Path(path).expanduser()
        if not candidate.is_absolute():
            raise _storage_error("unmappable_path", "Legacy path is not absolute")
        try:
            candidate = candidate.resolve()
        except (OSError, RuntimeError) as exc:
            raise _storage_error("unmappable_path", "Legacy path cannot be resolved") from exc

        mapping_entries: dict[str, str | os.PathLike[str]] = {}
        if isinstance(mappings, RootMappings):
            mapping_entries.update({
                key: value
                for key, value in (
                    ("media", mappings.media),
                    ("artifact", mappings.artifact),
                    ("work", mappings.work),
                    ("legacy", mappings.legacy),
                )
                if value is not None
            })
            mapping_entries.update(mappings.extra)
        else:
            mapping_entries.update(mappings)

        matches: list[tuple[int, str, Path, Path]] = []
        for root_id, mapped_root in mapping_entries.items():
            root = self.root(root_id)
            source_root = Path(mapped_root).expanduser().resolve()
            if source_root != root:
                raise _storage_error(
                    "invalid_root_mapping",
                    f"Mapping for {root_id!r} does not match its configured root",
                    root_id,
                )
            try:
                relative = candidate.relative_to(source_root)
            except ValueError:
                continue
            matches.append((len(source_root.parts), root_id, source_root, relative))

        if not matches:
            raise _storage_error(
                "unmappable_path",
                "No explicit operator mapping contains the legacy path",
            )
        _, root_id, _, relative = max(matches, key=lambda match: match[0])
        relative_path = self.validate_relative_path(relative.as_posix())
        self.resolve(root_id, relative_path)
        return root_id, relative_path


def configured_storage_roots(
    *,
    environ: Mapping[str, str] | None = None,
    base_dir: str | os.PathLike[str] | None = None,
) -> dict[str, Path]:
    """Return conventional roots while preserving existing directory settings."""
    env = os.environ if environ is None else environ
    base = Path(base_dir) if base_dir is not None else Path(__file__).resolve().parents[1]
    uploads = Path(env.get("UPLOADS_DIR") or base / "uploads")
    outputs = Path(env.get("OUTPUTS_DIR") or base / "outputs")
    work = Path(env.get("WORK_DIR") or outputs / "work")
    return {"media": uploads, "artifact": outputs, "work": work}
