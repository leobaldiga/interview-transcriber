"""On-disk inventory: snapshot presence, cache resolution, unknown states.

Everything runs against temporary directories and a throwaway interpreter
(``sys.executable``) — no model is downloaded, loaded, or decoded.
"""

import json
import os
import sys
from pathlib import Path

import pytest

import model_inventory
from model_inventory import (
    fallback_cache_path,
    inspect_catalogue,
    inspect_entry,
    probe_worker_cache,
)
from model_registry import parse_catalogue


def _catalogue(*entries):
    doc = {"schema_version": 1, "models": list(entries)}
    return parse_catalogue(doc)


def _entry(model_id="small", source=None, revision=None, aliases=()):
    return {
        "id": model_id,
        "engine": "whisper",
        "label": model_id,
        "source": source or f"org/{model_id}",
        "revision": revision,
        "aliases": list(aliases),
        "languages": ["multi"],
        "language_hint": None,
        "estimated_vram_gb": 1.0,
        "default": False,
    }


def _make_snapshot(
    cache: Path, source: str, revision: str, files=("model.bin", "config.json"), ref=True
):
    repo = cache / ("models--" + source.replace("/", "--"))
    snapshot = repo / "snapshots" / revision
    snapshot.mkdir(parents=True, exist_ok=True)
    for name in files:
        (snapshot / name).write_bytes(b"x")
    if ref:
        # A real Hub cache records the default branch's resolved commit in
        # refs/main; without it inventory correctly refuses to guess.
        (repo / "refs").mkdir(parents=True, exist_ok=True)
        (repo / "refs" / "main").write_text(revision, encoding="utf-8")
    return snapshot


# --- cache path precedence ------------------------------------------------


def test_modern_override_wins_over_legacy_and_hf_home(tmp_path):
    env = {
        "HF_HUB_CACHE": str(tmp_path / "modern"),
        "HUGGINGFACE_HUB_CACHE": str(tmp_path / "legacy"),
        "HF_HOME": str(tmp_path / "home"),
    }
    path, error = fallback_cache_path(env)
    assert error is None
    assert path == str(tmp_path / "modern")


def test_legacy_override_beats_hf_home(tmp_path):
    env = {
        "HUGGINGFACE_HUB_CACHE": str(tmp_path / "legacy"),
        "HF_HOME": str(tmp_path / "home"),
    }
    path, _ = fallback_cache_path(env)
    assert path == str(tmp_path / "legacy")


def test_hf_home_appends_hub(tmp_path):
    path, _ = fallback_cache_path({"HF_HOME": str(tmp_path / "home")})
    assert path == str(tmp_path / "home" / "hub")


def test_xdg_default(tmp_path):
    path, _ = fallback_cache_path({"XDG_CACHE_HOME": str(tmp_path / "xdg")})
    assert path == str(tmp_path / "xdg" / "huggingface" / "hub")


def test_home_default(tmp_path):
    path, _ = fallback_cache_path({"HOME": str(tmp_path / "user")})
    assert path == str(tmp_path / "user" / ".cache" / "huggingface" / "hub")


def test_probe_reports_worker_confirmed_cache_when_module_present(tmp_path):
    """The helper runs under the worker interpreter and reports its own value."""
    env = dict(os.environ)
    env["HF_HUB_CACHE"] = str(tmp_path / "worker-cache")
    probe = probe_worker_cache(sys.executable, env)
    if probe["origin"] == "module":
        assert probe["cache_path"] == str(tmp_path / "worker-cache")
        assert probe["error"] is None
    else:
        # huggingface_hub absent from this interpreter: documented fallback.
        assert probe["origin"] == "fallback"
        assert probe["cache_path"] == str(tmp_path / "worker-cache")


def test_probe_reports_missing_interpreter(tmp_path):
    probe = probe_worker_cache(tmp_path / "no-such-python", {"HF_HOME": str(tmp_path)})
    assert probe["origin"] == "error"
    assert probe["error"]["code"] == "WORKER_INTERPRETER_MISSING"


# --- presence -------------------------------------------------------------


def test_complete_snapshot_is_present(tmp_path):
    snapshot = _make_snapshot(tmp_path, "org/small", "abc123")
    result = inspect_entry(_catalogue(_entry("small")).models[0], str(tmp_path))
    assert result["present"] is True
    assert result["reason"] is None
    assert result["download_required"] is False
    assert snapshot.is_dir()


def test_missing_repo_directory_is_absent(tmp_path):
    result = inspect_entry(_catalogue(_entry("small")).models[0], str(tmp_path))
    assert result["present"] is False
    assert result["reason"] == "snapshot_missing"
    assert result["download_required"] is True


def test_partial_snapshot_is_absent(tmp_path):
    _make_snapshot(tmp_path, "org/small", "abc123", files=("model.bin",))
    result = inspect_entry(_catalogue(_entry("small")).models[0], str(tmp_path))
    assert result["present"] is False
    assert result["reason"] == "incomplete_snapshot"
    assert result["download_required"] is True


def test_models_directory_without_snapshot_is_absent(tmp_path):
    (tmp_path / "models--org--small").mkdir(parents=True)
    result = inspect_entry(_catalogue(_entry("small")).models[0], str(tmp_path))
    assert result["present"] is False
    assert result["reason"] == "snapshot_missing"


def test_broken_symlink_is_absent_not_unknown(tmp_path):
    snapshot = _make_snapshot(tmp_path, "org/small", "abc123", files=("config.json",))
    (snapshot / "model.bin").symlink_to(tmp_path / "gone")
    result = inspect_entry(_catalogue(_entry("small")).models[0], str(tmp_path))
    assert result["present"] is False
    assert result["reason"] == "broken_symlink"


def test_unpinned_ref_to_a_missing_snapshot_is_absent_not_arbitrary(tmp_path):
    """refs/main names a commit with no snapshot: absent, never an arbitrary pick.

    The ref itself resolves (it names a commit), so the loader will request
    that commit and it must be downloaded -- but a complete snapshot elsewhere
    in the cache must never be certified as the default.
    """
    repo = tmp_path / "models--org--small"
    _make_snapshot(tmp_path, "org/small", "old", files=("model.bin",))
    _make_snapshot(tmp_path, "org/small", "new")
    (repo / "refs").mkdir(parents=True, exist_ok=True)
    (repo / "refs" / "main").write_text("missing-commit\n", encoding="utf-8")

    result = inspect_entry(_catalogue(_entry("small")).models[0], str(tmp_path))
    assert result["present"] is False
    assert result["reason"] == "snapshot_missing"
    assert result["download_required"] is True
    assert result["resolved_commit"] == "missing-commit"


def test_unpinned_entry_without_any_ref_is_unknown(tmp_path):
    """No ``refs/main`` at all is also unknown, not best-effort."""
    _make_snapshot(tmp_path, "org/small", "new", ref=False)
    result = inspect_entry(_catalogue(_entry("small")).models[0], str(tmp_path))
    assert result["present"] is None
    assert result["inventory_error"]["code"] == "REVISION_UNRESOLVED"


def test_pinned_revision_not_in_cache_is_unknown(tmp_path):
    """An explicit revision that neither a ref nor a snapshot resolves is unknown.

    We cannot distinguish "not downloaded yet" from "typo", so we do not fake a
    re-download and we do not certify a different snapshot.
    """
    _make_snapshot(tmp_path, "org/small", "other")
    entry = _catalogue(_entry("small", revision="pinned")).models[0]
    result = inspect_entry(entry, str(tmp_path))
    assert result["present"] is None
    assert result["inventory_error"]["code"] == "REVISION_UNRESOLVED"


def test_unpinned_entry_inspects_the_snapshot_refs_main_points_at(tmp_path):
    """Inventory must agree with the loader, which requests the default branch.

    A complete snapshot elsewhere in the cache must not be certified when the
    repository's default revision is something else.
    """
    repo = tmp_path / "models--org--small"
    _make_snapshot(tmp_path, "org/small", "stale-complete")
    _make_snapshot(tmp_path, "org/small", "current-partial", files=("model.bin",))
    (repo / "refs").mkdir(parents=True, exist_ok=True)
    (repo / "refs" / "main").write_text("current-partial\n", encoding="utf-8")

    result = inspect_entry(_catalogue(_entry("small")).models[0], str(tmp_path))
    assert result["present"] is False
    assert result["reason"] == "incomplete_snapshot"


def test_refs_main_pointing_at_a_complete_snapshot_is_present(tmp_path):
    repo = tmp_path / "models--org--small"
    _make_snapshot(tmp_path, "org/small", "abc123")
    _make_snapshot(tmp_path, "org/small", "old-partial", files=("model.bin",))
    (repo / "refs").mkdir(parents=True, exist_ok=True)
    (repo / "refs" / "main").write_text("abc123", encoding="utf-8")

    result = inspect_entry(_catalogue(_entry("small")).models[0], str(tmp_path))
    assert result["present"] is True


def test_catalogue_source_wins_over_a_conflicting_runtime_mapping(tmp_path):
    """Inventory inspects exactly entry.source; a runtime id->repo map is ignored.

    Finding #1 regression: even when another mapping claims the model lives in
    a different repository, inventory, production, prefetch, and the probe all
    use the catalogue ``source``. Here a complete snapshot exists under the
    *runtime* repo but the catalogue points elsewhere, so inventory must report
    absent (and never silently follow the runtime mapping).
    """
    _make_snapshot(tmp_path, "Runtime/real-repo", "abc123")
    entry = _catalogue(_entry("small", source="Catalogue/chosen-repo")).models[0]
    result = inspect_entry(entry, str(tmp_path))
    assert result["resolved_source"] == "Catalogue/chosen-repo"
    assert result["present"] is False  # the chosen repo has no snapshot
    assert "source_origin" not in result

    # And when the catalogue's own repo is cached, that is what is inspected.
    _make_snapshot(tmp_path, "Catalogue/chosen-repo", "abc123")
    result = inspect_entry(entry, str(tmp_path))
    assert result["present"] is True
    assert result["resolved_source"] == "Catalogue/chosen-repo"
    assert result["resolved_commit"] == "abc123"


def test_unreadable_cache_is_unknown_not_download_required(tmp_path, monkeypatch):
    entry = _catalogue(_entry("small")).models[0]

    def boom(self, *args, **kwargs):
        raise PermissionError("denied")

    monkeypatch.setattr(Path, "exists", boom)
    result = inspect_entry(entry, str(tmp_path))
    assert result["present"] is None
    assert result["download_required"] is None
    assert result["inventory_error"]["code"] == "CACHE_UNREADABLE"


def test_unresolved_cache_path_is_unknown(tmp_path):
    result = inspect_entry(_catalogue(_entry("small")).models[0], None)
    assert result["present"] is None
    assert result["inventory_error"]["code"] == "CACHE_PATH_UNKNOWN"
    assert result["download_required"] is None


# --- whole-catalogue inventory -------------------------------------------


def test_inventory_without_a_worker_reports_unknown_for_every_entry():
    catalogue = _catalogue(_entry("small"), _entry("medium"))
    inventory = inspect_catalogue(
        catalogue,
        None,
        None,
        worker_error={"code": "WORKER_MISSING", "message": "no interpreter"},
    )
    assert inventory["status"] == "unavailable"
    assert inventory["inventory_error"]["code"] == "WORKER_MISSING"
    for model_id in ("small", "medium"):
        assert inventory["models"][model_id]["present"] is None
        assert inventory["models"][model_id]["download_required"] is None


def test_inventory_covers_every_catalogued_entry(tmp_path):
    catalogue = _catalogue(_entry("small"), _entry("medium"))
    _make_snapshot(tmp_path, "org/small", "abc123")
    inventory = inspect_catalogue(
        catalogue, sys.executable, {"HF_HUB_CACHE": str(tmp_path)}
    )
    assert set(inventory["models"]) == {"small", "medium"}
    assert inventory["models"]["small"]["present"] is True
    assert inventory["models"]["medium"]["present"] is False
    assert inventory["models"]["medium"]["download_required"] is True


def test_inventory_never_claims_verified_usable():
    catalogue = _catalogue(_entry("small"))
    inventory = inspect_catalogue(catalogue, None, None, worker_error={"code": "X", "message": "y"})
    assert "verified_usable" not in inventory["models"]["small"]


# --- symbolic revision resolution ----------------------------------------


def _write_ref(repo: Path, name: str, commit: str) -> None:
    ref = repo / "refs" / Path(*name.split("/"))
    ref.parent.mkdir(parents=True, exist_ok=True)
    ref.write_text(commit, encoding="utf-8")


def test_explicit_main_revision_resolves_through_refs_main(tmp_path):
    _make_snapshot(tmp_path, "org/small", "commit-main")  # writes refs/main
    entry = _catalogue(_entry("small", revision="main")).models[0]
    result = inspect_entry(entry, str(tmp_path))
    assert result["present"] is True
    assert result["resolved_commit"] == "commit-main"


def test_tag_revision_resolves_through_its_ref(tmp_path):
    repo = tmp_path / "models--org--small"
    _make_snapshot(tmp_path, "org/small", "commit-tag")
    _write_ref(repo, "v1.0", "commit-tag")
    entry = _catalogue(_entry("small", revision="v1.0")).models[0]
    result = inspect_entry(entry, str(tmp_path))
    assert result["present"] is True
    assert result["resolved_commit"] == "commit-tag"


def test_branch_revision_containing_slash_resolves_through_nested_ref(tmp_path):
    repo = tmp_path / "models--org--small"
    _make_snapshot(tmp_path, "org/small", "commit-pr")
    _write_ref(repo, "pr/123", "commit-pr")  # refs/pr/123
    entry = _catalogue(_entry("small", revision="pr/123")).models[0]
    result = inspect_entry(entry, str(tmp_path))
    assert result["present"] is True
    assert result["resolved_commit"] == "commit-pr"


def test_commit_hash_revision_resolves_to_its_snapshot(tmp_path):
    _make_snapshot(tmp_path, "org/small", "0123456789abcdef")
    entry = _catalogue(_entry("small", revision="0123456789abcdef")).models[0]
    result = inspect_entry(entry, str(tmp_path))
    assert result["present"] is True
    assert result["resolved_commit"] == "0123456789abcdef"


def test_missing_ref_is_unknown_with_a_reason(tmp_path):
    _make_snapshot(tmp_path, "org/small", "commit-main")
    entry = _catalogue(_entry("small", revision="no-such-tag")).models[0]
    result = inspect_entry(entry, str(tmp_path))
    assert result["present"] is None
    assert result["inventory_error"]["code"] == "REVISION_UNRESOLVED"


def test_resolved_revision_with_partial_snapshot_is_absent(tmp_path):
    repo = tmp_path / "models--org--small"
    _make_snapshot(tmp_path, "org/small", "commit-partial", files=("model.bin",))
    _write_ref(repo, "v1.0", "commit-partial")
    entry = _catalogue(_entry("small", revision="v1.0")).models[0]
    result = inspect_entry(entry, str(tmp_path))
    assert result["present"] is False
    assert result["reason"] == "incomplete_snapshot"
    assert result["download_required"] is True
