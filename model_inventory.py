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
from typing import Any, Dict, List, Mapping, Optional, Tuple

from model_registry import Catalogue, ModelEntry

# Files the CTranslate2 loader needs inside a snapshot. tokenizer.json is
# deliberately excluded: some converted repos ship vocabulary files instead.
REQUIRED_SNAPSHOT_FILES: Tuple[str, ...] = ("model.bin", "config.json")

CACHE_PROBE_TIMEOUT_S = 30.0

# Runs under the worker interpreter. Reports the cache directory the worker's
# own huggingface_hub resolves, plus faster-whisper's id -> repo mapping so the
# catalogue's `source` can be checked against the installed runtime.
CACHE_PROBE_SOURCE = r"""
import json
out = {"cache": None, "origin": "module", "models": {}, "errors": []}
try:
    from huggingface_hub.constants import HF_HUB_CACHE
    out["cache"] = HF_HUB_CACHE
except ImportError as exc:
    out["origin"] = "fallback"
    out["errors"].append({"code": "HUGGINGFACE_HUB_MISSING", "message": str(exc)})
except Exception as exc:  # pragma: no cover - defensive
    out["origin"] = "error"
    out["errors"].append({"code": "CACHE_HELPER_FAILED", "message": "%s: %s" % (type(exc).__name__, exc)})
try:
    from faster_whisper.utils import _MODELS
    out["models"] = dict(_MODELS)
except Exception:
    pass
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

    Returns ``{"cache_path", "origin", "sources", "error"}`` where ``origin``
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
            "sources": {},
            "error": _err("WORKER_INTERPRETER_MISSING", f"worker interpreter not found: {py_exe}"),
        }
    except subprocess.TimeoutExpired:
        return {
            "cache_path": None,
            "origin": "error",
            "sources": {},
            "error": _err("CACHE_HELPER_TIMEOUT", f"cache helper exceeded {timeout}s"),
        }
    except OSError as exc:
        return {
            "cache_path": None,
            "origin": "error",
            "sources": {},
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
    sources = payload.get("models") if isinstance(payload.get("models"), dict) else {}
    cache_path = payload.get("cache")
    errors = payload.get("errors") if isinstance(payload.get("errors"), list) else []

    if origin == "module" and cache_path:
        return {"cache_path": str(cache_path), "origin": "module", "sources": sources, "error": None}

    if origin == "fallback":
        derived, fallback_error = fallback_cache_path(env)
        return {
            "cache_path": derived,
            "origin": "fallback",
            "sources": sources,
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
        "sources": sources,
        "error": _err("CACHE_HELPER_FAILED", detail or f"cache helper exited with code {proc.returncode}"),
    }


def _repo_dir_name(repo_id: str) -> str:
    return "models--" + repo_id.replace("/", "--")


def _default_snapshot(snapshots_dir: Path):
    """The snapshot the loader will use when no revision is pinned.

    Hugging Face writes the resolved commit hash of the default branch to
    ``refs/main``. Inspecting that snapshot keeps inventory aligned with what
    ``WhisperModel(...)`` will actually load. Returning None means the default
    revision cannot be established; the caller must report unknown rather than
    certify an arbitrary complete snapshot.
    """
    ref = snapshots_dir.parent / "refs" / "main"
    try:
        if not ref.is_file():
            return None
        commit = ref.read_text(encoding="utf-8").strip()
    except OSError:
        return None
    if not commit:
        return None
    candidate = snapshots_dir / commit
    return candidate if candidate.is_dir() else None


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
    sources: Mapping[str, str],
) -> Dict[str, Any]:
    """Inspect one catalogue entry against a resolved cache directory."""
    resolved_source = sources.get(entry.id) or entry.source
    source_origin = "worker" if entry.id in sources else "catalogue"
    result: Dict[str, Any] = {
        "resolved_source": resolved_source,
        "source_origin": source_origin,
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

    repo_dir = Path(cache_path) / _repo_dir_name(resolved_source)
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

        if entry.revision:
            candidates: List[Path] = [snapshots_dir / entry.revision]
        else:
            # The loader requests the repository's default revision when no
            # revision is pinned, so inspect the snapshot refs/main points at --
            # not an arbitrary complete snapshot elsewhere in the cache.
            default_snapshot = _default_snapshot(snapshots_dir)
            if default_snapshot is None:
                # The loader will request the repository's default revision. If the
                # cache cannot establish which commit that is, presence is unknown:
                # certifying an arbitrary complete snapshot would disagree with what
                # the loader loads, and reporting absent would fake a re-download.
                result["inventory_error"] = _err(
                    "REVISION_UNRESOLVED",
                    "refs/main does not identify a usable snapshot; cannot determine "
                    "which revision the loader will request",
                )
                return result
            candidates: List[Path] = [default_snapshot]

        if not candidates:
            result.update(present=False, reason="snapshot_missing", download_required=True)
            return result

        reasons: List[str] = []
        for candidate in candidates:
            present, reason = _check_snapshot(candidate)
            if present:
                result.update(present=True, reason=None, download_required=False)
                return result
            if reason:
                reasons.append(reason)

        reason = "broken_symlink" if "broken_symlink" in reasons else "incomplete_snapshot"
        result.update(present=False, reason=reason, download_required=True)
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
                "source_origin": "catalogue",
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

    sources = probe.get("sources") or {}
    for entry in catalogue.models:
        inventory["models"][entry.id] = inspect_entry(entry, probe.get("cache_path"), sources)
    return inventory


def download_required(inventory_entry: Mapping[str, Any]) -> Optional[bool]:
    """Tri-state: True only when the model is catalogued and demonstrably absent."""
    present = inventory_entry.get("present")
    if present is True:
        return False
    if present is False:
        return True
    return None
