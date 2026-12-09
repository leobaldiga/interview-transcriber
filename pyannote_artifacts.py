"""Cache-first loading for the pyannote diarization pipeline.

A local pipeline YAML bypasses pyannote's Hub lookup for its config, and local
checkpoint mappings bypass nested model/metadata lookups. Cache misses retain
the original online loader; no process-wide offline flag is changed.
"""

from __future__ import annotations

import copy
import os
import stat
import sys
import tempfile
from dataclasses import dataclass
from pathlib import Path
from typing import Callable, Optional, Tuple


PIPELINE_ID = "pyannote/speaker-diarization-3.1"
PIPELINE_NAME = "pyannote.audio.pipelines.SpeakerDiarization"
MODEL_PARAMS = ("segmentation", "embedding")
SUPPORTED_PARAMS = {
    "segmentation",
    "embedding",
    "clustering",
    "embedding_batch_size",
    "embedding_exclude_overlap",
    "segmentation_batch_size",
    "segmentation_step",
    "der_variant",
}


class PyannoteArtifactError(RuntimeError):
    def __init__(self, code: str, message: str):
        super().__init__(f"{code}: {message}")
        self.code = code


@dataclass(frozen=True)
class _Dependency:
    identity: str
    revision: str
    config: Path
    checkpoint: Path


@dataclass(frozen=True)
class PyannoteLoadPlan:
    source: str
    revision: str
    cache_dir: Path
    local_config: Optional[Path]
    config: Optional[dict]
    dependencies: Tuple[_Dependency, ...]
    signatures: Tuple[Tuple[Path, tuple], ...]
    miss_reason: str = ""

    @property
    def is_local(self) -> bool:
        return self.local_config is not None


def cache_directory() -> Path:
    """Match pyannote.audio 3.3.2 Model.CACHE_DIR without importing torch."""
    value = os.getenv(
        "PYANNOTE_CACHE", os.path.expanduser("~/.cache/torch/pyannote")
    )
    return Path(os.path.expanduser(value)).resolve()


def _revision_and_repo(identity: str) -> Tuple[str, str]:
    if not isinstance(identity, str) or identity.count("@") > 1:
        raise PyannoteArtifactError(
            "PYANNOTE_PIPELINE_UNSUPPORTED",
            f"expected a Hugging Face model id in 'owner/name' form, got {identity!r}",
        )
    repo, separator, revision = identity.partition("@")
    if repo.count("/") != 1:
        raise PyannoteArtifactError(
            "PYANNOTE_PIPELINE_UNSUPPORTED",
            f"expected a Hugging Face model id in 'owner/name' form, got {identity!r}",
        )
    if not repo or (separator and not revision):
        raise PyannoteArtifactError(
            "PYANNOTE_PIPELINE_UNSUPPORTED", f"invalid model reference {identity!r}"
        )
    parts = repo.split("/")
    if any(not part or part in (".", "..") for part in parts):
        raise PyannoteArtifactError(
            "PYANNOTE_PIPELINE_UNSUPPORTED", f"invalid model reference {identity!r}"
        )
    revision = revision if separator else "main"
    revision_parts = revision.replace("\\", "/").split("/")
    if not revision or "\\" in revision or revision.startswith("/") or any(
        part in ("", ".", "..") for part in revision_parts
    ):
        raise PyannoteArtifactError(
            "PYANNOTE_PIPELINE_UNSUPPORTED", f"invalid model revision in {identity!r}"
        )
    return repo, revision


def _inside(path: Path, root: Path) -> bool:
    try:
        path.relative_to(root)
        return True
    except ValueError:
        return False


def _snapshot(cache_dir: Path, repo: str, revision: str) -> Optional[Path]:
    root = cache_dir / f"models--{repo.replace('/', '--')}"
    try:
        resolved_root = root.resolve(strict=True)
    except FileNotFoundError:
        return None
    except OSError as exc:
        raise PyannoteArtifactError(
            "PYANNOTE_ARTIFACT_UNREADABLE",
            f"cannot inspect cache directory {root}: {exc}",
        ) from exc
    if not resolved_root.is_dir() or not _inside(resolved_root, cache_dir):
        return None

    ref = root / "refs" / Path(*revision.split("/"))
    try:
        resolved_ref = ref.resolve(strict=True)
        if resolved_ref.is_dir():
            candidate = resolved_ref
        elif resolved_ref.is_file():
            commit = resolved_ref.read_text(encoding="utf-8").strip()
            if len(commit) != 40 or any(char not in "0123456789abcdef" for char in commit):
                raise PyannoteArtifactError(
                    "PYANNOTE_ARTIFACT_INVALID",
                    f"cached revision pointer is invalid: {resolved_ref}",
                )
            candidate = (root / "snapshots" / commit).resolve(strict=True)
        else:
            candidate = None
    except FileNotFoundError:
        candidate = None
    except OSError as exc:
        raise PyannoteArtifactError(
            "PYANNOTE_ARTIFACT_UNREADABLE",
            f"cannot resolve cached revision {repo}@{revision}: {exc}",
        ) from exc

    if candidate is not None:
        if not _inside(candidate, cache_dir):
            raise PyannoteArtifactError(
                "PYANNOTE_ARTIFACT_INVALID",
                f"cached revision {repo}@{revision} resolves outside {cache_dir}",
            )
        if candidate.is_dir():
            return candidate

    # A commit hash can address a snapshot without a refs/<revision> entry.
    if len(revision) == 40 and all(c in "0123456789abcdef" for c in revision):
        try:
            candidate = (root / "snapshots" / revision).resolve(strict=True)
        except FileNotFoundError:
            return None
        except OSError as exc:
            raise PyannoteArtifactError(
                "PYANNOTE_ARTIFACT_UNREADABLE",
                f"cannot inspect cached snapshot {repo}@{revision}: {exc}",
            ) from exc
        if candidate.is_dir() and _inside(candidate, cache_dir):
            return candidate

    return None


def _read_yaml(path: Path, label: str) -> dict:
    try:
        import yaml

        with path.open("r", encoding="utf-8") as stream:
            data = yaml.safe_load(stream)
    except Exception as exc:
        raise PyannoteArtifactError(
            "PYANNOTE_ARTIFACT_INVALID",
            f"cannot read {label} {path}: {type(exc).__name__}: {exc}",
        ) from exc
    if not isinstance(data, dict):
        raise PyannoteArtifactError(
            "PYANNOTE_ARTIFACT_INVALID", f"{label} {path} must contain a YAML mapping"
        )
    return data


def _signature(path: Path) -> tuple:
    try:
        stat = path.stat()
        if not path.is_file():
            raise OSError("not a regular file")
        with path.open("rb") as stream:
            stream.read(1)
    except OSError as exc:
        raise PyannoteArtifactError(
            "PYANNOTE_ARTIFACT_UNREADABLE", f"cannot read required artifact {path}: {exc}"
        ) from exc
    return (
        stat.st_dev,
        stat.st_ino,
        stat.st_size,
        stat.st_mtime_ns,
        stat.st_ctime_ns,
    )


def _missing(path: Path) -> bool:
    try:
        info = path.stat()
    except FileNotFoundError:
        return True
    except OSError as exc:
        raise PyannoteArtifactError(
            "PYANNOTE_ARTIFACT_UNREADABLE",
            f"cannot inspect required artifact {path}: {exc}",
        ) from exc
    if not stat.S_ISREG(info.st_mode):
        raise PyannoteArtifactError(
            "PYANNOTE_ARTIFACT_INVALID", f"required artifact is not a regular file: {path}"
        )
    return False


def _offline() -> bool:
    for name in ("HF_HUB_OFFLINE", "TRANSFORMERS_OFFLINE"):
        if os.getenv(name, "").strip().lower() in ("1", "true", "yes", "on"):
            return True
    try:
        from huggingface_hub import constants
    except ImportError:
        return False
    except Exception as exc:
        raise PyannoteArtifactError(
            "PYANNOTE_OFFLINE_STATE_UNKNOWN",
            f"cannot inspect Hugging Face offline mode: {type(exc).__name__}: {exc}",
        ) from exc
    try:
        return bool(constants.HF_HUB_OFFLINE)
    except Exception as exc:
        raise PyannoteArtifactError(
            "PYANNOTE_OFFLINE_STATE_UNKNOWN",
            f"cannot inspect Hugging Face offline mode: {type(exc).__name__}: {exc}",
        ) from exc


def _cache_miss(
    source: str, revision: str, cache_dir: Path, reason: str
) -> PyannoteLoadPlan:
    if _offline():
        raise PyannoteArtifactError(
            "PYANNOTE_CACHE_MISS_OFFLINE",
            f"{source}@{revision} is not completely cached under {cache_dir}: {reason}",
        )
    return PyannoteLoadPlan(
        source=source,
        revision=revision,
        cache_dir=cache_dir,
        local_config=None,
        config=None,
        dependencies=(),
        signatures=(),
        miss_reason=reason,
    )


def plan_pyannote_pipeline(
    source: str = PIPELINE_ID, *, cache_dir: Optional[Path] = None
) -> PyannoteLoadPlan:
    """Plan a local load only when the pipeline and both nested models exist."""
    repo, revision = _revision_and_repo(source)
    cache_dir = Path(cache_dir).resolve() if cache_dir is not None else cache_directory()
    pipeline_dir = _snapshot(cache_dir, repo, revision)
    if pipeline_dir is None:
        return _cache_miss(source, revision, cache_dir, "pipeline snapshot is absent")

    config_path = pipeline_dir / "config.yaml"
    if _missing(config_path):
        return _cache_miss(source, revision, cache_dir, "pipeline config.yaml is absent")
    resolved_pipeline_config = config_path.resolve()
    if not _inside(resolved_pipeline_config, cache_dir):
        raise PyannoteArtifactError(
            "PYANNOTE_ARTIFACT_INVALID",
            "cached pipeline configuration resolves outside the pyannote cache",
        )
    config = _read_yaml(resolved_pipeline_config, "pipeline configuration")
    pipeline = config.get("pipeline")
    if not isinstance(pipeline, dict) or pipeline.get("name") != PIPELINE_NAME:
        raise PyannoteArtifactError(
            "PYANNOTE_PIPELINE_UNSUPPORTED",
            f"cached pipeline must use {PIPELINE_NAME!r}",
        )
    params = pipeline.get("params")
    if not isinstance(params, dict) or not set(MODEL_PARAMS).issubset(params):
        raise PyannoteArtifactError(
            "PYANNOTE_PIPELINE_UNSUPPORTED",
            "cached pipeline must declare string segmentation and embedding model ids",
        )
    unknown_params = set(params) - SUPPORTED_PARAMS
    if unknown_params:
        raise PyannoteArtifactError(
            "PYANNOTE_PIPELINE_UNSUPPORTED",
            f"unrecognized pipeline parameters may require additional artifacts: "
            f"{sorted(map(str, unknown_params))}",
        )

    dependencies = []
    for key in MODEL_PARAMS:
        identity = params[key]
        if not isinstance(identity, str):
            raise PyannoteArtifactError(
                "PYANNOTE_PIPELINE_UNSUPPORTED",
                f"pipeline {key} must be a Hugging Face model id string",
            )
        lowered_identity = identity.lower()
        if "pyannote" not in lowered_identity and any(
            backend in lowered_identity
            for backend in ("speechbrain", "nvidia", "wespeaker")
        ):
            raise PyannoteArtifactError(
                "PYANNOTE_PIPELINE_UNSUPPORTED",
                f"{key} dependency {identity!r} selects a non-pyannote embedding "
                "backend in pyannote.audio 3.3.2; local checkpoint rewriting is unsupported",
            )
        model_repo, model_revision = _revision_and_repo(identity)
        model_dir = _snapshot(cache_dir, model_repo, model_revision)
        if model_dir is None:
            return _cache_miss(
                source,
                revision,
                cache_dir,
                f"{key} dependency {identity} is absent",
            )
        model_config = model_dir / "config.yaml"
        checkpoint = model_dir / "pytorch_model.bin"
        config_missing = _missing(model_config)
        checkpoint_missing = _missing(checkpoint)
        if config_missing or checkpoint_missing:
            missing = model_config if config_missing else checkpoint
            return _cache_miss(
                source,
                revision,
                cache_dir,
                f"{key} dependency {identity} is missing {missing.name}",
            )
        resolved_config = model_config.resolve()
        resolved_checkpoint = checkpoint.resolve()
        if not _inside(resolved_config, cache_dir) or not _inside(
            resolved_checkpoint, cache_dir
        ):
            raise PyannoteArtifactError(
                "PYANNOTE_ARTIFACT_INVALID",
                f"{key} dependency resolves outside the pyannote cache",
            )
        _read_yaml(resolved_config, f"{key} model configuration")
        dependencies.append(
            _Dependency(
                identity=identity,
                revision=model_revision,
                config=resolved_config,
                checkpoint=resolved_checkpoint,
            )
        )

    files = [resolved_pipeline_config]
    for dependency in dependencies:
        files.extend((dependency.config, dependency.checkpoint))
    signatures = tuple((path, _signature(path)) for path in files)
    return PyannoteLoadPlan(
        source=source,
        revision=revision,
        cache_dir=cache_dir,
        local_config=config_path.resolve(),
        config=config,
        dependencies=tuple(dependencies),
        signatures=signatures,
    )


def _verify_unchanged(plan: PyannoteLoadPlan) -> None:
    for path, signature in plan.signatures:
        try:
            current = _signature(path)
        except PyannoteArtifactError as exc:
            raise PyannoteArtifactError(
                "PYANNOTE_ARTIFACT_CHANGED_DURING_LOAD",
                f"cached artifact is no longer readable: {path}",
            ) from exc
        if current != signature:
            raise PyannoteArtifactError(
                "PYANNOTE_ARTIFACT_CHANGED_DURING_LOAD",
                f"cached artifact changed after planning: {path}",
            )


def load_pyannote_pipeline(
    pipeline_class,
    source: str = PIPELINE_ID,
    *,
    use_auth_token: Optional[str] = None,
    log: Optional[Callable[[str], None]] = None,
):
    """Load from derived local YAML on a complete cache hit; otherwise use Hub once."""
    plan = plan_pyannote_pipeline(source)
    if not plan.is_local:
        message = (
            f"cache miss for {source}@{plan.revision} under {plan.cache_dir} "
            f"({plan.miss_reason}); continuing with online Hub resolution"
        )
        report = log or (
            lambda text: print(
                f"[pyannote_artifacts] {text}", file=sys.stderr, flush=True
            )
        )
        report(message)
        # Preserve acquisition for genuine misses. Constructor failures are not retried.
        return pipeline_class.from_pretrained(source, use_auth_token=use_auth_token)

    report = log or (
        lambda text: print(
            f"[pyannote_artifacts] {text}", file=sys.stderr, flush=True
        )
    )
    dependencies = "; ".join(
        f"{key}={dependency.identity} (revision {dependency.revision})"
        for key, dependency in zip(MODEL_PARAMS, plan.dependencies)
    )
    report(
        f"cache hit: {plan.source} (revision {plan.revision}); {dependencies}; "
        f"using local artifacts from {plan.cache_dir}"
    )

    _verify_unchanged(plan)
    config = copy.deepcopy(plan.config)
    params = config["pipeline"]["params"]
    for key, dependency in zip(MODEL_PARAMS, plan.dependencies):
        # The mapping form bypasses SpeakerDiarization's string-based backend
        # detection (notably the WeSpeaker ONNX branch) and reaches Model's
        # documented local-checkpoint loader with the same strict=False policy.
        params[key] = {"checkpoint": str(dependency.checkpoint), "strict": False}

    try:
        import yaml

        temp_directory = tempfile.TemporaryDirectory(prefix="pyannote-config-")
    except Exception as exc:
        raise PyannoteArtifactError(
            "PYANNOTE_ARTIFACT_INVALID",
            f"cannot prepare derived local pipeline configuration: {type(exc).__name__}: {exc}",
        ) from exc
    with temp_directory as directory:
        derived_config = Path(directory) / "config.yaml"
        try:
            with derived_config.open("w", encoding="utf-8") as stream:
                yaml.safe_dump(config, stream, sort_keys=False)
        except Exception as exc:
            raise PyannoteArtifactError(
                "PYANNOTE_ARTIFACT_INVALID",
                f"cannot write derived local pipeline configuration: {type(exc).__name__}: {exc}",
            ) from exc
        try:
            pipeline = pipeline_class.from_pretrained(
                str(derived_config), use_auth_token=use_auth_token
            )
        except Exception:
            _verify_unchanged(plan)
            raise
        _verify_unchanged(plan)
        return pipeline
