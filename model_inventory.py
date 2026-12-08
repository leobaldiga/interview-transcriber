"""On-disk availability of catalogued Whisper models.

Availability is decided against the cache the *production worker* would use:
the caller passes the resolved worker interpreter and the environment that
interpreter will actually receive (see ``worker_runtime.build_worker_env``).
Nothing here assumes ``.venv`` and nothing here loads a model.

Cache precedence is never reimplemented as the primary answer: a tiny helper
runs under the worker interpreter and reports
``huggingface_hub.constants.HF_HUB_CACHE``. Only when that module is absent
does a documented provisional fallback compute the same path from the worker
environment, and the result is labelled ``origin: "fallback"`` so callers can
tell a derived path from a worker-confirmed one.

A ``models--org--name`` directory alone is not a cached model: the resolved
snapshot must contain the files the loader needs (``model.bin`` and
``config.json``). Presence is not loadability -- an offline decode is the real
proof, and that is reported separately as ``verified_usable``.
"""

from __future__ import annotations

import json
import os
import subprocess
import sys
from pathlib import Path
from typing import Any, Dict, Mapping, Optional, Tuple

from model_registry import Catalogue, ModelEntry

# Files the CTranslate2 loader needs inside a snapshot. tokenizer.json is
# deliberately excluded: some converted repos ship vocabulary files instead.
REQUIRED_SNAPSHOT_FILES: Tuple[str, ...] = ("model.bin", "config.json")

CACHE_PROBE_TIMEOUT_S = 30.0

# Runs under the worker interpreter. Reports the cache directory the worker's
# own huggingface_hub resolves. It deliberately does NOT import faster-whisper:
# the catalogue's `source` is authoritative, so a private runtime mapping must
# never be consulted to decide which repository to inspect.
CACHE_PROBE_SOURCE = r"""
import json
out = {"cache": None, "origin": "module", "errors": []}
try:
    from huggingface_hub.constants import HF_HUB_CACHE
    out["cache"] = HF_HUB_CACHE
except ImportError as exc:
    out["origin"] = "fallback"
    out["errors"].append({"code": "HUGGINGFACE_HUB_MISSING", "message": str(exc)})
except Exception as exc:  # pragma: no cover - defensive
    out["origin"] = "error"
    out["errors"].append({"code": "CACHE_HELPER_FAILED", "message": "%s: %s" % (type(exc).__name__, exc)})
print(json.dumps(out))
"""


def _err(code: str, message: str) -> Dict[str, str]:
    return {"code": code, "message": message}


def fallback_cache_path(env: Mapping[str, str]) -> Tuple[Optional[str], Optional[Dict[str, str]]]:
    """Provisional HF cache path derived from the worker environment.

    Mirrors huggingface_hub's documented precedence (``HF_HUB_CACHE`` ->
    legacy ``HUGGINGFACE_HUB_CACHE`` -> ``$HF_HOME/hub`` -> XDG default ->
    ``~/.cache/huggingface/hub``). Used only when the worker's
    ``huggingface_hub`` cannot be imported; the caller labels the result
    ``origin: "fallback"``.
    """
    def _env(name: str) -> Optional[str]:
        value = env.get(name)
        if value is None:
            return None
        value = str(value).strip()
        return value or None

    direct = _env("HF_HUB_CACHE")
    if direct:
        return direct, None
    legacy = _env("HUGGINGFACE_HUB_CACHE")
    if legacy:
        return legacy, None
    hf_home = _env("HF_HOME")
    if hf_home:
        return str(Path(hf_home) / "hub"), None
    xdg = _env("XDG_CACHE_HOME")
    if xdg:
        return str(Path(xdg) / "huggingface" / "hub"), None
    home = _env("HOME") or str(Path.home())
    return str(Path(home) / ".cache" / "huggingface" / "hub"), None


def probe_worker_cache(
    py_exe: os.PathLike | str,
    env: Mapping[str, str],
    timeout: float = CACHE_PROBE_TIMEOUT_S,
) -> Dict[str, Any]:
    """Ask the worker interpreter where its HF cache lives.

    Returns ``{"cache_path", "origin", "error"}`` where ``origin``
    is ``"module"`` (worker-confirmed), ``"fallback"`` (derived because
    huggingface_hub is missing), or ``"error"``.
    """
    try:
        proc = subprocess.run(
            [str(py_exe), "-c", CACHE_PROBE_SOURCE],
            env=dict(env),
            capture_output=True,
            timeout=timeout,
            text=True,
        )
    except FileNotFoundError:
        return {
            "cache_path": None,
            "origin": "error",
            "error": _err("WORKER_INTERPRETER_MISSING", f"worker interpreter not found: {py_exe}"),
        }
    except subprocess.TimeoutExpired:
        return {
            "cache_path": None,
            "origin": "error",
            "error": _err("CACHE_HELPER_TIMEOUT", f"cache helper exceeded {timeout}s"),
        }
    except OSError as exc:
        return {
            "cache_path": None,
            "origin": "error",
            "error": _err("CACHE_HELPER_FAILED", f"{type(exc).__name__}: {exc}"),
        }

    payload: Dict[str, Any] = {}
    if proc.returncode == 0 and proc.stdout.strip():
        try:
            payload = json.loads(proc.stdout.strip().splitlines()[-1])
        except (ValueError, IndexError):
            payload = {}
    if not isinstance(payload, dict):
        payload = {}

    origin = payload.get("origin") or "error"
    cache_path = payload.get("cache")
    errors = payload.get("errors") if isinstance(payload.get("errors"), list) else []

    if origin == "module" and cache_path:
        return {"cache_path": str(cache_path), "origin": "module", "error": None}

    if origin == "fallback":
        derived, fallback_error = fallback_cache_path(env)
        return {
            "cache_path": derived,
            "origin": "fallback",
            "error": fallback_error,
        }

    # Module import failed for a non-ImportError reason, or the helper died.
    detail = ""
    if errors:
        first = errors[0]
        if isinstance(first, dict):
            detail = f"{first.get('code')}: {first.get('message')}"
    if not detail:
        stderr_lines = [ln for ln in (proc.stderr or "").strip().splitlines() if ln.strip()]
        detail = stderr_lines[-1] if stderr_lines else ""
    return {
        "cache_path": None,
        "origin": "error",
        "error": _err("CACHE_HELPER_FAILED", detail or f"cache helper exited with code {proc.returncode}"),
    }


def _repo_dir_name(repo_id: str) -> str:
    return "models--" + repo_id.replace("/", "--")


def _resolve_snapshot(
    repo_dir: Path, snapshots_dir: Path, revision: Optional[str]
) -> Tuple[Optional[Path], Optional[str], Optional[Dict[str, str]]]:
    """Resolve a catalogue ``revision`` to ``(snapshot_dir, commit, error)``.

    Handles a commit hash, a symbolic ref (``main``, a tag, or a branch such as
    ``pr/123``), and the unset case (the default ``main`` ref). A symbolic ref
    lives at ``refs/<name>`` and holds the resolved commit hash. When the
    revision cannot be resolved we return a machine-readable error and the
    caller must report presence as unknown -- certifying an arbitrary complete
    snapshot would disagree with what the loader actually requests.
    """
    name = (revision or "").strip() or "main"

    # A symbolic ref wins: refs/<name> holds the resolved commit hash.
    ref = repo_dir / "refs" / Path(*name.split("/"))
    try:
        if ref.is_file():
            commit = ref.read_text(encoding="utf-8").strip()
            if commit:
                snapshot = snapshots_dir / commit
                return (snapshot if snapshot.is_dir() else None), commit, None
    except OSError as exc:
        return None, None, _err(
            "REVISION_UNREADABLE",
            f"cannot read ref {name!r}: {type(exc).__name__}: {exc}",
        )

    # No symbolic ref. An explicit revision may itself be a commit hash that
    # exists as a snapshot directory.
    if revision:
        snapshot = snapshots_dir / name
        if snapshot.is_dir():
            return snapshot, name, None
        return None, None, _err(
            "REVISION_UNRESOLVED",
            f"revision {revision!r} does not resolve to a ref or snapshot",
        )

    # Unset revision and no usable refs/main: unknown, never an arbitrary
    # complete snapshot elsewhere in the cache.
    return None, None, _err(
        "REVISION_UNRESOLVED",
        "refs/main does not identify a usable snapshot; cannot determine which "
        "revision the loader will request",
    )


def _check_snapshot(snapshot: Path) -> Tuple[bool, Optional[str]]:
    """Return ``(present, reason)`` for one snapshot directory.

    Raises ``PermissionError``/``OSError`` when the snapshot cannot be
    inspected at all -- that is an unknown, not a missing model.
    """
    broken = False
    missing = False
    for name in REQUIRED_SNAPSHOT_FILES:
        path = snapshot / name
        if path.is_symlink() and not path.exists():
            broken = True
            continue
        if not path.exists():
            missing = True
    if broken:
        return False, "broken_symlink"
    if missing:
        return False, "incomplete_snapshot"
    return True, None


def inspect_entry(
    entry: ModelEntry,
    cache_path: Optional[str],
) -> Dict[str, Any]:
    """Inspect one catalogue entry against a resolved cache directory.

    The repository inspected is exactly ``entry.source`` -- the catalogue is
    authoritative. A runtime/branch mapping is never consulted, so inventory,
    production loading, prefetch, and the smoke probe all target the same repo.
    """
    result: Dict[str, Any] = {
        "resolved_source": entry.source,
        "resolved_commit": None,
        "present": None,
        "reason": None,
        "inventory_error": None,
        "download_required": None,
    }

    if not cache_path:
        result["inventory_error"] = _err(
            "CACHE_PATH_UNKNOWN", "the worker's model cache directory could not be resolved"
        )
        return result

    repo_dir = Path(cache_path) / _repo_dir_name(entry.source)
    snapshots_dir = repo_dir / "snapshots"

    try:
        if not repo_dir.exists():
            if repo_dir.is_symlink():
                result.update(present=False, reason="broken_symlink", download_required=True)
                return result
            result.update(present=False, reason="snapshot_missing", download_required=True)
            return result
        if not snapshots_dir.is_dir():
            result.update(present=False, reason="snapshot_missing", download_required=True)
            return result

        snapshot, commit, resolve_error = _resolve_snapshot(
            repo_dir, snapshots_dir, entry.revision
        )
        result["resolved_commit"] = commit
        if resolve_error is not None:
            # Cannot establish which snapshot the loader will request: unknown,
            # not "download required".
            result["inventory_error"] = resolve_error
            return result
        if snapshot is None:
            # The ref/commit resolved but its snapshot directory is absent:
            # demonstrably missing artifacts.
            result.update(present=False, reason="snapshot_missing", download_required=True)
            return result

        present, reason = _check_snapshot(snapshot)
        if present:
            result.update(present=True, reason=None, download_required=False)
        else:
            result.update(
                present=False, reason=reason or "incomplete_snapshot", download_required=True
            )
        return result

    except (PermissionError, OSError) as exc:
        # A permission or I/O failure means "unknown", never "download required".
        result.update(
            present=None,
            reason=None,
            download_required=None,
            inventory_error=_err(
                "CACHE_UNREADABLE",
                f"cannot inspect {repo_dir}: {type(exc).__name__}: {exc}",
            ),
        )
        return result


def inspect_catalogue(
    catalogue: Catalogue,
    py_exe: Optional[os.PathLike | str],
    env: Optional[Mapping[str, str]],
    worker_error: Optional[Dict[str, str]] = None,
) -> Dict[str, Any]:
    """Inventory every catalogued model against the worker's cache.

    ``worker_error`` short-circuits the probe when the worker interpreter
    itself could not be resolved; every entry then reports ``present: null``
    with that error, because nothing was inspected.
    """
    inventory: Dict[str, Any] = {
        "status": "ok",
        "cache_path": None,
        "cache_path_origin": None,
        "worker_python": str(py_exe) if py_exe else None,
        "inventory_error": None,
        "models": {},
    }

    if worker_error is not None or not py_exe:
        inventory["status"] = "unavailable"
        inventory["inventory_error"] = worker_error or _err(
            "WORKER_INTERPRETER_MISSING", "no Whisper worker interpreter was resolved"
        )
        for entry in catalogue.models:
            inventory["models"][entry.id] = {
                "resolved_source": entry.source,
                "resolved_commit": None,
                "present": None,
                "reason": None,
                "inventory_error": inventory["inventory_error"],
                "download_required": None,
            }
        return inventory

    probe = probe_worker_cache(py_exe, env or {})
    inventory["cache_path"] = probe.get("cache_path")
    inventory["cache_path_origin"] = probe.get("origin")
    if probe.get("error"):
        inventory["status"] = "unavailable"
        inventory["inventory_error"] = probe["error"]

    for entry in catalogue.models:
        inventory["models"][entry.id] = inspect_entry(entry, probe.get("cache_path"))
    return inventory


def download_required(inventory_entry: Mapping[str, Any]) -> Optional[bool]:
    """Tri-state: True only when the model is catalogued and demonstrably absent."""
    present = inventory_entry.get("present")
    if present is True:
        return False
    if present is False:
        return True
    return None
