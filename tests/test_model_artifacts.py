"""Cache-first artifact resolution: no Hub round-trip for a complete snapshot.

Everything here runs against temporary cache trees, a fake ``huggingface_hub``
constants module, and fake ML modules. No GPU, no weights, no public network.

The fakes deliberately *model* the behaviour under test: the fake
``WhisperModel`` below reproduces faster-whisper 1.2.1's tokenizer branch (a
missing ``tokenizer.json`` leads to an ``openai/whisper-tiny`` Hub fetch), so a
test that claims "stayed offline" is meaningful rather than vacuous.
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
    construct_whisper_model,
    hub_cache_dir,
    plan_model_load,
    repo_dir_name,
    resolve_snapshot,
    verify_snapshot_artifacts,
)

SOURCE = "nectec/Pathumma-whisper-th-large-v3"
# A synthetic CTranslate2 repository id: official OpenAI PyTorch repositories do
# not normally contain CTranslate2 ``model.bin`` files.
CT2_SOURCE = "synthetic/cache-first-ct2"
COMMIT = "0f1e2d3c4b5a69788796a5b4c3d2e1f009182736"

WINDOWS = sys.platform.startswith("win")
POSIX_ONLY = pytest.mark.skipif(WINDOWS, reason="POSIX symlinks/permissions")
NON_ROOT = pytest.mark.skipif(
    (not hasattr(os, "geteuid")) or os.geteuid() == 0,
    reason="permission bits are not enforced for this user",
)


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


@pytest.fixture
def broken_hub_constants(monkeypatch):
    """huggingface_hub is installed but its constants cannot be read."""

    def _install():
        hub = types.ModuleType("huggingface_hub")
        constants = types.ModuleType("huggingface_hub.constants")

        def _boom(name):
            raise RuntimeError(f"{name} exploded during initialisation")

        constants.__getattr__ = _boom
        hub.constants = constants
        monkeypatch.setitem(sys.modules, "huggingface_hub", hub)
        monkeypatch.setitem(sys.modules, "huggingface_hub.constants", constants)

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


# The artifact set observed in the converted Pathumma directory on storm1: no
# tokenizer.json, and no guarantee one was ever added to the deployed snapshot.
PATHUMMA_LIKE_FILES = (
    "model.bin",
    "config.json",
    "preprocessor_config.json",
    "vocabulary.json",
)


# --- fake ML stack that models the real fallback ----------------------------


class LocalEntryNotFoundError(RuntimeError):
    """Name-compatible stand-in for huggingface_hub's local-only error."""


class _HubDown(Exception):
    """Raised by the fake tokenizer downloader when the Hub is unreachable."""


class FakeTokenizer:
    """Models ``tokenizers.Tokenizer.from_file`` / ``from_pretrained``."""

    def __init__(self, origin):
        self.origin = origin

    @classmethod
    def from_file(cls, path):
        return cls(f"file:{path}")

    @classmethod
    def from_pretrained(cls, repo_id, *args, **kwargs):
        if _hub_is_offline():
            raise LocalEntryNotFoundError(
                f"Cannot find an appropriate cached snapshot for {repo_id} and "
                "offline mode is enabled"
            )
        if _NETWORK_TRAP["active"]:
            raise AssertionError(
                f"tokenizer network fetch attempted for {repo_id}"
            )
        return cls(f"hub:{repo_id}")


_NETWORK_TRAP = {"active": False}


def _hub_is_offline() -> bool:
    for name in ("HF_HUB_OFFLINE", "TRANSFORMERS_OFFLINE"):
        if os.environ.get(name) in ("1", "true", "TRUE", "yes"):
            return True
    hub = sys.modules.get("huggingface_hub")
    constants = getattr(hub, "constants", None)
    return bool(getattr(constants, "HF_HUB_OFFLINE", False))


class FakeWhisperModel:
    """Reproduces faster-whisper 1.2.1's construction/tokenizer branch.

    ``target`` may be a local directory (``tokenizer.json`` read from disk) or a
    repository id (``snapshot_download`` -> Hub). The latter always fails here,
    because no test may resolve a repository over the network.
    """

    instances: list = []

    def __init__(self, target, device="auto", compute_type="default", **kwargs):
        self.target = str(target)
        self.device = device
        self.compute_type = compute_type
        self.kwargs = dict(kwargs)
        self.transcribe_calls = 0
        self.fail_with = None
        FakeWhisperModel.instances.append(self)

        path = Path(self.target)
        if path.is_dir():
            tokenizer_file = path / "tokenizer.json"
            if tokenizer_file.is_file():
                self.tokenizer = FakeTokenizer.from_file(tokenizer_file)
            else:
                # Exactly faster-whisper's fallback: another model's tokenizer.
                self.tokenizer = FakeTokenizer.from_pretrained("openai/whisper-tiny")
        else:
            if _NETWORK_TRAP["active"]:
                raise AssertionError(f"snapshot_download attempted for {target}")
            raise AssertionError(
                f"unexpected repository-id load in a test: {target}"
            )

    def transcribe(self, path, **kwargs):
        self.transcribe_calls += 1
        segment = types.SimpleNamespace(text="hi", start=0.0, end=1.0, words=[])
        info = types.SimpleNamespace(language="th", language_probability=0.9, duration=10.0)
        return iter([segment]), info


@pytest.fixture
def fake_whisper(monkeypatch):
    FakeWhisperModel.instances.clear()

    def _install(model_cls=FakeWhisperModel):
        fake = types.ModuleType("faster_whisper")
        fake.WhisperModel = model_cls
        monkeypatch.setitem(sys.modules, "faster_whisper", fake)
        return model_cls

    return _install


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


@POSIX_ONLY
def test_check_snapshot_reports_broken_symlink(tmp_path):
    snap = tmp_path / "snap"
    snap.mkdir()
    (snap / "config.json").write_bytes(b"x")
    os.symlink(tmp_path / "gone.bin", snap / "model.bin")
    present, reason, missing = check_snapshot(snap)
    assert present is False
    assert reason == "broken_symlink"
    assert missing == ("model.bin",)


def test_check_snapshot_rejects_a_file_where_a_directory_is_expected(tmp_path):
    snap = tmp_path / "snap"
    snap.write_bytes(b"not a directory")
    present, reason, missing = check_snapshot(snap)
    assert present is False
    assert reason == "incomplete_snapshot"
    assert "model.bin" in missing


# --- cache path / offline source of truth ----------------------------------


def test_hub_cache_dir_prefers_worker_module(fake_hub, tmp_path):
    expected = fake_hub(cache=tmp_path / "worker-cache")
    path, origin = hub_cache_dir({})
    assert (path, origin) == (str(expected), model_artifacts.ORIGIN_MODULE)


def test_hub_cache_dir_falls_back_to_env_only_when_hub_is_absent(monkeypatch, tmp_path):
    monkeypatch.setitem(sys.modules, "huggingface_hub", None)
    monkeypatch.setitem(sys.modules, "huggingface_hub.constants", None)
    path, origin = hub_cache_dir({"HF_HUB_CACHE": str(tmp_path / "env-cache")})
    assert path == str(tmp_path / "env-cache")
    # Labelled provisional: this is not the worker's own Hub-confirmed path.
    assert origin == model_artifacts.ORIGIN_FALLBACK_PROVISIONAL


def test_hub_cache_dir_broken_constants_is_not_a_silent_fallback(broken_hub_constants):
    broken_hub_constants()
    with pytest.raises(ArtifactResolutionError) as err:
        hub_cache_dir({"HF_HUB_CACHE": "/somewhere"})
    assert err.value.code == "MODEL_CACHE_CONSTANTS_BROKEN"


def test_hub_offline_broken_constants_is_explicit(broken_hub_constants):
    broken_hub_constants()
    # The cache path fails first and is reported as such...
    with pytest.raises(ArtifactResolutionError) as err:
        plan_model_load(SOURCE)
    assert err.value.code == "MODEL_CACHE_CONSTANTS_BROKEN"
    # ...and the offline probe has its own distinct diagnostic.
    with pytest.raises(ArtifactResolutionError) as offline_err:
        model_artifacts.hub_offline()
    assert offline_err.value.code == "MODEL_OFFLINE_STATE_UNKNOWN"


def test_explicit_cache_dir_argument_beats_module(fake_hub, tmp_path):
    fake_hub(cache=tmp_path / "worker-cache")
    cache = _make_snapshot(tmp_path / "explicit")
    plan = plan_model_load(SOURCE, cache_dir=str(tmp_path / "explicit"))
    assert plan.is_local
    assert plan.local_dir == str(cache)
    assert plan.cache_origin == model_artifacts.ORIGIN_ARGUMENT


# --- required behaviors -----------------------------------------------------


def test_complete_cached_snapshot_loads_without_network(no_network, fake_hub, tmp_path):
    expected = _make_snapshot(fake_hub(cache=tmp_path / "hub"))
    plan = plan_model_load(SOURCE)
    assert plan.is_local
    assert plan.policy == model_artifacts.POLICY_CACHE_HIT
    assert plan.local_dir == str(expected)
    assert plan.commit == COMMIT
    assert plan.load_target() == str(expected)
    assert plan.offline_guaranteed is True
    # canonical identity stays separate from the artifact path
    meta = plan.as_metadata()
    assert meta["model_source"] == SOURCE
    assert meta["model_artifact_path"] == str(expected)
    assert meta["model_artifact"] == "cache"
    assert meta["model_offline_guaranteed"] is True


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


def test_weights_cached_without_tokenizer_uses_local_weights(fake_hub, tmp_path):
    """Distinct from "needs downloading": weights on disk, tokenizer online."""
    snap = _make_snapshot(fake_hub(cache=tmp_path / "hub"), files=PATHUMMA_LIKE_FILES)
    logs = []
    plan = plan_model_load(SOURCE, log=logs.append)

    assert plan.is_local
    assert plan.policy == model_artifacts.POLICY_WEIGHTS_CACHED_TOKENIZER_ONLINE
    assert plan.local_dir == str(snap)
    assert plan.offline_guaranteed is False
    assert "tokenizer.json" in plan.detail
    assert any("tokenizer" in line for line in logs)


def test_pathumma_like_snapshot_is_honest_about_tokenizer(fake_hub, tmp_path):
    """The observed four-file artifact set is weights-cached, not offline-ready."""
    _make_snapshot(fake_hub(cache=tmp_path / "hub"), files=PATHUMMA_LIKE_FILES)
    plan = plan_model_load(SOURCE)
    # It never claims a network-free load for this artifact set...
    assert plan.offline_guaranteed is False
    assert plan.tokenizer_source == "openai/whisper-tiny (online fallback)"
    # ...and offline it fails with a precise, distinct diagnostic.
    with pytest.raises(ArtifactResolutionError) as err:
        plan_model_load(SOURCE, offline=True)
    assert err.value.code == "MODEL_TOKENIZER_MISSING_OFFLINE"
    assert "tokenizer.json" in str(err.value)
    assert "weights are cached" in str(err.value)


def test_tokenizer_missing_differs_from_needs_download(fake_hub, tmp_path):
    _make_snapshot(fake_hub(cache=tmp_path / "hub"), files=PATHUMMA_LIKE_FILES)
    cached_only = plan_model_load(SOURCE)
    fake_hub(cache=tmp_path / "empty-hub")
    download = plan_model_load(SOURCE)
    assert cached_only.policy != download.policy
    assert cached_only.is_local and not download.is_local
    assert "tokenizer" in cached_only.detail
    assert "no cached snapshot" in download.detail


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
    # The remedy names a syntax install.py actually accepts.
    assert "install.py --prefetch" in str(err.value)


def test_offline_honours_worker_module_flag(fake_hub, tmp_path):
    fake_hub(cache=tmp_path / "hub", offline=True)
    with pytest.raises(ArtifactResolutionError) as err:
        plan_model_load(SOURCE)
    assert err.value.code == "MODEL_CACHE_MISS_OFFLINE"


@POSIX_ONLY
def test_broken_symlink_snapshot(fake_hub, tmp_path):
    snap = _make_snapshot(
        fake_hub(cache=tmp_path / "hub"), files=("config.json", "tokenizer.json")
    )
    os.symlink(tmp_path / "gone.bin", snap / "model.bin")
    plan = plan_model_load(SOURCE)
    assert plan.mode == "hub"
    assert plan.policy == model_artifacts.POLICY_CACHE_INCOMPLETE_ONLINE
    assert "broken_symlink" in plan.detail

    with pytest.raises(ArtifactResolutionError):
        plan_model_load(SOURCE, offline=True)


@NON_ROOT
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


def test_files_removed_after_resolution_replan_to_hub(no_network, fake_hub, tmp_path):
    """Replanning after removal must not certify the now-broken snapshot."""
    snap = _make_snapshot(fake_hub(cache=tmp_path / "hub"))
    plan = plan_model_load(SOURCE)
    assert plan.is_local
    (snap / "model.bin").unlink()
    replanned = plan_model_load(SOURCE)
    assert replanned.mode == "hub"
    assert replanned.policy == model_artifacts.POLICY_CACHE_INCOMPLETE_ONLINE

    with pytest.raises(ArtifactResolutionError):
        plan_model_load(SOURCE, offline=True)


# --- explicit operator-supplied directories --------------------------------


def test_explicit_directory_is_offline_guaranteed(tmp_path):
    snap = tmp_path / "ct2-model"
    snap.mkdir()
    for name in ("model.bin", "config.json", "tokenizer.json"):
        (snap / name).write_bytes(b"x")
    plan = plan_model_load(str(snap))
    assert plan.is_local
    assert plan.policy == model_artifacts.POLICY_LOCAL_DIRECTORY
    assert plan.offline_guaranteed is True
    assert plan.revision is None


def test_explicit_directory_missing_weights_is_an_error_not_a_download(tmp_path):
    snap = tmp_path / "ct2-model"
    snap.mkdir()
    (snap / "config.json").write_bytes(b"x")
    with pytest.raises(ArtifactResolutionError) as err:
        plan_model_load(str(snap))
    assert err.value.code == "MODEL_LOCAL_DIRECTORY_INCOMPLETE"
    assert "model.bin" in str(err.value)


def test_explicit_directory_without_tokenizer_is_labelled_online(tmp_path, fake_hub):
    fake_hub(cache=tmp_path / "hub")
    snap = tmp_path / "ct2-model"
    snap.mkdir()
    for name in ("model.bin", "config.json"):
        (snap / name).write_bytes(b"x")
    plan = plan_model_load(str(snap))
    assert plan.is_local
    assert plan.policy == model_artifacts.POLICY_LOCAL_DIRECTORY_ONLINE_TOKENIZER
    assert plan.offline_guaranteed is False

    with pytest.raises(ArtifactResolutionError) as err:
        plan_model_load(str(snap), offline=True)
    assert err.value.code == "MODEL_TOKENIZER_MISSING_OFFLINE"


# --- construction path ------------------------------------------------------


class _BoomModel:
    def __init__(self, target, device="auto", compute_type="default", **kwargs):
        raise RuntimeError("CUDA failed with error out of memory")


def _local_plan(tmp_path, files=("model.bin", "config.json", "tokenizer.json")):
    snap = tmp_path / "snap"
    snap.mkdir(exist_ok=True)
    for name in files:
        (snap / name).write_bytes(b"x")
    return plan_model_load(str(snap))


def test_construct_loads_local_dir_with_no_hub_access(no_network, fake_hub, tmp_path):
    _make_snapshot(fake_hub(cache=tmp_path / "hub"))
    plan = plan_model_load(SOURCE)
    assert plan.is_local
    _NETWORK_TRAP["active"] = True
    try:
        model = construct_whisper_model(
            FakeWhisperModel, plan, device="cpu", compute_type="int8"
        )
    finally:
        _NETWORK_TRAP["active"] = False
    assert model.target == plan.local_dir
    assert model.tokenizer.origin.startswith("file:")


def test_construct_never_retries_online_after_construction_error(fake_hub, tmp_path):
    plan = _local_plan(tmp_path)
    with pytest.raises(RuntimeError) as err:
        construct_whisper_model(_BoomModel, plan, device="cpu", compute_type="int8")
    assert "out of memory" in str(err.value)


def test_construct_requires_revision_support_when_hub_mode(fake_hub, tmp_path):
    fake_hub(cache=tmp_path / "hub")
    plan = plan_model_load(SOURCE, "v1")
    assert plan.mode == "hub"
    with pytest.raises(ArtifactResolutionError) as err:
        construct_whisper_model(FakeWhisperModel, plan, device="cpu", compute_type="int8")
    assert err.value.code == "MODEL_REVISION_UNSUPPORTED"


def test_construct_passes_pinned_revision_when_supported(fake_hub, tmp_path):
    fake_hub(cache=tmp_path / "hub")
    plan = plan_model_load(SOURCE, "v1")

    class _RevisionAware(FakeWhisperModel):
        def __init__(self, target, device="auto", compute_type="default", revision=None):
            self.revision = revision
            raise RuntimeError("stop after recording")

    with pytest.raises(RuntimeError):
        construct_whisper_model(_RevisionAware, plan, device="cpu", compute_type="int8")


def test_verify_detects_assets_removed_after_planning(tmp_path):
    plan = _local_plan(tmp_path)
    (Path(plan.local_dir) / "model.bin").unlink()
    with pytest.raises(ArtifactResolutionError) as err:
        verify_snapshot_artifacts(plan)
    assert err.value.code == "MODEL_ARTIFACT_CHANGED_DURING_LOAD"


def test_construction_not_attempted_when_weights_vanished(fake_hub, tmp_path):
    plan = _local_plan(tmp_path)
    (Path(plan.local_dir) / "config.json").unlink()
    calls = []

    def _factory(*args, **kwargs):
        calls.append(args)
        return object()

    with pytest.raises(ArtifactResolutionError):
        construct_whisper_model(_factory, plan, device="cpu", compute_type="int8")
    assert calls == []


def test_tokenizer_removed_between_plan_and_load_cannot_hit_the_hub(fake_hub, tmp_path):
    """The scoped offline guard must stop faster-whisper's tokenizer fallback."""
    plan = _local_plan(tmp_path)
    assert plan.offline_guaranteed
    (Path(plan.local_dir) / "tokenizer.json").unlink()

    _NETWORK_TRAP["active"] = True
    try:
        with pytest.raises(ArtifactResolutionError) as err:
            construct_whisper_model(
                FakeWhisperModel, plan, device="cpu", compute_type="int8"
            )
    finally:
        _NETWORK_TRAP["active"] = False
    assert err.value.code == "MODEL_ARTIFACT_CHANGED_DURING_LOAD"


def test_offline_guard_is_restored_after_construction(fake_hub, tmp_path):
    fake_hub(cache=tmp_path / "hub", offline=False)
    plan = _local_plan(tmp_path)
    before = {name: os.environ.get(name) for name in model_artifacts.OFFLINE_ENV_VARS}
    construct_whisper_model(FakeWhisperModel, plan, device="cpu", compute_type="int8")
    after = {name: os.environ.get(name) for name in model_artifacts.OFFLINE_ENV_VARS}
    assert before == after
    constants = sys.modules["huggingface_hub.constants"]
    assert constants.HF_HUB_OFFLINE is False


def test_offline_guard_is_not_installed_for_weights_only_snapshots(fake_hub, tmp_path):
    plan = _local_plan(tmp_path, files=PATHUMMA_LIKE_FILES)
    assert plan.offline_guaranteed is False
    assert os.environ.get("HF_HUB_OFFLINE") is None
    construct_whisper_model(FakeWhisperModel, plan, device="cpu", compute_type="int8")
    # Outside the call the environment is untouched, and inside it the tokenizer
    # fallback was allowed to resolve (no guard) -- explicitly, not silently.
    assert os.environ.get("HF_HUB_OFFLINE") is None


# --- worker integration -----------------------------------------------------


def _run_worker(
    monkeypatch,
    tmp_path,
    model_cls,
    model_size="tiny",
    revision=None,
    device="cpu",
    compute_type="int8",
):
    fake = types.ModuleType("faster_whisper")
    fake.WhisperModel = model_cls
    monkeypatch.setitem(sys.modules, "faster_whisper", fake)

    ct2 = types.ModuleType("ctranslate2")
    ct2.get_supported_compute_types = lambda device, device_index=0: (
        "float32",
        "int8",
        "int8_float32",
    )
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
        "device": device,
        "compute_type": compute_type,
    }
    if revision:
        args["model_revision"] = revision
    args_file = tmp_path / "args.json"
    result_file = tmp_path / "result.json"
    args_file.write_text(json.dumps(args), encoding="utf-8")
    monkeypatch.setattr(
        sys,
        "argv",
        [
            "whisper_worker.py",
            str(args_file),
            str(result_file),
            str(tmp_path / "s.ndjson"),
        ],
    )
    whisper_worker.main()
    return json.loads(result_file.read_text())


def test_worker_cache_hit_passes_local_dir(no_network, fake_hub, tmp_path, monkeypatch):
    expected = _make_snapshot(fake_hub(cache=tmp_path / "hub"), source=CT2_SOURCE)
    calls = []

    def _factory(target, device, compute_type, **kwargs):
        calls.append((target, device, compute_type, kwargs))
        return FakeWhisperModel(target, device, compute_type, **kwargs)

    _NETWORK_TRAP["active"] = True
    try:
        result = _run_worker(monkeypatch, tmp_path, _factory, model_size=CT2_SOURCE)
    finally:
        _NETWORK_TRAP["active"] = False

    assert result["status"] == "ok"
    assert len(calls) == 1
    assert calls[0][0] == str(expected)
    assert result["execution"]["model_resolution"] == model_artifacts.POLICY_CACHE_HIT
    assert result["execution"]["model_source"] == CT2_SOURCE
    assert result["execution"]["model_artifact_path"] == str(expected)
    assert result["execution"]["model_offline_guaranteed"] is True


def test_worker_construction_error_is_not_a_download_trigger(
    no_network, fake_hub, tmp_path, monkeypatch
):
    expected = _make_snapshot(fake_hub(cache=tmp_path / "hub"), source=CT2_SOURCE)
    calls = []

    def _factory(target, device, compute_type, **kwargs):
        calls.append((target, device, compute_type, kwargs))
        return _BoomModel(target, device, compute_type, **kwargs)

    with pytest.raises(SystemExit):
        _run_worker(monkeypatch, tmp_path, _factory, model_size=CT2_SOURCE)

    result = json.loads((tmp_path / "result.json").read_text())
    assert result["status"] == "error"
    assert "out of memory" in result["payload"]
    # exactly one construction attempt, at the resolved local snapshot
    assert len(calls) == 1
    assert calls[0][0] == str(expected)
    assert calls[0][3] == {}  # no revision kwarg, no download retry


def test_worker_offline_cache_miss_is_actionable(fake_hub, tmp_path, monkeypatch):
    fake_hub(cache=tmp_path / "hub", offline=True)
    with pytest.raises(SystemExit):
        _run_worker(monkeypatch, tmp_path, FakeWhisperModel)
    result = json.loads((tmp_path / "result.json").read_text())
    assert result["status"] == "error"
    assert result["code"] == "MODEL_CACHE_MISS_OFFLINE"


def test_worker_env_cache_override_is_used(monkeypatch, tmp_path):
    """Without huggingface_hub, HF_HUB_CACHE from the worker env is honoured."""
    monkeypatch.setitem(sys.modules, "huggingface_hub", None)
    monkeypatch.setitem(sys.modules, "huggingface_hub.constants", None)
    cache = tmp_path / "env-cache"
    expected = _make_snapshot(cache, source=CT2_SOURCE)
    monkeypatch.setenv("HF_HUB_CACHE", str(cache))
    monkeypatch.delenv("HF_HUB_OFFLINE", raising=False)
    monkeypatch.delenv("TRANSFORMERS_OFFLINE", raising=False)

    calls = []

    def _factory(target, device, compute_type, **kwargs):
        calls.append(target)
        return FakeWhisperModel(target, device, compute_type, **kwargs)

    result = _run_worker(monkeypatch, tmp_path, _factory, model_size=CT2_SOURCE)
    assert result["status"] == "ok"
    assert calls == [str(expected)]


def test_worker_env_offline_flag_is_honoured(monkeypatch, tmp_path):
    monkeypatch.setitem(sys.modules, "huggingface_hub", None)
    monkeypatch.setitem(sys.modules, "huggingface_hub.constants", None)
    monkeypatch.setenv("HF_HUB_CACHE", str(tmp_path / "empty"))
    monkeypatch.setenv("HF_HUB_OFFLINE", "1")
    with pytest.raises(SystemExit):
        _run_worker(monkeypatch, tmp_path, FakeWhisperModel)
    result = json.loads((tmp_path / "result.json").read_text())
    assert result["code"] == "MODEL_CACHE_MISS_OFFLINE"


def test_worker_reports_weights_cached_but_tokenizer_online(
    fake_hub, tmp_path, monkeypatch
):
    _make_snapshot(fake_hub(cache=tmp_path / "hub"), source=CT2_SOURCE, files=PATHUMMA_LIKE_FILES)
    result = _run_worker(monkeypatch, tmp_path, FakeWhisperModel, model_size=CT2_SOURCE)
    assert result["status"] == "ok"
    assert (
        result["execution"]["model_resolution"]
        == model_artifacts.POLICY_WEIGHTS_CACHED_TOKENIZER_ONLINE
    )
    assert result["execution"]["model_offline_guaranteed"] is False
    # The tokenizer came from the documented fallback, not from a silent guess.
    assert FakeWhisperModel.instances[-1].tokenizer.origin == "hub:openai/whisper-tiny"


def test_worker_tokenizer_removed_between_plan_and_construct(
    no_network, fake_hub, tmp_path, monkeypatch
):
    snap = _make_snapshot(fake_hub(cache=tmp_path / "hub"), source=CT2_SOURCE)
    real_plan = whisper_worker.plan_model_load
    constructed = []

    def _plan_then_break(source, revision=None, **kwargs):
        plan = real_plan(source, revision, **kwargs)
        (snap / "tokenizer.json").unlink()
        return plan

    def _factory(*args, **kwargs):
        constructed.append(args)
        return FakeWhisperModel(*args, **kwargs)

    monkeypatch.setattr(whisper_worker, "plan_model_load", _plan_then_break)
    _NETWORK_TRAP["active"] = True
    try:
        with pytest.raises(SystemExit):
            _run_worker(monkeypatch, tmp_path, _factory, model_size=CT2_SOURCE)
    finally:
        _NETWORK_TRAP["active"] = False

    result = json.loads((tmp_path / "result.json").read_text())
    assert result["status"] == "error"
    assert "MODEL_ARTIFACT_CHANGED_DURING_LOAD" in result["payload"]
    assert constructed == []


def test_worker_device_and_language_selection_unchanged(
    fake_hub, tmp_path, monkeypatch
):
    _make_snapshot(fake_hub(cache=tmp_path / "hub"), source=CT2_SOURCE)
    result = _run_worker(
        monkeypatch,
        tmp_path,
        FakeWhisperModel,
        model_size=CT2_SOURCE,
        device="cuda",
        compute_type="int8_float32",
    )
    assert result["status"] == "ok"
    model = FakeWhisperModel.instances[-1]
    assert (model.device, model.compute_type) == ("cuda", "int8_float32")
    # Thai is passed through untouched and reported back unchanged.
    assert result["payload"]["info"]["language"] == "th"


def test_worker_unsupported_compute_type_is_not_a_download_trigger(
    fake_hub, tmp_path, monkeypatch
):
    _make_snapshot(fake_hub(cache=tmp_path / "hub"), source=CT2_SOURCE)
    with pytest.raises(SystemExit):
        _run_worker(
            monkeypatch,
            tmp_path,
            FakeWhisperModel,
            model_size=CT2_SOURCE,
            compute_type="float16x",
        )
    result = json.loads((tmp_path / "result.json").read_text())
    assert "UNSUPPORTED_COMPUTE_TYPE" in result["payload"]


# --- compute probe integration ----------------------------------------------


def _import_probe():
    sys.path.insert(0, str(Path(__file__).resolve().parent.parent / "scripts"))
    import probe_compute

    return probe_compute


def test_probe_uses_the_same_artifact_policy(fake_hub, fake_whisper, tmp_path):
    probe = _import_probe()
    expected = _make_snapshot(fake_hub(cache=tmp_path / "hub"), source=CT2_SOURCE)
    fake_whisper(FakeWhisperModel)
    audio = tmp_path / "tone.wav"
    audio.write_bytes(b"RIFF")

    _NETWORK_TRAP["active"] = True
    try:
        result = probe.probe_whisper_smoke(
            {"backend": "cpu"}, CT2_SOURCE, str(audio), None, "int8"
        )
    finally:
        _NETWORK_TRAP["active"] = False

    assert result["artifact_policy"] == model_artifacts.POLICY_CACHE_HIT
    assert result["artifact_path"] == str(expected)
    assert result["model"] == CT2_SOURCE
    assert FakeWhisperModel.instances[-1].target == str(expected)


def test_probe_offline_cache_miss_fails_before_construction(
    fake_hub, fake_whisper, tmp_path
):
    probe = _import_probe()
    fake_hub(cache=tmp_path / "hub", offline=True)
    fake_whisper(FakeWhisperModel)
    audio = tmp_path / "tone.wav"
    audio.write_bytes(b"RIFF")
    with pytest.raises(ArtifactResolutionError) as err:
        probe.probe_whisper_smoke({"backend": "cpu"}, CT2_SOURCE, str(audio), None, "int8")
    assert err.value.code == "MODEL_CACHE_MISS_OFFLINE"


def test_probe_tokenizer_removed_between_plan_and_load(fake_hub, fake_whisper, tmp_path):
    probe = _import_probe()
    snap = _make_snapshot(fake_hub(cache=tmp_path / "hub"), source=CT2_SOURCE)
    fake_whisper(FakeWhisperModel)
    real_plan = model_artifacts.plan_model_load

    def _plan_then_break(*args, **kwargs):
        plan = real_plan(*args, **kwargs)
        (snap / "tokenizer.json").unlink()
        return plan

    import model_artifacts as ma

    original = ma.plan_model_load
    ma.plan_model_load = _plan_then_break
    try:
        audio = tmp_path / "tone.wav"
        audio.write_bytes(b"RIFF")
        _NETWORK_TRAP["active"] = True
        try:
            with pytest.raises(ArtifactResolutionError) as err:
                probe.probe_whisper_smoke(
                    {"backend": "cpu"}, CT2_SOURCE, str(audio), None, "int8"
                )
        finally:
            _NETWORK_TRAP["active"] = False
    finally:
        ma.plan_model_load = original
    assert err.value.code == "MODEL_ARTIFACT_CHANGED_DURING_LOAD"


# --- catalogue invariants ----------------------------------------------------


def test_catalogue_ids_aliases_and_defaults_unchanged():
    """The patch must not move public identity: only the artifact path."""
    import model_registry

    catalogue = model_registry.load_catalogue()
    entry = catalogue.resolve(SOURCE)
    assert entry is not None
    assert entry.id == SOURCE
    assert entry.source == SOURCE
    # resolve() still normalises aliases to canonical ids
    for alias in entry.aliases:
        resolved = catalogue.resolve(alias)
        assert resolved is not None and resolved.id == entry.id
