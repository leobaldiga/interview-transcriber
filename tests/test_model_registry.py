"""Catalogue parsing, schema/alias validation, and identifier resolution.

Pure unit tests: no worker environment, no model cache, no network.
"""

import json

import pytest

import model_registry
from model_registry import (
    CatalogueError,
    load_catalogue,
    parse_catalogue,
    resolve_effective_default,
    resolve_selection,
)


def _entry(model_id="small", **overrides):
    entry = {
        "id": model_id,
        "engine": "whisper",
        "label": model_id,
        "source": f"Systran/faster-whisper-{model_id}",
        "revision": None,
        "aliases": [],
        "languages": ["multi"],
        "language_hint": None,
        "estimated_vram_gb": 1.0,
        "params": "244M",
        "speed_note": "Fast",
        "accuracy_note": "Good",
        "note": "",
        "default": False,
    }
    entry.update(overrides)
    return entry


def _doc(*entries, version=1):
    return {"schema_version": version, "models": list(entries)}


# --- packaged catalogue ---------------------------------------------------


def test_packaged_catalogue_loads_and_keeps_every_known_id():
    catalogue = load_catalogue()
    expected = {
        "large-v3-turbo",
        "large-v3",
        "large-v2",
        "distil-large-v3",
        "medium",
        "small",
        "nectec/Pathumma-whisper-th-large-v3",
        "nectec/Pathumma-whisper-th-medium",
        "Vinxscribe/biodatlab-whisper-th-large-v3-faster",
    }
    assert set(catalogue.ids) == expected
    assert catalogue.packaged_default is not None
    assert catalogue.packaged_default.id == "large-v3-turbo"


def test_packaged_catalogue_public_dict_has_no_availability_claims():
    catalogue = load_catalogue()
    payload = catalogue.models[0].to_public_dict()
    for forbidden in ("present", "download_required", "verified_usable", "catalogued"):
        assert forbidden not in payload


def test_missing_catalogue_file_is_reported(tmp_path):
    with pytest.raises(CatalogueError) as excinfo:
        load_catalogue(tmp_path / "nope.json")
    assert excinfo.value.code == "CATALOGUE_MISSING"


def test_invalid_json_is_reported(tmp_path):
    path = tmp_path / "models.json"
    path.write_text("{not json", encoding="utf-8")
    with pytest.raises(CatalogueError) as excinfo:
        load_catalogue(path)
    assert excinfo.value.code == "CATALOGUE_INVALID"


def test_unsupported_schema_version_is_rejected():
    with pytest.raises(CatalogueError) as excinfo:
        parse_catalogue(_doc(_entry(), version=2))
    assert excinfo.value.code == "CATALOGUE_SCHEMA_UNSUPPORTED"


def test_non_whisper_engine_is_rejected():
    with pytest.raises(CatalogueError) as excinfo:
        parse_catalogue(_doc(_entry(engine="pyannote")))
    assert excinfo.value.code == "CATALOGUE_ENGINE_UNSUPPORTED"


def test_missing_required_field_is_rejected():
    entry = _entry()
    del entry["source"]
    with pytest.raises(CatalogueError) as excinfo:
        parse_catalogue(_doc(entry))
    assert excinfo.value.code == "CATALOGUE_INVALID"


def test_multiple_defaults_are_rejected():
    with pytest.raises(CatalogueError) as excinfo:
        parse_catalogue(_doc(_entry("small", default=True), _entry("medium", default=True)))
    assert excinfo.value.code == "CATALOGUE_MULTIPLE_DEFAULTS"


# --- alias namespace ------------------------------------------------------


def test_duplicate_canonical_id_is_rejected():
    with pytest.raises(CatalogueError) as excinfo:
        parse_catalogue(_doc(_entry("small"), _entry("small")))
    assert excinfo.value.code == "CATALOGUE_DUPLICATE_ID"


def test_duplicate_alias_is_rejected():
    with pytest.raises(CatalogueError) as excinfo:
        parse_catalogue(
            _doc(_entry("small", aliases=["tiny"]), _entry("medium", aliases=["tiny"]))
        )
    assert excinfo.value.code == "CATALOGUE_DUPLICATE_ALIAS"


def test_alias_colliding_with_canonical_id_is_rejected():
    with pytest.raises(CatalogueError) as excinfo:
        parse_catalogue(_doc(_entry("small", aliases=["medium"]), _entry("medium")))
    assert excinfo.value.code == "CATALOGUE_ALIAS_COLLISION"


def test_self_alias_is_rejected():
    with pytest.raises(CatalogueError) as excinfo:
        parse_catalogue(_doc(_entry("small", aliases=["small"])))
    assert excinfo.value.code == "CATALOGUE_INVALID"


def test_alias_chains_are_not_resolved():
    catalogue = parse_catalogue(
        _doc(_entry("small", aliases=["tiny"]), _entry("medium", aliases=["mid"]))
    )
    assert catalogue.resolve("tiny").id == "small"
    # "tiny" is an alias of small, never a path to another entry.
    assert catalogue.resolve("mid").id == "medium"
    assert catalogue.resolve("tiny") is catalogue.resolve("small")


def test_alias_resolves_to_canonical_entry_with_its_metadata():
    catalogue = load_catalogue()
    entry = catalogue.resolve("turbo")
    assert entry is not None
    assert entry.id == "large-v3-turbo"
    assert entry.source == "mobiuslabsgmbh/faster-whisper-large-v3-turbo"


def test_unknown_and_blank_identifiers_resolve_to_none():
    catalogue = load_catalogue()
    assert catalogue.resolve("not-a-model") is None
    assert catalogue.resolve("") is None
    assert catalogue.resolve(None) is None


def test_resolution_trims_surrounding_whitespace():
    catalogue = load_catalogue()
    assert catalogue.resolve("  small  ").id == "small"


# --- default resolution ---------------------------------------------------


def test_default_falls_through_to_packaged_default():
    catalogue = load_catalogue()
    entry, error = resolve_effective_default(catalogue, None)
    assert error is None
    assert entry.id == "large-v3-turbo"
    entry, error = resolve_effective_default(catalogue, "   ")
    assert error is None
    assert entry.id == "large-v3-turbo"


def test_configured_default_wins_over_packaged_default():
    catalogue = load_catalogue()
    entry, error = resolve_effective_default(catalogue, "small")
    assert error is None
    assert entry.id == "small"


def test_configured_default_accepts_an_alias():
    catalogue = load_catalogue()
    entry, error = resolve_effective_default(catalogue, "turbo")
    assert error is None
    assert entry.id == "large-v3-turbo"


def test_invalid_configured_default_reports_a_configuration_error():
    catalogue = load_catalogue()
    entry, error = resolve_effective_default(catalogue, "large-v9")
    assert entry is None
    assert error["code"] == "UNKNOWN_MODEL"
    assert "large-v9" in error["message"]


def test_explicit_selection_still_works_when_default_is_invalid():
    catalogue = load_catalogue()
    default_entry, default_error = resolve_effective_default(catalogue, "large-v9")
    entry, error = resolve_selection(catalogue, "small", default_entry, default_error)
    assert error is None
    assert entry.id == "small"


def test_omitted_selection_uses_the_effective_default():
    catalogue = load_catalogue()
    default_entry, default_error = resolve_effective_default(catalogue, "medium")
    entry, error = resolve_selection(catalogue, "", default_entry, default_error)
    assert error is None
    assert entry.id == "medium"


def test_omitted_selection_with_invalid_default_is_refused():
    catalogue = load_catalogue()
    default_entry, default_error = resolve_effective_default(catalogue, "large-v9")
    entry, error = resolve_selection(catalogue, "", default_entry, default_error)
    assert entry is None
    assert error["code"] == "UNKNOWN_MODEL"


def test_unknown_explicit_selection_is_refused():
    catalogue = load_catalogue()
    default_entry, default_error = resolve_effective_default(catalogue, None)
    entry, error = resolve_selection(catalogue, "large-v9", default_entry, default_error)
    assert entry is None
    assert error["code"] == "UNKNOWN_MODEL"


def test_catalogue_override_path_env(tmp_path, monkeypatch):
    path = tmp_path / "custom.json"
    path.write_text(json.dumps(_doc(_entry("small", default=True))), encoding="utf-8")
    monkeypatch.setenv(model_registry.CATALOGUE_PATH_ENV, str(path))
    catalogue = load_catalogue()
    assert catalogue.ids == ["small"]
