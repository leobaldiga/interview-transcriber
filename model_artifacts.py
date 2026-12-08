"""Local Whisper model-artifact resolution shared by inventory and the worker.

Why this module exists
----------------------
Production loading used to hand the catalogue ``source`` straight to
``faster_whisper.WhisperModel``. For a *repository id* that constructor calls
``faster_whisper.utils.download_model`` -> ``huggingface_hub.snapshot_download``
even when the snapshot is already on disk, because resolving the requested
revision starts with an HTTP ``HfApi.repo_info`` round-trip. A fully cached
model therefore still waited on the network: the worker parked in
``socket.create_connection`` inside ``snapshot_download`` before any
CTranslate2 loading happened.

This module answers one question, offline and without importing
faster-whisper, ctranslate2, or torch:

    "Which local snapshot directory should be handed to WhisperModel, if any?"

It is import-safe from catalogue/inventory code (stdlib only at import time).
The worker-side cache lookup imports the *worker's own*
``huggingface_hub.constants`` lazily, so the cache location and offline flag
always come from the interpreter that will actually load the model. No second
implementation of cache precedence is introduced: when ``huggingface_hub`` is
importable its ``HF_HUB_CACHE`` is authoritative, and the documented
environment fallback is only used (and labelled) when it is not.

Artifact completeness
---------------------
``model.bin`` + ``config.json`` are what CTranslate2 needs, which is why
inventory treats them as *presence*. They are not proof of offline usability:
faster-whisper 1.2.1 (``faster_whisper/transcribe.py``, ``WhisperModel.__init__``)
does

    tokenizer_file = os.path.join(model_path, "tokenizer.json")
    if os.path.isfile(tokenizer_file):
        self.hf_tokenizer = tokenizers.Tokenizer.from_file(tokenizer_file)
    else:
        self.hf_tokenizer = tokenizers.Tokenizer.from_pretrained(
            "openai/whisper-tiny" + ("" if self.model.is_multilingual else ".en")
        )

so a snapshot without ``tokenizer.json`` triggers a *separate* Hub fetch of
another model's tokenizer during construction. Handing such a directory to
WhisperModel as a "cache hit" would hide a network dependency, so the
cache-first path requires ``tokenizer.json`` and otherwise says so explicitly
(see ``TOKENIZER_FILE`` handling in :func:`plan_model_load`). We never copy a
tokenizer from an unrelated model ourselves and never mutate the cache.
"""

from __future__ import annotations

import os
from dataclasses import dataclass
from pathlib import Path
from typing import Any, Callable, Dict, Mapping, Optional, Tuple

# Files the CTranslate2 loader needs inside a snapshot. tokenizer.json is
# deliberately separate: see the module docstring.
REQUIRED_SNAPSHOT_FILES: Tuple[str, ...] = ("model.bin", "config.json")
TOKENIZER_FILE = "tokenizer.json"

# huggingface_hub treats both of these as "never touch the network".
OFFLINE_ENV_VARS: Tuple[str, ...] = ("HF_HUB_OFFLINE", "TRANSFORMERS_OFFLINE")

# Resolution policies, recorded in worker/probe execution metadata so a job can
# be explained after the fact.
POLICY_LOCAL_DIRECTORY = "explicit-local-directory"
POLICY_CACHE_HIT = "cache-hit"
POLICY_CACHE_MISS_ONLINE = "cache-miss-online"
POLICY_CACHE_INCOMPLETE_ONLINE = "cache-incomplete-online"
POLICY_TOKENIZER_MISSING_ONLINE = "cache-tokenizer-missing-online"
POLICY_REVISION_UNRESOLVED_ONLINE = "revision-unresolved-online"
POLICY_CACHE_UNKNOWN_ONLINE = "cache-path-unknown-online"


class ArtifactResolutionError(RuntimeError):
    """A resolver failure with a stable machine-readable ``code``.

    ``str(err)`` is ``"<CODE>: <message>"`` so the worker's existing error
    handler (which takes the leading upper-case token as the job error code)
    reports something actionable instead of a generic traceback.
    """

    def __init__(self, code: str, message: str):
        super().__init__(f"{code}: {message}")
        self.code = code
        self.message = message


@dataclass(frozen=True)
class LoadPlan:
    """How one model load should obtain its artifacts.

    ``source`` is the canonical catalogue identity and is never replaced by a
    path; ``local_dir`` is the resolved artifact location and is only set for
    ``mode == "local"``. Keeping the two apart is what stops "which model" from
    drifting into "which directory happened to be on disk".
    """

    mode: str  # "local" | "hub"
    source: str
    revision: Optional[str]
    policy: str
    cache_dir: Optional[str] = None
    cache_origin: str = "unknown"
    offline: bool = False
    offline_origin: str = "unknown"
    local_dir: Optional[str] = None
    commit: Optional[str] = None
    detail: str = ""

    @property
    def is_local(self) -> bool:
        return self.mode == "local"

    def load_target(self) -> str:
        """The first argument to hand to ``WhisperModel``."""
        return self.local_dir if self.is_local else self.source

    def as_metadata(self) -> Dict[str, Any]:
        """Execution-metadata fragment (canonical identity kept separate)."""
        return {
            "model_source": self.source,
            "model_revision": self.revision,
            "model_resolution": self.policy,
            "model_artifact": "cache" if self.is_local else "hub",
            "model_artifact_path": self.local_dir,
            "model_commit": self.commit,
        }


# --- cache location / offline flag (worker-side truth) -----------------------


def fallback_cache_path(
    env: Mapping[str, str],
) -> Tuple[Optional[str], Optional[Dict[str, str]]]:
    """Provisional HF cache path derived from the worker environment.

    Mirrors huggingface_hub's documented precedence (``HF_HUB_CACHE`` -> legacy
    ``HUGGINGFACE_HUB_CACHE`` -> ``$HF_HOME/hub`` -> XDG default ->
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


def _env_offline(env: Mapping[str, str]) -> Tuple[bool, str]:
    for name in OFFLINE_ENV_VARS:
        value = env.get(name)
        if value is not None and str(value).strip().lower() in ("1", "true", "yes", "on"):
            return True, f"env:{name}"
    return False, "env"


def hub_cache_dir(env: Optional[Mapping[str, str]] = None) -> Tuple[Optional[str], str]:
    """Return ``(cache_dir, origin)`` for the *current* process.

    ``origin`` is ``"module"`` when the worker's ``huggingface_hub.constants``
    supplied the path and ``"fallback"`` when it is derived from the
    environment.
    """
    try:
        from huggingface_hub.constants import HF_HUB_CACHE  # type: ignore

        if HF_HUB_CACHE:
            return str(HF_HUB_CACHE), "module"
    except ImportError:
        pass
    except Exception:  # pragma: no cover - defensive: broken constants module
        pass
    path, _ = fallback_cache_path(os.environ if env is None else env)
    return (str(path) if path else None), "fallback"


def hub_offline(env: Optional[Mapping[str, str]] = None) -> Tuple[bool, str]:
    """Return ``(offline, origin)`` honouring the worker's own Hub state."""
    try:
        from huggingface_hub.constants import HF_HUB_OFFLINE  # type: ignore

        return bool(HF_HUB_OFFLINE), "module"
    except ImportError:
        pass
    except Exception:  # pragma: no cover - defensive
        pass
    return _env_offline(os.environ if env is None else env)


# --- snapshot resolution ----------------------------------------------------


def repo_dir_name(repo_id: str) -> str:
    """The ``models--org--name`` directory huggingface_hub uses for a repo."""
    return "models--" + repo_id.replace("/", "--")


def resolve_snapshot(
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
        if ref.stat().st_size >= 0:
            commit = ref.read_text(encoding="utf-8").strip()
            if commit:
                snapshot = snapshots_dir / commit
                try:
                    if snapshot.stat().st_mode & 0o040000:
                        return snapshot, commit, None
                except FileNotFoundError:
                    pass
                return None, commit, None
    except FileNotFoundError:
        pass
    except OSError as exc:
        return None, None, {
            "code": "REVISION_UNREADABLE",
            "message": f"cannot read ref {name!r}: {type(exc).__name__}: {exc}",
        }

    # No symbolic ref. An explicit revision may itself be a commit hash that
    # exists as a snapshot directory.
    if revision:
        snapshot = snapshots_dir / name
        try:
            if snapshot.stat().st_mode & 0o040000:
                return snapshot, name, None
        except FileNotFoundError:
            pass
        except OSError as exc:
            return None, None, {
                "code": "REVISION_UNREADABLE",
                "message": f"cannot inspect snapshot {name!r}: {type(exc).__name__}: {exc}",
            }
        return None, None, {
            "code": "REVISION_UNRESOLVED",
            "message": f"revision {revision!r} does not resolve to a ref or snapshot",
        }

    # Unset revision and no usable refs/main: unknown, never an arbitrary
    # complete snapshot elsewhere in the cache.
    return None, None, {
        "code": "REVISION_UNRESOLVED",
        "message": (
            "refs/main does not identify a usable snapshot; cannot determine which "
            "revision the loader will request"
        ),
    }


def check_snapshot(
    snapshot: Path, required: Tuple[str, ...] = REQUIRED_SNAPSHOT_FILES
) -> Tuple[bool, Optional[str], Tuple[str, ...]]:
    """Return ``(present, reason, missing_files)`` for one snapshot directory.

    Raises ``PermissionError``/``OSError`` when the snapshot cannot be inspected
    at all -- that is an unknown, not a missing model.
    """
    broken = False
    missing = []
    for name in required:
        path = snapshot / name
        if path.is_symlink() and not path.exists():
            broken = True
            missing.append(name)
            continue
        if not path.exists():
            missing.append(name)
    if broken:
        return False, "broken_symlink", tuple(missing)
    if missing:
        return False, "incomplete_snapshot", tuple(missing)
    return True, None, ()


# --- the production decision ------------------------------------------------


@dataclass(frozen=True)
class _Probe:
    state: str  # complete | incomplete | missing | unresolved | tokenizer_missing
    snapshot: Optional[Path] = None
    commit: Optional[str] = None
    reason: Optional[str] = None
    missing: Tuple[str, ...] = ()


def _probe_cache(cache_path: str, source: str, revision: Optional[str]) -> _Probe:
    """Classify the requested source/revision against one cache directory.

    Raises ``PermissionError``/``OSError`` (never swallows them into "missing")
    when the cache cannot be read.
    """
    repo_dir = Path(cache_path) / repo_dir_name(source)
    snapshots_dir = repo_dir / "snapshots"

    # stat() rather than Path.exists(): the latter maps PermissionError to
    # False, which would misclassify an unreadable cache as a plain miss.
    try:
        repo_dir.stat()
    except FileNotFoundError:
        return _Probe(state="missing", reason="snapshot_missing")
    except OSError as exc:
        raise PermissionError(f"{repo_dir}: {exc}") from exc
    try:
        snapshots_stat = snapshots_dir.stat()
    except FileNotFoundError:
        return _Probe(state="missing", reason="snapshot_missing")
    except OSError as exc:
        raise PermissionError(f"{snapshots_dir}: {exc}") from exc
    if not snapshots_stat.st_mode & 0o040000:  # not a directory
        return _Probe(state="missing", reason="snapshot_missing")

    if repo_dir.is_symlink() and not repo_dir.exists():
        return _Probe(state="incomplete", reason="broken_symlink")

    snapshot, commit, resolve_error = resolve_snapshot(repo_dir, snapshots_dir, revision)
    if resolve_error is not None:
        if resolve_error["code"] == "REVISION_UNREADABLE":
            raise PermissionError(resolve_error["message"])
        return _Probe(state="unresolved", reason="revision_unresolved")
    if snapshot is None:
        return _Probe(state="missing", reason="snapshot_missing", commit=commit)

    present, reason, missing = check_snapshot(snapshot)
    if not present:
        return _Probe(state="incomplete", snapshot=snapshot, commit=commit, reason=reason, missing=missing)

    # model.bin + config.json are not enough: see the module docstring.
    if not (snapshot / TOKENIZER_FILE).is_file():
        return _Probe(state="tokenizer_missing", snapshot=snapshot, commit=commit, reason="tokenizer_missing")

    return _Probe(state="complete", snapshot=snapshot, commit=commit)


def _remedy(source: str, revision: Optional[str]) -> str:
    target = f"{source}@{revision}" if revision else source
    return (
        f"prefetch {target!r} while online (install.py --prefetch <model id>, or "
        f"`huggingface-cli download {source}`), then retry"
    )


def plan_model_load(
    source: str,
    revision: Optional[str] = None,
    *,
    cache_dir: Optional[str] = None,
    offline: Optional[bool] = None,
    log: Optional[Callable[[str], None]] = None,
    env: Optional[Mapping[str, str]] = None,
) -> LoadPlan:
    """Decide how to load ``source`` at ``revision``.

    Returns a plan whose ``mode`` is ``"local"`` (a complete, offline-usable
    snapshot was found; hand ``local_dir`` to WhisperModel and skip the Hub) or
    ``"hub"`` (let faster-whisper resolve/download normally).

    Raises :class:`ArtifactResolutionError` -- never silently -- when the cache
    cannot be read, or when artifacts are missing and offline mode forbids
    networking.
    """
    emit = log or (lambda message: None)
    source = str(source or "").strip()
    if not source:
        raise ArtifactResolutionError("MODEL_SOURCE_EMPTY", "no model source was provided")

    revision = (str(revision).strip() or None) if revision else None

    # An explicit directory is already a resolved artifact: preserve the
    # longstanding "pass a converted model directory" behaviour untouched.
    if os.path.isdir(source):
        resolved = os.path.abspath(source)
        emit(f"resolution: explicit local model directory {resolved}")
        return LoadPlan(
            mode="local",
            source=source,
            revision=None,
            policy=POLICY_LOCAL_DIRECTORY,
            local_dir=resolved,
            detail="operator-supplied model directory; no Hub resolution",
        )

    if cache_dir:
        cache_path, cache_origin = str(cache_dir), "argument"
    else:
        cache_path, cache_origin = hub_cache_dir(env)

    if offline is None:
        is_offline, offline_origin = hub_offline(env)
    else:
        is_offline, offline_origin = bool(offline), "argument"

    emit(
        "resolution: source=%s revision=%s policy=cache-first"
        % (source, revision or "main (default ref)")
    )
    emit(
        "resolution: cache=%s (origin=%s) offline=%s (origin=%s)"
        % (cache_path or "unknown", cache_origin, is_offline, offline_origin)
    )

    common = {
        "source": source,
        "revision": revision,
        "cache_dir": cache_path,
        "cache_origin": cache_origin,
        "offline": is_offline,
        "offline_origin": offline_origin,
    }

    if not cache_path:
        if is_offline:
            raise ArtifactResolutionError(
                "MODEL_CACHE_PATH_UNKNOWN_OFFLINE",
                "the model cache directory could not be resolved and offline mode "
                f"is enabled ({offline_origin}); " + _remedy(source, revision),
            )
        emit("resolution: model cache unknown; using online Hub resolution")
        return LoadPlan(
            mode="hub",
            policy=POLICY_CACHE_UNKNOWN_ONLINE,
            detail="model cache directory unknown",
            **common,
        )

    try:
        probe = _probe_cache(cache_path, source, revision)
    except (PermissionError, OSError) as exc:
        # A permission or I/O failure is an unknown cache, never a cache miss:
        # retrying online would either hang or silently load something else.
        raise ArtifactResolutionError(
            "MODEL_CACHE_UNREADABLE",
            f"cannot inspect {Path(cache_path) / repo_dir_name(source)}: "
            f"{type(exc).__name__}: {exc}",
        ) from exc

    if probe.state == "complete":
        emit(
            "resolution: cache hit commit=%s path=%s (no Hub access)"
            % (probe.commit, probe.snapshot)
        )
        return LoadPlan(
            mode="local",
            policy=POLICY_CACHE_HIT,
            local_dir=str(probe.snapshot),
            commit=probe.commit,
            detail=f"complete cached snapshot {probe.commit}",
            **common,
        )

    details = {
        "missing": "no cached snapshot for the requested repository/revision",
        "incomplete": "cached snapshot is incomplete (%s)" % (
            ", ".join(probe.missing) or probe.reason or "unknown",
        ),
        "tokenizer_missing": (
            "cached snapshot lacks %s, and faster-whisper would fetch "
            "openai/whisper-tiny's tokenizer over the network" % TOKENIZER_FILE
        ),
        "unresolved": "the requested revision does not resolve to a cached snapshot",
    }
    detail = details.get(probe.state, "cached snapshot is unusable")

    if is_offline:
        codes = {
            "tokenizer_missing": "MODEL_TOKENIZER_MISSING_OFFLINE",
            "unresolved": "MODEL_REVISION_UNRESOLVED_OFFLINE",
        }
        code = codes.get(probe.state, "MODEL_CACHE_MISS_OFFLINE")
        raise ArtifactResolutionError(
            code,
            f"{detail}; offline mode is enabled ({offline_origin}) so nothing is "
            "downloaded. " + _remedy(source, revision),
        )

    policies = {
        "missing": POLICY_CACHE_MISS_ONLINE,
        "incomplete": POLICY_CACHE_INCOMPLETE_ONLINE,
        "tokenizer_missing": POLICY_TOKENIZER_MISSING_ONLINE,
        "unresolved": POLICY_REVISION_UNRESOLVED_ONLINE,
    }
    emit(
        "resolution: %s; moving to online Hub resolution for %s@%s"
        % (detail, source, revision or "main")
    )
    return LoadPlan(
        mode="hub",
        policy=policies.get(probe.state, POLICY_CACHE_MISS_ONLINE),
        commit=probe.commit,
        detail=detail,
        **common,
    )
