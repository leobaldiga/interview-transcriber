"""Cache-first artifact resolution: no Hub round-trip for a complete snapshot.

Everything here runs against temporary cache trees, a fake ``huggingface_hub``
constants module, and fake ML modules. No GPU, no weights, no public network.
"""

import json
import os
import socket
import sys
import types
from pathlib import Path

import pytest

import model_artifacts
import whisper_worker
from model_artifacts import (
    ArtifactResolutionError,
    check_snapshot,
    hub_cache_dir,
    plan_model_load,
    repo_dir_name,
    resolve_snapshot,
)

SOURCE = "nectec/Pathumma-whisper-th-large-v3"
COMMIT = "0f1e2d3c4b5a69788796a5b4c3d2e1f009182736"


# --- fixtures ---------------------------------------------------------------


@pytest.fixture
def no_network(monkeypatch):
    """Any real socket connect during resolution is a test failure."""

    def _deny(*args, **kwargs):
        raise AssertionError("network access attempted during local resolution")

    monkeypatch.setattr(socket.socket, "connect", _deny, raising=False)
    monkeypatch.setattr(socket, "create_connection", _deny, raising=False)
    return _deny


@pytest.fixture
def fake_hub(monkeypatch, tmp_path):
    """Install a fake huggingface_hub whose cache/offline flags are test-owned."""

    def _install(cache=tmp_path / "hub", offline=False):
        hub = types.ModuleType("huggingface_hub")
        constants = types.ModuleType("huggingface_hub.constants")
        constants.HF_HUB_CACHE = str(cache)
        constants.HF_HUB_OFFLINE = offline
        hub.constants = constants
        monkeypatch.setitem(sys.modules, "huggingface_hub", hub)
        monkeypatch.setitem(sys.modules, "huggingface_hub.constants", constants)
        return Path(cache)

    return _install


def _make_snapshot(
    cache: Path,
    source: str = SOURCE,
    commit: str = COMMIT,
    ref: str | None = "main",
    files=("model.bin", "config.json", "tokenizer.json"),
    ref_target: str | None = None,
):
    repo = cache / repo_dir_name(source)
    snapshot = repo / "snapshots" / commit
    snapshot.mkdir(parents=True, exist_ok=True)
    for name in files:
        (snapshot / name).write_bytes(b"x")
    if ref:
        refp = repo / "refs" / Path(*ref.split("/"))
        refp.parent.mkdir(parents=True, exist_ok=True)
        refp.write_text(ref_target or commit, encoding="utf-8")
    return snapshot


# --- shared snapshot resolution --------------------------------------------


def test_repo_dir_name_matches_hub_layout():
    assert repo_dir_name(SOURCE) == "models--nectec--Pathumma-whisper-th-large-v3"


def test_resolve_default_ref_uses_refs_main(tmp_path):
    snap = _make_snapshot(tmp_path, ref="main")
    repo = tmp_path / repo_dir_name(SOURCE)
    resolved, commit, error = resolve_snapshot(repo, repo / "snapshots", None)
    assert error is None
    assert resolved == snap
    assert commit == COMMIT


def test_resolve_named_ref_and_pinned_commit(tmp_path):
    snap = _make_snapshot(tmp_path, ref="main")
    repo = tmp_path / repo_dir_name(SOURCE)
    (repo / "refs" / "v1.0").write_text(COMMIT, encoding="utf-8")
    resolved, commit, error = resolve_snapshot(repo, repo / "snapshots", "v1.0")
    assert (resolved, commit, error) == (snap, COMMIT, None)

    resolved, commit, error = resolve_snapshot(repo, repo / "snapshots", COMMIT)
    assert (resolved, commit, error) == (snap, COMMIT, None)


def test_unresolvable_revision_never_picks_another_snapshot(tmp_path):
    _make_snapshot(tmp_path, ref="main")
    (tmp_path / repo_dir_name(SOURCE) / "refs" / "main").unlink()
    repo = tmp_path / repo_dir_name(SOURCE)
    resolved, _commit, error = resolve_snapshot(repo, repo / "snapshots", None)
    assert resolved is None
    assert error["code"] == "REVISION_UNRESOLVED"


def test_check_snapshot_reports_broken_symlink(tmp_path):
    snap = tmp_path / "snap"
    snap.mkdir()
    (snap / "config.json").write_bytes(b"x")
    os.symlink(tmp_path / "gone.bin", snap / "model.bin")
    present, reason, missing = check_snapshot(snap)
    assert present is False
    assert reason == "broken_symlink"
    assert missing == ("model.bin",)


# --- cache path / offline source of truth ----------------------------------


def test_hub_cache_dir_prefers_worker_module(fake_hub, tmp_path):
    expected = fake_hub(cache=tmp_path / "worker-cache")
    path, origin = hub_cache_dir({})
    assert (path, origin) == (str(expected), "module")


def test_hub_cache_dir_falls_back_to_env(monkeypatch, tmp_path):
    monkeypatch.setitem(sys.modules, "huggingface_hub", None)
    monkeypatch.setitem(sys.modules, "huggingface_hub.constants", None)
    path, origin = hub_cache_dir({"HF_HUB_CACHE": str(tmp_path / "env-cache")})
    assert (path, origin) == (str(tmp_path / "env-cache"), "fallback")


def test_explicit_cache_dir_argument_beats_module(fake_hub, tmp_path):
    fake_hub(cache=tmp_path / "worker-cache")
    cache = _make_snapshot(tmp_path / "explicit")
    plan = plan_model_load(SOURCE, cache_dir=str(tmp_path / "explicit"))
    assert plan.is_local
    assert plan.local_dir == str(cache)
    assert plan.cache_origin == "argument"


# --- required behaviors -----------------------------------------------------


def test_complete_cached_snapshot_loads_without_network(no_network, fake_hub, tmp_path):
    expected = _make_snapshot(fake_hub(cache=tmp_path / "hub"))
    plan = plan_model_load(SOURCE)
    assert plan.is_local
    assert plan.policy == model_artifacts.POLICY_CACHE_HIT
    assert plan.local_dir == str(expected)
    assert plan.commit == COMMIT
    assert plan.load_target() == str(expected)
    # canonical identity stays separate from the artifact path
    meta = plan.as_metadata()
    assert meta["model_source"] == SOURCE
    assert meta["model_artifact_path"] == str(expected)
    assert meta["model_artifact"] == "cache"


def test_named_ref_and_pinned_commit_resolve_locally(no_network, fake_hub, tmp_path):
    expected = _make_snapshot(fake_hub(cache=tmp_path / "hub"), ref="v2")
    (tmp_path / "hub" / repo_dir_name(SOURCE) / "refs" / "v2").write_text(COMMIT, encoding="utf-8")
    for revision in ("v2", COMMIT):
        plan = plan_model_load(SOURCE, revision)
        assert plan.is_local, revision
        assert plan.local_dir == str(expected)


def test_missing_snapshot_goes_online_and_keeps_identity(fake_hub, tmp_path):
    fake_hub(cache=tmp_path / "hub")
    logs = []
    plan = plan_model_load(SOURCE, "v1", log=logs.append)
    assert plan.mode == "hub"
    assert plan.policy == model_artifacts.POLICY_CACHE_MISS_ONLINE
    assert plan.load_target() == SOURCE
    assert plan.source == SOURCE and plan.revision == "v1"
    assert any("online" in line for line in logs)


def test_incomplete_snapshot_goes_online_with_named_missing_file(fake_hub, tmp_path):
    _make_snapshot(fake_hub(cache=tmp_path / "hub"), files=("model.bin",))
    plan = plan_model_load(SOURCE)
    assert plan.mode == "hub"
    assert plan.policy == model_artifacts.POLICY_CACHE_INCOMPLETE_ONLINE
    assert "config.json" in plan.detail


def test_tokenizer_missing_is_not_treated_as_usable(fake_hub, tmp_path):
    _make_snapshot(fake_hub(cache=tmp_path / "hub"), files=("model.bin", "config.json"))
    plan = plan_model_load(SOURCE)
    assert plan.mode == "hub"
    assert plan.policy == model_artifacts.POLICY_TOKENIZER_MISSING_ONLINE
    assert "tokenizer.json" in plan.detail

    with pytest.raises(ArtifactResolutionError) as err:
        plan_model_load(SOURCE, offline=True)
    assert err.value.code == "MODEL_TOKENIZER_MISSING_OFFLINE"


def test_unresolved_revision_is_never_substituted(fake_hub, tmp_path):
    _make_snapshot(fake_hub(cache=tmp_path / "hub"))
    (tmp_path / "hub" / repo_dir_name(SOURCE) / "refs" / "main").unlink()
    plan = plan_model_load(SOURCE)
    assert plan.mode == "hub"
    assert plan.policy == model_artifacts.POLICY_REVISION_UNRESOLVED_ONLINE


def test_offline_cache_miss_fails_promptly(fake_hub, tmp_path):
    fake_hub(cache=tmp_path / "hub")
    with pytest.raises(ArtifactResolutionError) as err:
        plan_model_load(SOURCE, offline=True)
    assert err.value.code == "MODEL_CACHE_MISS_OFFLINE"
    assert "offline" in str(err.value)


def test_offline_honours_worker_module_flag(fake_hub, tmp_path):
    fake_hub(cache=tmp_path / "hub", offline=True)
    with pytest.raises(ArtifactResolutionError) as err:
        plan_model_load(SOURCE)
    assert err.value.code == "MODEL_CACHE_MISS_OFFLINE"


def test_broken_symlink_snapshot(fake_hub, tmp_path):
    snap = _make_snapshot(fake_hub(cache=tmp_path / "hub"), files=("config.json", "tokenizer.json"))
    os.symlink(tmp_path / "gone.bin", snap / "model.bin")
    plan = plan_model_load(SOURCE)
    assert plan.mode == "hub"
    assert plan.policy == model_artifacts.POLICY_CACHE_INCOMPLETE_ONLINE

    with pytest.raises(ArtifactResolutionError):
        plan_model_load(SOURCE, offline=True)


@pytest.mark.skipif(os.geteuid() == 0, reason="root bypasses permission bits")
def test_unreadable_cache_is_an_error_not_a_miss(fake_hub, tmp_path):
    cache = fake_hub(cache=tmp_path / "hub")
    repo = cache / repo_dir_name(SOURCE)
    repo.mkdir(parents=True)
    (repo / "snapshots").mkdir()
    os.chmod(repo, 0o000)
    try:
        with pytest.raises(ArtifactResolutionError) as err:
            plan_model_load(SOURCE)
        assert err.value.code == "MODEL_CACHE_UNREADABLE"
    finally:
        os.chmod(repo, 0o755)


def test_files_removed_after_resolution_surface_at_load(no_network, fake_hub, tmp_path):
    snap = _make_snapshot(fake_hub(cache=tmp_path / "hub"))
    plan = plan_model_load(SOURCE)
    assert plan.is_local
    (snap / "model.bin").unlink()
    # Re-resolving after the artifact vanished must report incomplete (online
    # path) rather than certifying a now-broken snapshot as usable.
    replanned = plan_model_load(SOURCE)
    assert replanned.mode == "hub"
    assert replanned.policy == model_artifacts.POLICY_CACHE_INCOMPLETE_ONLINE

    with pytest.raises(ArtifactResolutionError):
        plan_model_load(SOURCE, offline=True)


# --- worker integration -----------------------------------------------------


class _RecordingModel:
    def __init__(self, target, device, compute_type, **kwargs):
        self.target = target
        self.device = device
        self.compute_type = compute_type
        self.kwargs = kwargs
        self.calls = 0

    def transcribe(self, path, **kwargs):
        self.calls += 1
        segment = types.SimpleNamespace(text="hi", start=0.0, end=1.0, words=[])
        info = types.SimpleNamespace(language="th", language_probability=0.9, duration=10.0)
        return iter([segment]), info


class _BoomModel:
    def __init__(self, target, device, compute_type, **kwargs):
        raise RuntimeError("CUDA failed with error out of memory")


def _run_worker(monkeypatch, tmp_path, model_instance, model_size="tiny", revision=None):
    fake = types.ModuleType("faster_whisper")
    fake.WhisperModel = model_instance
    monkeypatch.setitem(sys.modules, "faster_whisper", fake)

    ct2 = types.ModuleType("ctranslate2")
    ct2.get_supported_compute_types = lambda device, device_index=0: ("float32", "int8")
    monkeypatch.setitem(sys.modules, "ctranslate2", ct2)

    monkeypatch.setattr(whisper_worker, "_get_audio_duration", lambda p: 10.0)
    monkeypatch.setattr(whisper_worker, "_run_silero_vad", lambda *a, **k: [])
    monkeypatch.setattr(whisper_worker, "_tool", lambda name: f"/usr/bin/{name}")
    monkeypatch.setattr(whisper_worker, "_extract_chunk", lambda *a: None)

    audio = tmp_path / "a.wav"
    audio.write_bytes(b"RIFF")
    args = {
        "audio_path": str(audio),
        "language": "th",
        "model_size": model_size,
        "device": "cpu",
        "compute_type": "int8",
    }
    if revision:
        args["model_revision"] = revision
    args_file = tmp_path / "args.json"
    result_file = tmp_path / "result.json"
    args_file.write_text(json.dumps(args), encoding="utf-8")
    monkeypatch.setattr(
        sys, "argv", ["whisper_worker.py", str(args_file), str(result_file), str(tmp_path / "s.ndjson")]
    )
    whisper_worker.main()
    return json.loads(result_file.read_text())


def test_worker_cache_hit_passes_local_dir(no_network, fake_hub, tmp_path, monkeypatch):
    expected = _make_snapshot(fake_hub(cache=tmp_path / "hub"), source="openai/whisper-tiny")
    recorded = {}

    def _factory(target, device, compute_type, **kwargs):
        model = _RecordingModel(target, device, compute_type, **kwargs)
        recorded["model"] = model
        return model

    result = _run_worker(monkeypatch, tmp_path, _factory, model_size="openai/whisper-tiny")
    assert result["status"] == "ok"
    assert recorded["model"].target == str(expected)
    assert result["execution"]["model_resolution"] == model_artifacts.POLICY_CACHE_HIT
    assert result["execution"]["model_source"] == "openai/whisper-tiny"
    assert result["execution"]["model_artifact_path"] == str(expected)


def test_worker_construction_error_is_not_a_download_trigger(no_network, fake_hub, tmp_path, monkeypatch):
    _make_snapshot(fake_hub(cache=tmp_path / "hub"), source="openai/whisper-tiny")
    with pytest.raises(SystemExit):
        _run_worker(monkeypatch, tmp_path, _BoomModel)
    result = json.loads((tmp_path / "result.json").read_text())
    assert result["status"] == "error"
    assert "out of memory" in result["payload"]


def test_worker_offline_cache_miss_is_actionable(fake_hub, tmp_path, monkeypatch):
    fake_hub(cache=tmp_path / "hub", offline=True)
    with pytest.raises(SystemExit):
        _run_worker(monkeypatch, tmp_path, _RecordingModel)
    result = json.loads((tmp_path / "result.json").read_text())
    assert result["status"] == "error"
    assert result["code"] == "MODEL_CACHE_MISS_OFFLINE"
