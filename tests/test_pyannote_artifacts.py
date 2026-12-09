import hashlib
import json
import sys
import types
from contextlib import nullcontext
from hashlib import sha1
from pathlib import Path

import pytest
import yaml

REPO_ROOT = Path(__file__).resolve().parent.parent
if str(REPO_ROOT) not in sys.path:
    sys.path.insert(0, str(REPO_ROOT))
if str(REPO_ROOT / "scripts") not in sys.path:
    sys.path.insert(0, str(REPO_ROOT / "scripts"))

import diarize_worker
import pyannote_artifacts as artifacts
import probe_compute


PIPELINE_ID = "pyannote/speaker-diarization-3.1"
SEGMENTATION_ID = "pyannote/segmentation-3.0@seg-revision"
EMBEDDING_ID = "pyannote/wespeaker-voxceleb-resnet34-LM@embed-revision"


def _snapshot(cache, identity, *, revision="main", files=None):
    repo, _, requested_revision = identity.partition("@")
    revision = requested_revision or revision
    root = cache / f"models--{repo.replace('/', '--')}"
    commit = sha1(f"{repo}@{revision}".encode()).hexdigest()
    (root / "refs").mkdir(parents=True, exist_ok=True)
    (root / "refs" / revision).write_text(commit, encoding="utf-8")
    directory = root / "snapshots" / commit
    directory.mkdir(parents=True, exist_ok=True)
    for name, content in (files or {}).items():
        (directory / name).write_bytes(content)
    return directory


def _complete_cache(cache, *, pipeline_revision="main"):
    pipeline_config = {
        "version": "3.1.0",
        "pipeline": {
            "name": artifacts.PIPELINE_NAME,
            "params": {
                "clustering": "AgglomerativeClustering",
                "embedding": EMBEDDING_ID,
                "embedding_batch_size": 32,
                "embedding_exclude_overlap": True,
                "segmentation": SEGMENTATION_ID,
                "segmentation_batch_size": 32,
            },
        },
        "params": {
            "segmentation": {"min_duration_off": 0.0},
            "clustering": {"min_cluster_size": 8},
        },
    }
    pipeline_dir = _snapshot(
        cache,
        PIPELINE_ID,
        revision=pipeline_revision,
        files={"config.yaml": yaml.safe_dump(pipeline_config).encode()},
    )
    segmentation_dir = _snapshot(
        cache,
        SEGMENTATION_ID,
        files={
            "config.yaml": b"architecture: segmentation\n",
            "pytorch_model.bin": b"segmentation",
        },
    )
    embedding_dir = _snapshot(
        cache,
        EMBEDDING_ID,
        files={
            "config.yaml": b"architecture: embedding\n",
            "pytorch_model.bin": b"embedding",
        },
    )
    return pipeline_dir, segmentation_dir, embedding_dir


class _NetworkTrapPipeline:
    calls = []
    network_calls = []
    loaded_config = None
    nested_paths = []
    returned = object()
    fail = False

    @classmethod
    def from_pretrained(cls, source, *, use_auth_token=None):
        cls.calls.append((source, use_auth_token))
        if not Path(source).is_file():
            cls.network_calls.append(("pipeline", source))
            return cls.returned

        import yaml

        config = yaml.safe_load(Path(source).read_text(encoding="utf-8"))
        cls.loaded_config = config
        cls.nested_paths = []
        params = config["pipeline"]["params"]
        params.setdefault("use_auth_token", use_auth_token)
        for key in artifacts.MODEL_PARAMS:
            model_config = params[key]
            if not isinstance(model_config, dict):
                cls.network_calls.append((key, model_config))
                continue
            model_config.setdefault("use_auth_token", use_auth_token)
            checkpoint = Path(model_config["checkpoint"])
            if not checkpoint.is_file():
                cls.network_calls.append((key, model_config["checkpoint"]))
                continue
            # Model.from_pretrained's supported local-file branch avoids Hub lookup.
            with checkpoint.open("rb") as stream:
                stream.read(1)
            assert model_config["strict"] is False
            cls.nested_paths.append(checkpoint)
        if cls.fail:
            raise RuntimeError("initialization failed")
        return cls.returned


@pytest.fixture(autouse=True)
def reset_fake_pipeline():
    _NetworkTrapPipeline.calls = []
    _NetworkTrapPipeline.network_calls = []
    _NetworkTrapPipeline.loaded_config = None
    _NetworkTrapPipeline.nested_paths = []
    _NetworkTrapPipeline.fail = False


def test_cache_directory_matches_pyannote_environment_and_default(monkeypatch, tmp_path):
    custom = tmp_path / "custom-cache"
    monkeypatch.setenv("PYANNOTE_CACHE", str(custom))
    assert artifacts.cache_directory() == custom.resolve()

    monkeypatch.delenv("PYANNOTE_CACHE")
    monkeypatch.setenv("HOME", str(tmp_path))
    assert artifacts.cache_directory() == (tmp_path / ".cache/torch/pyannote").resolve()


def test_complete_cache_loads_all_models_locally_without_mutating_cache(
    monkeypatch, tmp_path
):
    cache = tmp_path / "pyannote-cache"
    dirs = _complete_cache(cache)
    monkeypatch.setenv("PYANNOTE_CACHE", str(cache))
    monkeypatch.delenv("HF_HUB_OFFLINE", raising=False)
    original_config = dirs[0] / "config.yaml"
    original_config_bytes = original_config.read_bytes()
    messages = []
    before = {
        path: hashlib.sha256(path.read_bytes()).digest()
        for directory in dirs
        for path in directory.iterdir()
    }

    loaded = artifacts.load_pyannote_pipeline(
        _NetworkTrapPipeline, use_auth_token="secret-token", log=messages.append
    )

    assert loaded is _NetworkTrapPipeline.returned
    assert len(_NetworkTrapPipeline.calls) == 1
    derived_config, token = _NetworkTrapPipeline.calls[0]
    assert token == "secret-token"
    assert str(derived_config).endswith("/config.yaml")
    assert _NetworkTrapPipeline.network_calls == []
    assert len(messages) == 1
    assert "pyannote/speaker-diarization-3.1" in messages[0]
    assert "pyannote/segmentation-3.0@seg-revision" in messages[0]
    assert "pyannote/wespeaker-voxceleb-resnet34-LM@embed-revision" in messages[0]
    assert "secret-token" not in messages[0]
    assert original_config.read_bytes() == original_config_bytes
    assert before == {
        path: hashlib.sha256(path.read_bytes()).digest()
        for directory in dirs
        for path in directory.iterdir()
    }
    derived = _NetworkTrapPipeline.loaded_config
    original = yaml.safe_load(original_config_bytes)
    for key in (
        "clustering",
        "embedding_batch_size",
        "embedding_exclude_overlap",
        "segmentation_batch_size",
    ):
        assert derived["pipeline"]["params"][key] == original["pipeline"]["params"][key]
    assert derived["pipeline"]["params"]["segmentation"]["use_auth_token"] == "secret-token"
    assert derived["pipeline"]["params"]["embedding"]["use_auth_token"] == "secret-token"
    assert derived["params"] == original["params"]
    assert derived["pipeline"]["params"]["segmentation"]["checkpoint"] == str(
        (dirs[1] / "pytorch_model.bin").resolve()
    )
    assert derived["pipeline"]["params"]["embedding"]["checkpoint"] == str(
        (dirs[2] / "pytorch_model.bin").resolve()
    )


def test_missing_nested_model_fails_promptly_when_offline(monkeypatch, tmp_path):
    cache = tmp_path / "pyannote-cache"
    _, _, embedding_dir = _complete_cache(cache)
    (embedding_dir / "pytorch_model.bin").unlink()
    monkeypatch.setenv("PYANNOTE_CACHE", str(cache))
    monkeypatch.setenv("HF_HUB_OFFLINE", "1")

    with pytest.raises(
        artifacts.PyannoteArtifactError, match="PYANNOTE_CACHE_MISS_OFFLINE"
    ):
        artifacts.load_pyannote_pipeline(_NetworkTrapPipeline)
    assert _NetworkTrapPipeline.calls == []


def test_genuine_cache_miss_preserves_requested_revision_and_online_acquisition(
    monkeypatch, tmp_path
):
    cache = tmp_path / "pyannote-cache"
    _, segmentation_dir, _ = _complete_cache(cache, pipeline_revision="release-2")
    # Remove a required nested artifact to create a genuine cache miss.
    (segmentation_dir / "pytorch_model.bin").unlink()
    monkeypatch.setenv("PYANNOTE_CACHE", str(cache))
    monkeypatch.setenv("HF_HUB_OFFLINE", "0")
    messages = []

    artifacts.load_pyannote_pipeline(
        _NetworkTrapPipeline,
        source=f"{PIPELINE_ID}@release-2",
        use_auth_token="token",
        log=messages.append,
    )

    assert _NetworkTrapPipeline.calls == [
        (f"{PIPELINE_ID}@release-2", "token")
    ]
    assert _NetworkTrapPipeline.network_calls == [("pipeline", f"{PIPELINE_ID}@release-2")]
    assert "cache miss" in messages[0] and "online Hub resolution" in messages[0]


def test_cache_lookup_never_uses_another_owners_basename(monkeypatch, tmp_path):
    cache = tmp_path / "pyannote-cache"
    pipeline_dir, _, _ = _complete_cache(cache)
    config_path = pipeline_dir / "config.yaml"
    config = yaml.safe_load(config_path.read_text(encoding="utf-8"))
    config["pipeline"]["params"]["embedding"] = "organization-b/embedding@embed-revision"
    config_path.write_text(yaml.safe_dump(config), encoding="utf-8")
    other_owner = cache / "embedding" / "refs" / "embed-revision"
    other_owner.mkdir(parents=True)
    (other_owner / "config.yaml").write_text("architecture: embedding\n", encoding="utf-8")
    (other_owner / "pytorch_model.bin").write_bytes(b"other owner's checkpoint")
    monkeypatch.setenv("HF_HUB_OFFLINE", "0")

    plan = artifacts.plan_pyannote_pipeline(cache_dir=cache)

    assert not plan.is_local
    assert "organization-b/embedding" in plan.miss_reason


@pytest.mark.parametrize(
    "embedding",
    [
        "speechbrain/spkrec-ecapa-voxceleb",
        "nvidia/speakerverification_en_titanet_large",
        "hbredin/wespeaker-voxceleb-resnet34-LM",
    ],
)
def test_non_pyannote_embedding_backends_are_explicitly_unsupported(
    tmp_path, embedding
):
    cache = tmp_path / "pyannote-cache"
    pipeline_dir, _, _ = _complete_cache(cache)
    config_path = pipeline_dir / "config.yaml"
    config = yaml.safe_load(config_path.read_text(encoding="utf-8"))
    config["pipeline"]["params"]["embedding"] = embedding
    config_path.write_text(yaml.safe_dump(config), encoding="utf-8")

    with pytest.raises(
        artifacts.PyannoteArtifactError, match="PYANNOTE_PIPELINE_UNSUPPORTED"
    ):
        artifacts.plan_pyannote_pipeline(cache_dir=cache)


def test_explicit_revisions_are_used_for_each_cached_snapshot(tmp_path):
    cache = tmp_path / "pyannote-cache"
    pipeline_dir, _, _ = _complete_cache(cache, pipeline_revision="release-2")

    plan = artifacts.plan_pyannote_pipeline(
        f"{PIPELINE_ID}@release-2", cache_dir=cache
    )

    assert plan.is_local
    assert plan.revision == "release-2"
    assert plan.local_config == (pipeline_dir / "config.yaml").resolve()
    assert [
        (dependency.identity, dependency.revision) for dependency in plan.dependencies
    ] == [(SEGMENTATION_ID, "seg-revision"), (EMBEDDING_ID, "embed-revision")]


def test_file_removed_after_planning_fails_before_construction(monkeypatch, tmp_path):
    cache = tmp_path / "pyannote-cache"
    _, segmentation_dir, _ = _complete_cache(cache)
    plan = artifacts.plan_pyannote_pipeline(cache_dir=cache)
    monkeypatch.setattr(artifacts, "plan_pyannote_pipeline", lambda source: plan)
    (segmentation_dir / "pytorch_model.bin").unlink()

    with pytest.raises(
        artifacts.PyannoteArtifactError, match="PYANNOTE_ARTIFACT_CHANGED_DURING_LOAD"
    ):
        artifacts.load_pyannote_pipeline(_NetworkTrapPipeline)
    assert _NetworkTrapPipeline.calls == []


def test_constructor_failure_is_not_retried_online(monkeypatch, tmp_path):
    cache = tmp_path / "pyannote-cache"
    _complete_cache(cache)
    monkeypatch.setenv("PYANNOTE_CACHE", str(cache))
    _NetworkTrapPipeline.fail = True

    with pytest.raises(RuntimeError, match="initialization failed"):
        artifacts.load_pyannote_pipeline(_NetworkTrapPipeline)

    assert len(_NetworkTrapPipeline.calls) == 1
    assert str(_NetworkTrapPipeline.calls[0][0]).endswith("/config.yaml")
    assert _NetworkTrapPipeline.network_calls == []


def _install_fake_torch(monkeypatch):
    torch = types.ModuleType("torch")
    torch.cuda = types.SimpleNamespace(is_available=lambda: False)
    torch.device = lambda device: device
    torch.load = lambda *args, **kwargs: None
    serialization = types.ModuleType("torch.serialization")
    serialization.add_safe_globals = lambda values: None
    serialization.safe_globals = lambda values: nullcontext()
    torch.serialization = serialization
    torch.torch_version = types.ModuleType("torch.torch_version")
    torch.torch_version.TorchVersion = object
    monkeypatch.setitem(sys.modules, "torch", torch)
    monkeypatch.setitem(sys.modules, "torch.serialization", serialization)
    monkeypatch.setitem(sys.modules, "torch.torch_version", torch.torch_version)


def _install_fake_pyannote(monkeypatch, *, pipeline_class):
    audio = types.ModuleType("pyannote.audio")
    audio.Pipeline = pipeline_class
    core = types.ModuleType("pyannote.core")
    core.Annotation = type("Annotation", (), {})
    task = types.ModuleType("pyannote.audio.core.task")
    for name in ("Problem", "Resolution", "Specifications"):
        setattr(task, name, type(name, (), {}))
    monkeypatch.setitem(sys.modules, "pyannote", types.ModuleType("pyannote"))
    monkeypatch.setitem(sys.modules, "pyannote.audio", audio)
    monkeypatch.setitem(sys.modules, "pyannote.core", core)
    monkeypatch.setitem(
        sys.modules, "pyannote.audio.core", types.ModuleType("pyannote.audio.core")
    )
    monkeypatch.setitem(sys.modules, "pyannote.audio.core.task", task)


class _FakeDiarization:
    def itertracks(self, yield_label=True):
        turn = types.SimpleNamespace(start=0.0, end=1.0)
        return iter([(turn, "_", "SPEAKER_00")])


class _FakeLoadedPipeline:
    def to(self, device):
        return self

    def __call__(self, audio, **kwargs):
        return _FakeDiarization()


def test_worker_and_probe_use_shared_pyannote_loader(monkeypatch, tmp_path):
    _install_fake_torch(monkeypatch)
    _install_fake_pyannote(monkeypatch, pipeline_class=object)
    torchaudio = types.ModuleType("torchaudio")
    torchaudio.set_audio_backend = lambda *args, **kwargs: None
    torchaudio.get_audio_backend = lambda: "soundfile"
    monkeypatch.setitem(sys.modules, "torchaudio", torchaudio)
    seen = []

    def load(
        pipeline_class, source=artifacts.PIPELINE_ID, *, use_auth_token=None, log=None
    ):
        seen.append((pipeline_class, source, use_auth_token))
        return _FakeLoadedPipeline()

    monkeypatch.setattr(artifacts, "load_pyannote_pipeline", load)
    worker_args = tmp_path / "worker-args.json"
    worker_result = tmp_path / "worker-result.json"
    audio_path = tmp_path / "audio.wav"
    audio_path.write_bytes(b"RIFF")
    worker_args.write_text(
        json.dumps(
            {
                "audio_path": str(audio_path),
                "hf_token": "worker-token",
                "device": "cpu",
            }
        )
    )
    monkeypatch.setattr(
        sys, "argv", ["diarize_worker.py", str(worker_args), str(worker_result)]
    )
    diarize_worker.main()
    assert json.loads(worker_result.read_text())["status"] == "ok"

    probe_compute.probe_pyannote_smoke(
        {"backend": "cpu"}, "probe-token", str(audio_path)
    )

    assert seen == [
        (object, artifacts.PIPELINE_ID, "worker-token"),
        (object, artifacts.PIPELINE_ID, "probe-token"),
    ]
