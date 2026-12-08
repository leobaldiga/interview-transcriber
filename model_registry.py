"""Whisper model catalogue: parsing, validation, and identifier resolution.

This module is deliberately dependency-free: it imports no torch, no
faster-whisper, and no huggingface_hub, and it never inspects the model cache.
Catalogue-only operations must work on a machine with no worker environment.

The catalogue file is the single packaged source of truth for model identity
(``id``), accepted alternatives (``aliases``), the artifact a loader requests
(``source`` + ``revision``), and per-model language metadata. Runtime
availability is *not* decided here -- see ``model_inventory``.
"""

from __future__ import annotations

import json
import os
from dataclasses import dataclass, field
from pathlib import Path
from typing import Any, Dict, List, Optional, Tuple

BASE_DIR = Path(__file__).resolve().parent
DEFAULT_CATALOGUE_PATH = BASE_DIR / "config" / "models.json"
CATALOGUE_PATH_ENV = "MODELS_CATALOGUE_PATH"

SUPPORTED_SCHEMA_VERSION = 1
SUPPORTED_ENGINE = "whisper"

_REQUIRED_STR_FIELDS = ("id", "engine", "label", "source")
_OPTIONAL_STR_FIELDS = (
    "revision",
    "language_hint",
    "params",
    "speed_note",
    "accuracy_note",
    "note",
)


class CatalogueError(Exception):
    """The packaged catalogue is missing, malformed, or self-inconsistent."""

    def __init__(self, code: str, message: str):
        super().__init__(message)
        self.code = code
        self.message = message


@dataclass(frozen=True)
class ModelEntry:
    id: str
    engine: str
    label: str
    source: str
    revision: Optional[str] = None
    aliases: Tuple[str, ...] = ()
    languages: Tuple[str, ...] = ()
    language_hint: Optional[str] = None
    estimated_vram_gb: Optional[float] = None
    params: Optional[str] = None
    speed_note: Optional[str] = None
    accuracy_note: Optional[str] = None
    note: Optional[str] = None
    default: bool = False

    def to_public_dict(self) -> Dict[str, Any]:
        """Catalogue-owned fields only; no availability claims."""
        return {
            "id": self.id,
            "engine": self.engine,
            "label": self.label,
            "source": self.source,
            "revision": self.revision,
            "aliases": list(self.aliases),
            "languages": list(self.languages),
            "language_hint": self.language_hint,
            "estimated_vram_gb": self.estimated_vram_gb,
            "params": self.params,
            "speed_note": self.speed_note,
            "accuracy_note": self.accuracy_note,
            "note": self.note,
            "is_default": self.default,
        }


class Catalogue:
    """A validated, immutable-in-practice model catalogue."""

    __slots__ = ("schema_version", "models", "path", "_by_id", "_aliases")

    def __init__(
        self,
        schema_version: int,
        models: Tuple[ModelEntry, ...],
        path: Optional[Path] = None,
    ):
        self.schema_version = schema_version
        self.models = models
        self.path = path
        self._by_id: Dict[str, ModelEntry] = {m.id: m for m in models}
        self._aliases: Dict[str, str] = {}
        for m in models:
            for a in m.aliases:
                self._aliases[a] = m.id

    def __repr__(self) -> str:  # pragma: no cover - debugging aid
        return f"Catalogue(schema_version={self.schema_version}, models={len(self.models)})"

    # -- lookups ---------------------------------------------------------
    @property
    def ids(self) -> List[str]:
        return [m.id for m in self.models]

    def get(self, model_id: str) -> Optional[ModelEntry]:
        return self._by_id.get(model_id)

    def resolve(self, identifier: Optional[str]) -> Optional[ModelEntry]:
        """Resolve a canonical id or an accepted alias to exactly one entry.

        Aliases resolve directly: there are no alias chains. Unknown or empty
        identifiers return ``None``.
        """
        if identifier is None:
            return None
        key = identifier.strip()
        if not key:
            return None
        entry = self._by_id.get(key)
        if entry is not None:
            return entry
        canonical = self._aliases.get(key)
        if canonical is None:
            return None
        return self._by_id.get(canonical)

    @property
    def packaged_default(self) -> Optional[ModelEntry]:
        for m in self.models:
            if m.default:
                return m
        return None


def _fail(code: str, message: str) -> "CatalogueError":
    return CatalogueError(code, message)


def _as_str_list(value: Any, field_name: str, model_id: str) -> Tuple[str, ...]:
    if value is None:
        return ()
    if not isinstance(value, list) or any(not isinstance(v, str) for v in value):
        raise _fail(
            "CATALOGUE_INVALID",
            f"model {model_id!r}: {field_name} must be a list of strings",
        )
    return tuple(v.strip() for v in value if v.strip())


def parse_catalogue(data: Any, path: Optional[Path] = None) -> Catalogue:
    """Validate a decoded catalogue document and return a ``Catalogue``.

    Rejects, at load time: a wrong schema version, a non-whisper engine,
    missing required fields, duplicate canonical ids, duplicate aliases,
    aliases that collide with a canonical id, self-aliases, and more than one
    entry marked ``default``.
    """
    if not isinstance(data, dict):
        raise _fail("CATALOGUE_INVALID", "catalogue root must be a JSON object")

    version = data.get("schema_version")
    if version != SUPPORTED_SCHEMA_VERSION:
        raise _fail(
            "CATALOGUE_SCHEMA_UNSUPPORTED",
            f"unsupported catalogue schema_version {version!r}; expected {SUPPORTED_SCHEMA_VERSION}",
        )

    raw_models = data.get("models")
    if not isinstance(raw_models, list) or not raw_models:
        raise _fail("CATALOGUE_INVALID", "catalogue must contain a non-empty 'models' list")

    entries: List[ModelEntry] = []
    seen_ids: Dict[str, int] = {}
    seen_aliases: Dict[str, str] = {}
    defaults = 0

    for index, raw in enumerate(raw_models):
        if not isinstance(raw, dict):
            raise _fail("CATALOGUE_INVALID", f"models[{index}] must be a JSON object")

        for name in _REQUIRED_STR_FIELDS:
            value = raw.get(name)
            if not isinstance(value, str) or not value.strip():
                raise _fail(
                    "CATALOGUE_INVALID",
                    f"models[{index}]: required string field {name!r} is missing or empty",
                )

        model_id = raw["id"].strip()
        if model_id in seen_ids:
            raise _fail(
                "CATALOGUE_DUPLICATE_ID",
                f"duplicate canonical model id {model_id!r} (models[{seen_ids[model_id]}] and models[{index}])",
            )
        seen_ids[model_id] = index

        engine = raw["engine"].strip()
        if engine != SUPPORTED_ENGINE:
            raise _fail(
                "CATALOGUE_ENGINE_UNSUPPORTED",
                f"model {model_id!r}: engine {engine!r} is not supported (expected {SUPPORTED_ENGINE!r})",
            )

        aliases = _as_str_list(raw.get("aliases"), "aliases", model_id)
        for alias in aliases:
            if alias == model_id:
                raise _fail(
                    "CATALOGUE_INVALID",
                    f"model {model_id!r}: alias {alias!r} is the model's own id",
                )
            if alias in seen_aliases:
                raise _fail(
                    "CATALOGUE_DUPLICATE_ALIAS",
                    f"duplicate alias {alias!r} on {seen_aliases[alias]!r} and {model_id!r}",
                )
            seen_aliases[alias] = model_id

        languages = _as_str_list(raw.get("languages"), "languages", model_id)

        vram = raw.get("estimated_vram_gb")
        if vram is not None and not isinstance(vram, (int, float)):
            raise _fail(
                "CATALOGUE_INVALID",
                f"model {model_id!r}: estimated_vram_gb must be a number or null",
            )

        is_default = raw.get("default", False)
        if not isinstance(is_default, bool):
            raise _fail("CATALOGUE_INVALID", f"model {model_id!r}: default must be a boolean")
        if is_default:
            defaults += 1

        entry_kwargs: Dict[str, Any] = {
            "id": model_id,
            "engine": engine,
            "label": raw["label"].strip(),
            "source": raw["source"].strip(),
            "aliases": aliases,
            "languages": languages,
            "default": is_default,
            "estimated_vram_gb": float(vram) if vram is not None else None,
        }
        for name in _OPTIONAL_STR_FIELDS:
            value = raw.get(name)
            if value is not None and not isinstance(value, str):
                raise _fail(
                    "CATALOGUE_INVALID",
                    f"model {model_id!r}: {name} must be a string or null",
                )
            entry_kwargs[name] = value.strip() if isinstance(value, str) and value.strip() else None

        entries.append(ModelEntry(**entry_kwargs))

    if defaults > 1:
        raise _fail(
            "CATALOGUE_MULTIPLE_DEFAULTS",
            f"catalogue marks {defaults} entries as default; at most one is allowed",
        )

    # Aliases may not shadow any canonical id, including ids declared later.
    for alias, owner in seen_aliases.items():
        if alias in seen_ids:
            raise _fail(
                "CATALOGUE_ALIAS_COLLISION",
                f"alias {alias!r} on {owner!r} collides with canonical model id {alias!r}",
            )

    return Catalogue(
        schema_version=version,
        models=tuple(entries),
        path=path,
    )


def catalogue_path(path: Optional[os.PathLike | str] = None) -> Path:
    if path is not None:
        return Path(path)
    override = os.environ.get(CATALOGUE_PATH_ENV, "").strip()
    if override:
        return Path(override)
    return DEFAULT_CATALOGUE_PATH


def load_catalogue(path: Optional[os.PathLike | str] = None) -> Catalogue:
    """Load and validate the packaged catalogue.

    Raises ``CatalogueError`` with a machine-readable ``code`` on any failure.
    """
    resolved = catalogue_path(path)
    try:
        raw_text = resolved.read_text(encoding="utf-8")
    except FileNotFoundError:
        raise _fail("CATALOGUE_MISSING", f"model catalogue not found at {resolved}")
    except OSError as exc:
        raise _fail("CATALOGUE_UNREADABLE", f"cannot read model catalogue at {resolved}: {exc}")
    try:
        data = json.loads(raw_text)
    except json.JSONDecodeError as exc:
        raise _fail("CATALOGUE_INVALID", f"model catalogue at {resolved} is not valid JSON: {exc}")
    return parse_catalogue(data, path=resolved)


def resolve_effective_default(
    catalogue: Catalogue, configured: Optional[str]
) -> Tuple[Optional[ModelEntry], Optional[Dict[str, str]]]:
    """Resolve the global default: ``WHISPER_MODEL`` -> packaged default.

    Returns ``(entry, error)``. An unset/blank ``configured`` value falls
    through to the packaged default. An invalid configured value yields
    ``(None, error)`` -- the service stays up and the error is reported, but
    default-driven submissions are refused.
    """
    configured = (configured or "").strip()
    if configured:
        entry = catalogue.resolve(configured)
        if entry is None:
            return None, {
                "code": "UNKNOWN_MODEL",
                "message": (
                    f"WHISPER_MODEL={configured!r} is not in the model catalogue; "
                    "default-driven submissions are disabled until it is corrected"
                ),
            }
        return entry, None
    entry = catalogue.packaged_default
    if entry is None:
        return None, {
            "code": "NO_PACKAGED_DEFAULT",
            "message": "the catalogue marks no model as default and WHISPER_MODEL is unset",
        }
    return entry, None


def resolve_selection(
    catalogue: Catalogue,
    requested: Optional[str],
    default_entry: Optional[ModelEntry],
    default_error: Optional[Dict[str, str]] = None,
) -> Tuple[Optional[ModelEntry], Optional[Dict[str, str]]]:
    """Resolve one submission: explicit selection -> global default.

    Explicit selections are validated against the catalogue even when the
    configured default is invalid, so an operator can still run a specific
    model while ``WHISPER_MODEL`` is broken.
    """
    requested = (requested or "").strip()
    if requested:
        entry = catalogue.resolve(requested)
        if entry is None:
            return None, {
                "code": "UNKNOWN_MODEL",
                "message": f"unknown model {requested!r}; see GET /api/models for valid ids",
            }
        return entry, None
    if default_entry is not None:
        return default_entry, None
    return None, default_error or {
        "code": "NO_DEFAULT_MODEL",
        "message": "no model was selected and no default model is configured",
    }
