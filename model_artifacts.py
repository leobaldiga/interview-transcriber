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
another model's tokenizer during construction. Only a snapshot that contains
``tokenizer.json`` is therefore certifiable as *network-free*, and only that
state sets ``LoadPlan.offline_guaranteed``.

A snapshot with complete weights but no ``tokenizer.json`` is still loaded from
disk (``weights-cached-tokenizer-online``): the expensive, incident-relevant
path -- resolving the requested repository revision through ``snapshot_download``
-- is skipped, and faster-whisper's own documented tokenizer fallback (a small
``openai/whisper-tiny`` fetch) is logged as a remaining online requirement. We
never copy a tokenizer from an unrelated model ourselves, never mutate the
cache, and never claim such a load is network-free. Verified against
faster-whisper 1.2.1 (``requirements/whisper-pascal.txt``), whose
``WhisperModel.__init__`` is the only supported local construction path here.
"""

from __future__ import annotations

import contextlib
import inspect
import os
import stat as stat_module
from dataclasses import dataclass
from pathlib import Path
from typing import Any, Callable, Dict, List, Mapping, Optional, Tuple

# Files the CTranslate2 loader needs inside a snapshot. tokenizer.json is
# deliberately separate: see the module docstring.
REQUIRED_SNAPSHOT_FILES: Tuple[str, ...] = ("model.bin", "config.json")
TOKENIZER_FILE = "tokenizer.json"

# huggingface_hub treats both of these as "never touch the network".
OFFLINE_ENV_VARS: Tuple[str, ...] = ("HF_HUB_OFFLINE", "TRANSFORMERS_OFFLINE")

# Resolution policies, recorded in worker/probe execution metadata so a job can
# be explained after the fact.
POLICY_LOCAL_DIRECTORY = "explicit-local-directory"
POLICY_LOCAL_DIRECTORY_ONLINE_TOKENIZER = "explicit-local-directory-tokenizer-online"
POLICY_CACHE_HIT = "cache-hit"
POLICY_CACHE_MISS_ONLINE = "cache-miss-online"
POLICY_CACHE_INCOMPLETE_ONLINE = "cache-incomplete-online"
POLICY_WEIGHTS_CACHED_TOKENIZER_ONLINE = "weights-cached-tokenizer-online"
POLICY_REVISION_UNRESOLVED_ONLINE = "revision-unresolved-online"
POLICY_CACHE_UNKNOWN_ONLINE = "cache-path-unknown-online"

# Cache/offline origins, surfaced in worker logs so a derived cache path is
# never mistaken for one the worker's own huggingface_hub confirmed.
ORIGIN_MODULE = "module"
ORIGIN_ARGUMENT = "argument"
ORIGIN_ENV = "env"
ORIGIN_FALLBACK_PROVISIONAL = "fallback-provisional"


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
    # True only when this plan's local load is certified to make no Hub call at
    # all (the snapshot contains its own tokenizer.json). The worker installs a
    # scoped offline guard for the duration of construction when this is set.
    offline_guaranteed: bool = False
    tokenizer_source: Optional[str] = None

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
            "model_offline_guaranteed": self.offline_guaranteed,
            "model_tokenizer": self.tokenizer_source,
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

    ``origin`` is ``ORIGIN_MODULE`` when the worker's
    ``huggingface_hub.constants`` supplied the path and
    ``ORIGIN_FALLBACK_PROVISIONAL`` when ``huggingface_hub`` is simply not
    installed, which is the only case where the environment fallback is used.

    A *broken* constants import (installed but failing to initialise) is not a
    cache miss and not a license to guess: it raises
    ``MODEL_CACHE_CONSTANTS_BROKEN`` so the caller reports a real diagnostic.
    """
    try:
        from huggingface_hub import constants as hub_constants  # type: ignore
    except ImportError:
        path, _ = fallback_cache_path(os.environ if env is None else env)
        return (str(path) if path else None), ORIGIN_FALLBACK_PROVISIONAL
    except Exception as exc:  # noqa: BLE001 - initialisation failure is explicit
        raise ArtifactResolutionError(
            "MODEL_CACHE_CONSTANTS_BROKEN",
            "huggingface_hub is installed but its constants module failed to "
            f"initialise ({type(exc).__name__}: {exc}); refusing to guess a "
            "cache path",
        ) from exc

    try:
        cache = hub_constants.HF_HUB_CACHE
    except Exception as exc:  # noqa: BLE001 - broken module attribute
        raise ArtifactResolutionError(
            "MODEL_CACHE_CONSTANTS_BROKEN",
            f"huggingface_hub.constants.HF_HUB_CACHE is unreadable "
            f"({type(exc).__name__}: {exc}); refusing to guess a cache path",
        ) from exc
    return (str(cache) if cache else None), ORIGIN_MODULE


def hub_offline(env: Optional[Mapping[str, str]] = None) -> Tuple[bool, str]:
    """Return ``(offline, origin)`` honouring the worker's own Hub state."""
    try:
        from huggingface_hub import constants as hub_constants  # type: ignore
    except ImportError:
        return _env_offline(os.environ if env is None else env)
    except Exception as exc:  # noqa: BLE001 - initialisation failure is explicit
        raise ArtifactResolutionError(
            "MODEL_OFFLINE_STATE_UNKNOWN",
            "huggingface_hub is installed but its constants module failed to "
            f"initialise ({type(exc).__name__}: {exc}); cannot tell whether "
            "offline mode is enabled",
        ) from exc

    try:
        return bool(hub_constants.HF_HUB_OFFLINE), ORIGIN_MODULE
    except Exception as exc:  # noqa: BLE001 - broken module attribute
        raise ArtifactResolutionError(
            "MODEL_OFFLINE_STATE_UNKNOWN",
            f"huggingface_hub.constants.HF_HUB_OFFLINE is unreadable "
            f"({type(exc).__name__}: {exc}); cannot tell whether offline mode "
            "is enabled",
        ) from exc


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
        if stat_module.S_ISREG(ref.stat().st_mode):
            commit = ref.read_text(encoding="utf-8").strip()
            if commit:
                snapshot = snapshots_dir / commit
                try:
                    if stat_module.S_ISDIR(snapshot.stat().st_mode):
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
            if stat_module.S_ISDIR(snapshot.stat().st_mode):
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
    # complete | weights_cached_tokenizer_missing | incomplete | missing | unresolved
    state: str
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
    if not stat_module.S_ISDIR(snapshots_stat.st_mode):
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

    # Weights are there but model.bin + config.json are not enough for a
    # network-free load: see the module docstring.
    if not (snapshot / TOKENIZER_FILE).is_file():
        return _Probe(
            state="weights_cached_tokenizer_missing",
            snapshot=snapshot,
            commit=commit,
            reason="tokenizer_missing",
            missing=(TOKENIZER_FILE,),
        )

    return _Probe(state="complete", snapshot=snapshot, commit=commit)


def _remedy(source: str, revision: Optional[str]) -> str:
    """Actionable next step.

    ``install.py`` takes *catalogue IDs*, never repository sources, and applies
    each entry's pinned revision itself.
    """
    pinned = f" (revision {revision})" if revision else ""
    applies = ", whose pinned revision the entry applies" if revision else ""
    cli = f"huggingface-cli download {source}" + (
        f" --revision {revision}" if revision else ""
    )
    return (
        "prefetch the catalogue entry while online: "
        "`python3 install.py --prefetch <catalogue-id>` "
        "(<catalogue-id> is an id from --list-models, not the repository source"
        + applies
        + "), or `"
        + cli
        + "`"
        + pinned
    )


def _plan_explicit_directory(
    source: str, emit: Callable[[str], None], common: Mapping[str, Any]
) -> LoadPlan:
    """Validate an operator-supplied model directory against the local rules.

    The contract is narrow: the directory must already be a usable artifact.
    We never download into it and never fall back online for a missing model
    file, so an operator path cannot bypass the local-load guarantee. A
    directory without ``tokenizer.json`` is still passed through (that has been
    the documented behaviour for converted models), but it is labelled as
    requiring an online tokenizer fetch and never marked offline-guaranteed.
    """
    resolved = os.path.abspath(source)
    snapshot = Path(resolved)
    try:
        present, reason, missing = check_snapshot(snapshot)
    except OSError as exc:
        raise ArtifactResolutionError(
            "MODEL_LOCAL_DIRECTORY_UNREADABLE",
            f"cannot inspect explicit model directory {resolved}: "
            f"{type(exc).__name__}: {exc}",
        ) from exc
    if not present:
        raise ArtifactResolutionError(
            "MODEL_LOCAL_DIRECTORY_INCOMPLETE",
            f"explicit model directory {resolved} is not loadable "
            f"({reason}: missing {', '.join(missing) or 'unknown'}); no online "
            "fallback is attempted for an operator-supplied directory",
        )

    plan_kwargs = dict(common)
    plan_kwargs["revision"] = None

    if not (snapshot / TOKENIZER_FILE).is_file():
        detail = (
            f"explicit model directory {resolved} has CTranslate2 weights but no "
            f"{TOKENIZER_FILE}; faster-whisper will fetch the "
            "openai/whisper-tiny tokenizer online for this load"
        )
        if common.get("offline"):
            raise ArtifactResolutionError(
                "MODEL_TOKENIZER_MISSING_OFFLINE",
                detail + f"; offline mode is enabled ({common.get('offline_origin')}) "
                "and the directory must contain its own tokenizer.json for a "
                "network-free load",
            )
        emit(f"resolution: explicit local model directory {resolved} (no Hub model resolution)")
        emit(f"resolution: {detail}")
        return LoadPlan(
            mode="local",
            policy=POLICY_LOCAL_DIRECTORY_ONLINE_TOKENIZER,
            local_dir=resolved,
            detail=detail,
            offline_guaranteed=False,
            tokenizer_source="openai/whisper-tiny (online fallback)",
            **plan_kwargs,
        )

    emit(f"resolution: explicit local model directory {resolved} (self-contained, no Hub access)")
    return LoadPlan(
        mode="local",
        policy=POLICY_LOCAL_DIRECTORY,
        local_dir=resolved,
        detail="operator-supplied model directory; no Hub resolution",
        offline_guaranteed=True,
        tokenizer_source="snapshot",
        **plan_kwargs,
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

    Returns a plan whose ``mode`` is ``"local"`` (a complete cached snapshot or
    an operator-supplied directory was found; hand ``local_dir`` to
    ``WhisperModel`` and skip repository resolution) or ``"hub"`` (let
    faster-whisper resolve/download normally).

    ``plan.offline_guaranteed`` is true only when the local artifact contains
    its own tokenizer, i.e. when the load is certified to make no Hub call.

    Raises :class:`ArtifactResolutionError` -- never silently -- when the cache
    cannot be read, the cache path/offline state is unknown, or artifacts are
    missing and offline mode forbids networking.
    """
    emit = log or (lambda message: None)
    source = str(source or "").strip()
    if not source:
        raise ArtifactResolutionError("MODEL_SOURCE_EMPTY", "no model source was provided")

    revision = (str(revision).strip() or None) if revision else None

    if cache_dir:
        cache_path, cache_origin = str(cache_dir), ORIGIN_ARGUMENT
    else:
        cache_path, cache_origin = hub_cache_dir(env)

    if offline is None:
        is_offline, offline_origin = hub_offline(env)
    else:
        is_offline, offline_origin = bool(offline), ORIGIN_ARGUMENT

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

    # An explicit directory is already a resolved artifact. It gets the same
    # no-network validation as a cache hit, so it cannot bypass the guarantee.
    if os.path.isdir(source):
        return _plan_explicit_directory(source, emit, common)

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
            "resolution: cache hit commit=%s path=%s (self-contained, no Hub access)"
            % (probe.commit, probe.snapshot)
        )
        return LoadPlan(
            mode="local",
            policy=POLICY_CACHE_HIT,
            local_dir=str(probe.snapshot),
            commit=probe.commit,
            detail=f"complete cached snapshot {probe.commit}",
            offline_guaranteed=True,
            tokenizer_source="snapshot",
            **common,
        )

    details = {
        "missing": "no cached snapshot for the requested repository/revision",
        "incomplete": "cached snapshot is incomplete (%s)%s"
        % (
            ", ".join(probe.missing) or probe.reason or "unknown",
            f" [{probe.reason}]" if probe.reason else "",
        ),
        "weights_cached_tokenizer_missing": (
            "CTranslate2 weights are cached at commit %s (%s) but the snapshot "
            "has no %s, so a network-free load cannot be certified"
            % (probe.commit, probe.snapshot, TOKENIZER_FILE)
        ),
        "unresolved": "the requested revision does not resolve to a cached snapshot",
    }
    detail = details.get(probe.state, "cached snapshot is unusable")

    if is_offline:
        codes = {
            "weights_cached_tokenizer_missing": "MODEL_TOKENIZER_MISSING_OFFLINE",
            "unresolved": "MODEL_REVISION_UNRESOLVED_OFFLINE",
        }
        code = codes.get(probe.state, "MODEL_CACHE_MISS_OFFLINE")
        raise ArtifactResolutionError(
            code,
            f"{detail}; offline mode is enabled ({offline_origin}) so nothing is "
            "downloaded and no other model's tokenizer is borrowed. "
            + _remedy(source, revision),
        )

    if probe.state == "weights_cached_tokenizer_missing":
        # Distinct from "needs downloading": the weights are on disk, so the
        # repository-resolution round-trip (the storm1 blocker) is skipped.
        # faster-whisper's own documented fallback fetches the whisper-tiny
        # tokenizer, which is a smaller, separate online requirement.
        emit(
            "resolution: weights cached at %s, tokenizer unavailable locally; "
            "loading from the cached snapshot and letting faster-whisper fetch "
            "the openai/whisper-tiny tokenizer online (no repository resolution)"
            % (probe.commit,)
        )
        return LoadPlan(
            mode="local",
            policy=POLICY_WEIGHTS_CACHED_TOKENIZER_ONLINE,
            local_dir=str(probe.snapshot),
            commit=probe.commit,
            detail=detail,
            offline_guaranteed=False,
            tokenizer_source="openai/whisper-tiny (online fallback)",
            **common,
        )

    policies = {
        "missing": POLICY_CACHE_MISS_ONLINE,
        "incomplete": POLICY_CACHE_INCOMPLETE_ONLINE,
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


# --- local-load guarantee / single construction path ------------------------


def verify_snapshot_artifacts(plan: LoadPlan) -> None:
    """Re-check the selected local artifact immediately before construction.

    The planner and the constructor are separated by real work (VAD setup,
    device checks). Re-verifying closes most of that window and gives a precise
    diagnostic; the scoped offline guard in
    :func:`construct_whisper_model` covers the remaining race.
    """
    if not plan.is_local or not plan.local_dir:
        return
    required: Tuple[str, ...] = REQUIRED_SNAPSHOT_FILES
    if plan.offline_guaranteed:
        required = required + (TOKENIZER_FILE,)
    snapshot = Path(plan.local_dir)
    try:
        present, reason, missing = check_snapshot(snapshot, required)
    except OSError as exc:
        raise ArtifactResolutionError(
            "MODEL_ARTIFACT_UNREADABLE",
            f"cannot inspect selected snapshot {snapshot}: {type(exc).__name__}: {exc}",
        ) from exc
    if present:
        return
    raise ArtifactResolutionError(
        "MODEL_ARTIFACT_CHANGED_DURING_LOAD",
        f"selected snapshot {snapshot} changed after resolution "
        f"({reason}: missing {', '.join(missing) or 'unknown'}); refusing to "
        "fall back online for a load that was planned from local artifacts",
    )


@contextlib.contextmanager
def local_only_hub_guard() -> Any:
    """Force huggingface_hub offline for a certified local construction only.

    Scoped and fully restored: this is not a service-wide offline mode, and it
    is installed only when the selected snapshot contains its own tokenizer.
    It exists so that an asset disappearing between planning and construction
    fails fast instead of silently taking faster-whisper's tokenizer fallback
    over the network (``local_files_only=True`` does not control that fallback
    in faster-whisper 1.2.1: the tokenizer branch is taken after the model path
    is resolved).
    """
    saved_env: Dict[str, Optional[str]] = {}
    for name in OFFLINE_ENV_VARS:
        saved_env[name] = os.environ.get(name)
        os.environ[name] = "1"

    hub_constants = None
    saved_constant: Dict[str, Any] = {}
    try:
        from huggingface_hub import constants as hub_constants  # type: ignore
    except Exception:  # noqa: BLE001 - guard degrades to the env vars
        hub_constants = None
    if hub_constants is not None:
        try:
            saved_constant["HF_HUB_OFFLINE"] = hub_constants.HF_HUB_OFFLINE
            hub_constants.HF_HUB_OFFLINE = True
        except Exception:  # noqa: BLE001 - read-only module attribute
            saved_constant.clear()
    try:
        yield
    finally:
        for name, value in saved_env.items():
            if value is None:
                os.environ.pop(name, None)
            else:
                os.environ[name] = value
        if hub_constants is not None:
            for name, value in saved_constant.items():
                try:
                    setattr(hub_constants, name, value)
                except Exception:  # noqa: BLE001
                    pass


# Exception names that huggingface_hub raises when a local-only lookup has no
# matching cached file. Kept as names so nothing heavyweight is imported here.
_LOCAL_ONLY_ERROR_NAMES = frozenset(
    {"LocalEntryNotFoundError", "LocalTokenNotFoundError", "OfflineModeIsEnabled"}
)


def is_local_only_violation(exc: BaseException) -> bool:
    """True when ``exc`` is a Hub "no local copy" / offline error."""
    return any(cls.__name__ in _LOCAL_ONLY_ERROR_NAMES for cls in type(exc).__mro__)


def construct_whisper_model(
    whisper_model_cls: Any,
    plan: LoadPlan,
    *,
    device: str,
    compute_type: str,
    log: Optional[Callable[[str], None]] = None,
) -> Any:
    """The single ``WhisperModel`` construction path (worker and probe).

    Artifacts are re-verified, then the model is constructed from
    ``plan.load_target()``. Construction errors propagate untouched: CUDA OOM,
    unsupported precision and invalid config are not download triggers and are
    never retried online. The only translation is a Hub local-entry failure
    under the offline guard, which becomes a precise artifact diagnostic.
    """
    emit = log or (lambda message: None)
    verify_snapshot_artifacts(plan)

    kwargs: Dict[str, Any] = {}
    if plan.mode == "hub" and plan.revision:
        if "revision" not in inspect.signature(whisper_model_cls.__init__).parameters:
            raise ArtifactResolutionError(
                "MODEL_REVISION_UNSUPPORTED",
                f"pinned model revision {plan.revision!r} requires a faster-whisper "
                "that accepts a 'revision' argument",
            )
        kwargs["revision"] = plan.revision

    if plan.is_local and not plan.offline_guaranteed:
        emit(
            "resolution: loading %s from %s; %s (policy %s)"
            % (plan.source, plan.local_dir, plan.tokenizer_source, plan.policy)
        )

    guard = local_only_hub_guard() if plan.offline_guaranteed else contextlib.nullcontext()
    try:
        with guard:
            return whisper_model_cls(
                plan.load_target(), device=device, compute_type=compute_type, **kwargs
            )
    except Exception as exc:
        if plan.offline_guaranteed and is_local_only_violation(exc):
            raise ArtifactResolutionError(
                "MODEL_ARTIFACT_CHANGED_DURING_LOAD",
                f"snapshot {plan.local_dir} lost a required asset between "
                f"resolution and construction; the offline guard blocked a Hub "
                f"fetch instead ({type(exc).__name__}: {exc}). Re-run the job so "
                "the cache is re-resolved.",
            ) from exc
        raise
