"""GET /api/models and server-side model validation.

The API is the single source of truth: identity, availability, effective
default, and per-submission validation all come from here. No worker, GPU, or
model download is involved — inventory runs against temporary caches and the
worker interpreter is stubbed where it matters.
"""

import pytest
from fastapi.testclient import TestClient

import app
import model_registry


@pytest.fixture
def client():
    with TestClient(app.app) as c:
        yield c


@pytest.fixture(autouse=True)
def _reset_state():
    app._compute_store.path.unlink(missing_ok=True)
    app.jobs.clear()
    app._queue_order.clear()
    app._active_pids.clear()
    app._live_segments.clear()
    app._model_verification.clear()
    if app.JOBS_INDEX_PATH.exists():
        app.JOBS_INDEX_PATH.unlink()
    yield
    app._model_verification.clear()


@pytest.fixture
def no_worker(monkeypatch):
    """Simulate a machine with no Whisper worker environment."""

    def _raise(role):
        raise app.worker_runtime.WorkerRuntimeError("no worker", "WORKER_NOT_CONFIGURED")

    monkeypatch.setattr(app.worker_runtime, "resolve_worker_python", _raise)


@pytest.fixture
def invalid_default(monkeypatch):
    monkeypatch.setattr(app, "MODEL_DEFAULT_ENTRY", None)
    monkeypatch.setattr(
        app,
        "MODEL_CONFIG_ERROR",
        {"code": "UNKNOWN_MODEL", "message": "WHISPER_MODEL='large-v9' is not in the model catalogue"},
    )


def _upload(client, **extra):
    files = {"file": ("interview.mp3", b"ID3 fake audio", "audio/mpeg")}
    return client.post("/api/transcribe", files=files, data=extra)


# --- catalogue surface ----------------------------------------------------


def test_models_endpoint_lists_the_whole_catalogue(client):
    payload = client.get("/api/models").json()
    assert payload["catalogue_version"] == 1
    ids = [m["id"] for m in payload["models"]]
    assert ids == app.MODEL_CATALOGUE.ids
    assert payload["effective_default"] == "large-v3-turbo"
    assert payload["configuration_error"] is None


def test_every_entry_carries_identity_and_availability_fields(client):
    payload = client.get("/api/models").json()
    for item in payload["models"]:
        for field in (
            "id",
            "engine",
            "label",
            "source",
            "revision",
            "aliases",
            "languages",
            "language_hint",
            "estimated_vram_gb",
            "catalogued",
            "present",
            "reason",
            "inventory_error",
            "download_required",
            "verified_usable",
            "last_test_status",
            "last_test_error",
        ):
            assert field in item, field
        assert item["catalogued"] is True
        assert item["engine"] == "whisper"
        assert item["verified_usable"] in (True, None)


def test_models_endpoint_never_returns_a_static_fallback(client):
    """Removing an entry from the catalogue removes it from the API."""
    payload = client.get("/api/models").json()
    assert "not-a-real-model" not in [m["id"] for m in payload["models"]]


def test_availability_is_unknown_without_a_worker(no_worker, client):
    payload = client.get("/api/models").json()
    assert payload["inventory"]["status"] == "unavailable"
    assert payload["inventory"]["inventory_error"]["code"] == "WORKER_NOT_CONFIGURED"
    for item in payload["models"]:
        assert item["present"] is None
        assert item["download_required"] is None
        assert item["inventory_error"]["code"] == "WORKER_NOT_CONFIGURED"


def test_missing_worker_never_becomes_download_required(no_worker, client):
    payload = client.get("/api/models").json()
    assert all(item["download_required"] is not True for item in payload["models"])


def test_defaults_are_backend_owned(client):
    payload = client.get("/api/models").json()
    assert payload["defaults"] == app.DEFAULT_ADV
    assert payload["defaults"]["chunk_length"] == 20


def test_invalid_configured_default_is_reported_but_catalogue_still_served(
    invalid_default, client
):
    payload = client.get("/api/models").json()
    assert payload["effective_default"] is None
    assert payload["configuration_error"]["code"] == "UNKNOWN_MODEL"
    assert len(payload["models"]) == len(app.MODEL_CATALOGUE.models)


# --- submission validation ------------------------------------------------


def test_omitted_model_uses_the_effective_default(client):
    resp = _upload(client, language="en")
    assert resp.status_code == 200, resp.text
    job_id = resp.json()["job_id"]
    assert app.jobs[job_id]["whisper_model"] == "large-v3-turbo"


def test_explicit_model_is_stored_canonically(client):
    resp = _upload(client, language="en", whisper_model="small")
    assert resp.status_code == 200, resp.text
    assert app.jobs[resp.json()["job_id"]]["whisper_model"] == "small"


def test_alias_submission_resolves_to_the_canonical_id(client):
    resp = _upload(client, language="en", whisper_model="turbo")
    assert resp.status_code == 200, resp.text
    assert app.jobs[resp.json()["job_id"]]["whisper_model"] == "large-v3-turbo"


def test_unknown_model_is_rejected_before_queueing(client):
    resp = _upload(client, language="en", whisper_model="large-v9")
    assert resp.status_code == 400
    assert "UNKNOWN_MODEL" in resp.json()["detail"]
    assert app.jobs == {}
    assert app._queue_order == []


def test_invalid_default_blocks_default_driven_submission(invalid_default, client):
    resp = _upload(client, language="en")
    assert resp.status_code == 400
    assert "UNKNOWN_MODEL" in resp.json()["detail"]
    assert app.jobs == {}


def test_invalid_default_still_allows_explicit_valid_selection(invalid_default, client):
    resp = _upload(client, language="en", whisper_model="small")
    assert resp.status_code == 200, resp.text
    assert app.jobs[resp.json()["job_id"]]["whisper_model"] == "small"


# --- verification state ---------------------------------------------------


def test_verification_pass_is_reported_as_true(client, fake_worker):
    app._record_model_verification(
        "large-v3-turbo", "deadbeef", "/fake/worker/python", {"backend": "cpu"}, "auto",
        {"status": "ok"},
    )
    payload = client.get("/api/models").json()
    entry = next(m for m in payload["models"] if m["id"] == "large-v3-turbo")
    assert entry["verified_usable"] is True
    assert entry["last_test_status"] == "passed"


def test_failed_retest_clears_a_previous_pass():
    device = {"backend": "cpu"}
    app._record_model_verification(
        "small", "deadbeef", "/fake/python", device, "auto", {"status": "ok"}
    )
    assert (
        app._verification_for("small", "deadbeef", "/fake/python", device, "auto")["status"]
        == "passed"
    )
    app._record_model_verification(
        "small", "deadbeef", "/fake/python", device, "auto",
        {"status": "error", "message": "boom"},
    )
    record = app._verification_for("small", "deadbeef", "/fake/python", device, "auto")
    assert record["status"] == "failed"
    assert record["error"] == "boom"


def test_verification_is_keyed_to_the_configuration():
    device = {"backend": "cpu"}
    app._record_model_verification("small", "deadbeef", "/fake/python", device, "auto", {"status": "ok"})
    # A different interpreter, device, model, snapshot, or compute type must miss.
    assert app._verification_for("small", "deadbeef", "/other/python", device, "auto") is None
    assert (
        app._verification_for("small", "deadbeef", "/fake/python", {"backend": "cuda", "id": "GPU-1"}, "auto")
        is None
    )
    assert app._verification_for("medium", "deadbeef", "/fake/python", device, "auto") is None
    assert app._verification_for("small", "cafef00d", "/fake/python", device, "auto") is None
    assert app._verification_for("small", "deadbeef", "/fake/python", device, "float16") is None


def test_pass_is_invalidated_when_the_snapshot_changes(client, fake_worker, monkeypatch):
    """A pass recorded for one snapshot must not certify a different one."""
    app._record_model_verification(
        "large-v3-turbo", "deadbeef", "/fake/worker/python", {"backend": "cpu"}, "auto",
        {"status": "ok"},
    )
    assert _smoke_item(client)["verified_usable"] is True

    monkeypatch.setattr(
        app.model_inventory,
        "inspect_entry",
        lambda entry, cache_path: {
            "resolved_source": entry.source,
            "resolved_commit": "cafef00d",  # the snapshot moved
            "present": True,
            "reason": None,
            "inventory_error": None,
            "download_required": False,
        },
    )
    item = _smoke_item(client)
    assert item["verified_usable"] is None
    assert item["resolved_commit"] == "cafef00d"


def test_pass_is_invalidated_when_the_compute_type_changes(client, fake_worker):
    app._record_model_verification(
        "large-v3-turbo", "deadbeef", "/fake/worker/python", {"backend": "cpu"}, "auto",
        {"status": "ok"},
    )
    assert _smoke_item(client)["verified_usable"] is True
    # A production compute-configuration change must invalidate the display.
    assert (
        app._verification_for("large-v3-turbo", "deadbeef", "/fake/worker/python", {"backend": "cpu"}, "float16")
        is None
    )


def test_unknown_snapshot_identity_is_never_verified(client, fake_worker, monkeypatch):
    """If the snapshot commit cannot be established, a pass is not claimed."""
    monkeypatch.setattr(
        app.model_inventory,
        "inspect_entry",
        lambda entry, cache_path: {
            "resolved_source": entry.source,
            "resolved_commit": None,
            "present": None,
            "reason": None,
            "inventory_error": {"code": "REVISION_UNRESOLVED", "message": "unknown"},
            "download_required": None,
        },
    )
    app._record_model_verification(
        "large-v3-turbo", None, "/fake/worker/python", {"backend": "cpu"}, "auto",
        {"status": "ok"},
    )
    item = _smoke_item(client)
    assert item["verified_usable"] is None


def test_verified_usable_is_never_false(client):
    app._record_model_verification(
        "small", "deadbeef", "/fake/python", {"backend": "cpu"}, "auto",
        {"status": "error", "message": "x"},
    )
    payload = client.get("/api/models").json()
    assert all(m["verified_usable"] is not False for m in payload["models"])


# --- Thai language fallback ----------------------------------------------


def test_catalogue_marks_thai_models_with_a_language_hint():
    catalogue = model_registry.load_catalogue()
    thai = [m for m in catalogue.models if m.language_hint == "th"]
    assert {m.id for m in thai} == {
        "nectec/Pathumma-whisper-th-large-v3",
        "nectec/Pathumma-whisper-th-medium",
        "Vinxscribe/biodatlab-whisper-th-large-v3-faster",
    }
    assert all(m.language_hint is None for m in catalogue.models if m not in thai)


def test_unset_language_falls_back_to_the_catalogue_hint():
    """Plan s6.1: language unset + a Thai-catalogue model yields 'th'."""
    assert app.resolve_effective_language(
        "nectec/Pathumma-whisper-th-large-v3", "auto"
    ) == "th"
    assert app.resolve_effective_language(
        "nectec/Pathumma-whisper-th-large-v3", None
    ) == "th"
    assert app.resolve_effective_language(
        "nectec/Pathumma-whisper-th-large-v3", ""
    ) == "th"


def test_explicit_language_always_wins_over_the_hint():
    """Plan s6.2: an explicit language is never overridden by metadata."""
    for chosen in ("en", "th", "ja", "vi"):
        assert app.resolve_effective_language(
            "nectec/Pathumma-whisper-th-large-v3", chosen
        ) == chosen


def test_unset_language_leaves_non_thai_models_alone():
    """Plan s6.3: a model with no hint runs with no forced language."""
    assert app.resolve_effective_language("large-v3-turbo", "auto") is None
    assert app.resolve_effective_language("large-v3-turbo", None) is None


def test_alias_of_a_thai_model_inherits_the_hint():
    """Aliases resolve to one canonical entry, so the hint follows the alias."""
    catalogue = model_registry.load_catalogue()
    hinted = next(m for m in catalogue.models if m.language_hint == "th" and m.aliases)
    alias = hinted.aliases[0]
    assert app.resolve_effective_language(alias, "auto") == "th"


def test_unknown_or_missing_model_has_no_hint():
    assert app.resolve_effective_language("no-such-model", "auto") is None
    assert app.resolve_effective_language(None, "auto") is None


# --- verification through the real completion path ------------------------


@pytest.fixture
def fake_worker(monkeypatch):
    """A worker interpreter/env that resolves deterministically, no real venv.

    The cache probe and snapshot inspection are stubbed too, so the recorder
    and the readback path agree on a concrete ``resolved_commit`` without
    touching a real Hub cache.
    """
    monkeypatch.setattr(
        app.worker_runtime, "resolve_worker_python", lambda role: "/fake/worker/python"
    )
    monkeypatch.setattr(
        app.worker_runtime, "build_worker_env", lambda py_exe, device: {"HOME": "/fake/home"}
    )
    monkeypatch.setattr(
        app.model_inventory,
        "probe_worker_cache",
        lambda py_exe, env, *a, **k: {"cache_path": "/fake/cache", "origin": "module", "error": None},
    )

    def _inspect_entry(entry, cache_path):
        return {
            "resolved_source": entry.source,
            "resolved_commit": "deadbeef",
            "present": True,
            "reason": None,
            "inventory_error": None,
            "download_required": False,
        }

    monkeypatch.setattr(app.model_inventory, "inspect_entry", _inspect_entry)
    return "/fake/worker/python"


def _smoke_item(client, model_id="large-v3-turbo"):
    payload = client.get("/api/models").json()
    return next(m for m in payload["models"] if m["id"] == model_id)


def test_smoke_completion_path_records_then_clears_verification(client, fake_worker, monkeypatch):
    """untested -> pass -> verified_usable=true -> failed retest -> null.

    Driven through _run_compute_test_blocking, the real completion path, so
    this asserts that the path actually invokes the state update rather than
    only that the update helper works when called directly.
    """
    # 1. Nothing has been tested yet.
    assert _smoke_item(client)["verified_usable"] is None
    assert _smoke_item(client)["last_test_status"] is None

    calls = []

    def _ok_probe(py_exe, env, args):
        calls.append(args)
        return {"status": "ok", "mode": args.get("mode")}

    monkeypatch.setattr(app, "_launch_probe", _ok_probe)
    results = app._run_compute_test_blocking("test-1", {"backend": "cpu"}, include_smoke=True)

    # The production smoke probe tested the effective default's source repo,
    # not a hard-coded id and not the repository default branch.
    smoke = [c for c in calls if c.get("mode") == "whisper_smoke"]
    assert smoke, "the completion path must run a whisper smoke probe"
    assert smoke[0]["model"] == app.MODEL_DEFAULT_ENTRY.source
    assert results["whisper"]["smoke"]["status"] == "ok"

    # 2. A pass is reported as verified_usable=true.
    item = _smoke_item(client)
    assert item["verified_usable"] is True
    assert item["last_test_status"] == "passed"
    assert item["last_test_error"] is None

    # 3. A failed retest clears the pass and records the failure separately.
    def _fail_smoke(py_exe, env, args):
        if args.get("mode") == "whisper_smoke":
            return {"status": "error", "message": "CUDA out of memory"}
        return {"status": "ok"}

    monkeypatch.setattr(app, "_launch_probe", _fail_smoke)
    app._run_compute_test_blocking("test-2", {"backend": "cpu"}, include_smoke=True)

    item = _smoke_item(client)
    assert item["verified_usable"] is None
    assert item["last_test_status"] == "failed"
    assert item["last_test_error"] == "CUDA out of memory"


# --- canonical id / alias -> source + revision propagation ----------------


def _catalogue_with_pinned_revision(monkeypatch, tmp_path):
    """Reload the packaged catalogue with a revision and alias pinned."""
    import json as _json
    from pathlib import Path as _Path

    from model_registry import load_catalogue

    data = _json.loads((_Path(app.__file__).parent / "config" / "models.json").read_text(encoding="utf-8"))
    for model in data["models"]:
        if model["id"] == "large-v3-turbo":
            model["revision"] = "rev123"
            model["aliases"] = list(model.get("aliases") or []) + ["lvt-alias"]
            model["default"] = True
    for model in data["models"]:
        if model["id"] != "large-v3-turbo":
            model["default"] = False
    path = tmp_path / "models.json"
    path.write_text(_json.dumps(data), encoding="utf-8")
    catalogue = load_catalogue(path)
    monkeypatch.setattr(app, "MODEL_CATALOGUE", catalogue)
    monkeypatch.setattr(app, "MODEL_DEFAULT_ENTRY", catalogue.resolve("large-v3-turbo"))
    return catalogue


def test_alias_and_canonical_id_request_the_same_source_and_revision(
    client, fake_worker, monkeypatch, tmp_path
):
    """Inventory, prefetch, production decode, and the probe must agree.

    Prefetch already uses ``entry.source``/``entry.revision`` (install.py:255-265);
    this pins the other three consumers.
    """
    import json as _json
    from pathlib import Path as _Path

    catalogue = _catalogue_with_pinned_revision(monkeypatch, tmp_path)
    canonical = catalogue.resolve("large-v3-turbo")
    assert catalogue.resolve("lvt-alias") is canonical
    assert canonical.revision == "rev123"

    # 1. Resolution helper: alias and canonical id agree.
    assert app.model_load_target("lvt-alias") == (canonical.source, "rev123")
    assert app.model_load_target("large-v3-turbo") == (canonical.source, "rev123")

    # 2. Production decoding requests that source + revision.
    captured = {}

    def _fake_spawn(cmd, env=None):
        captured["worker_args"] = _json.loads(_Path(cmd[2]).read_text(encoding="utf-8"))
        raise RuntimeError("stop-after-capture")

    monkeypatch.setattr(app, "_spawn_worker", _fake_spawn)
    with pytest.raises(Exception):
        app.transcribe_audio(
            "/tmp/nonexistent-audio.wav",
            language="en",
            model_size="lvt-alias",
            compute={"transcription": {"backend": "cpu"}},
        )
    assert captured["worker_args"]["model_size"] == canonical.source
    assert captured["worker_args"]["model_revision"] == "rev123"

    # 3. The smoke probe loads the same source + revision.
    probe_args = []

    def _probe(py_exe, env, args):
        probe_args.append(args)
        return {"status": "ok"}

    monkeypatch.setattr(app, "_launch_probe", _probe)
    app._run_compute_test_blocking("test-3", {"backend": "cpu"}, include_smoke=True)
    smoke = [c for c in probe_args if c.get("mode") == "whisper_smoke"]
    assert smoke[0]["model"] == canonical.source
    assert smoke[0]["model_revision"] == "rev123"
