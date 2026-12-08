"""Focused regressions for PR #16's shared construction policy.

Uses fake constructors only: no ML dependencies, downloads, GPU, or decoding.
"""

import os
import types
from pathlib import Path

import pytest

from model_artifacts import (
    ArtifactResolutionError,
    OFFLINE_ENV_VARS,
    construct_whisper_model,
    plan_model_load,
)


@pytest.fixture
def isolated_hub(monkeypatch, tmp_path):
    import sys

    hub = types.ModuleType("huggingface_hub")
    constants = types.ModuleType("huggingface_hub.constants")
    constants.HF_HUB_CACHE = str(tmp_path / "hub")
    constants.HF_HUB_OFFLINE = False
    hub.constants = constants
    monkeypatch.setitem(sys.modules, "huggingface_hub", hub)
    monkeypatch.setitem(sys.modules, "huggingface_hub.constants", constants)
    for name in OFFLINE_ENV_VARS:
        monkeypatch.delenv(name, raising=False)
    return constants


def local_plan(tmp_path):
    snapshot = tmp_path / "snapshot"
    snapshot.mkdir()
    for name in ("model.bin", "config.json", "tokenizer.json"):
        (snapshot / name).write_bytes(b"fixture")
    return plan_model_load(str(snapshot))


def test_hub_constructor_receives_exact_pinned_revision(isolated_hub):
    plan = plan_model_load("synthetic/cache-first-ct2", "pinned-revision")
    assert plan.mode == "hub"
    calls = []

    class RevisionAware:
        def __init__(self, target, device, compute_type, revision=None):
            calls.append((target, device, compute_type, revision))

    construct_whisper_model(RevisionAware, plan, device="cpu", compute_type="int8")
    assert calls == [("synthetic/cache-first-ct2", "cpu", "int8", "pinned-revision")]


def test_tokenizer_disappears_inside_constructor_guard(isolated_hub, tmp_path):
    plan = local_plan(tmp_path)
    calls = []

    class OfflineModeIsEnabled(RuntimeError):
        pass

    class RemovingConstructor:
        def __init__(self, target, device, compute_type):
            calls.append(target)
            # This runs AFTER verify_snapshot_artifacts(), inside the guard.
            (Path(target) / "tokenizer.json").unlink()
            assert all(os.environ.get(name) == "1" for name in OFFLINE_ENV_VARS)
            assert isolated_hub.HF_HUB_OFFLINE is True
            # Model the offline exception from a blocked fallback request.
            raise OfflineModeIsEnabled("tokenizer fallback blocked")

    with pytest.raises(ArtifactResolutionError) as error:
        construct_whisper_model(
            RemovingConstructor, plan, device="cpu", compute_type="int8"
        )
    assert error.value.code == "MODEL_ARTIFACT_CHANGED_DURING_LOAD"
    assert isinstance(error.value.__cause__, OfflineModeIsEnabled)
    assert calls == [plan.local_dir]
    assert isolated_hub.HF_HUB_OFFLINE is False
    assert all(name not in os.environ for name in OFFLINE_ENV_VARS)


def test_constructor_failure_restores_preexisting_offline_state(
    isolated_hub, tmp_path, monkeypatch
):
    monkeypatch.setenv("HF_HUB_OFFLINE", "0")
    monkeypatch.setenv("TRANSFORMERS_OFFLINE", "false")
    before = {name: os.environ.get(name) for name in OFFLINE_ENV_VARS}
    plan = local_plan(tmp_path)
    failure = RuntimeError("synthetic CUDA initialization failure")
    calls = []

    class FailingConstructor:
        def __init__(self, target, device, compute_type):
            calls.append(target)
            assert isolated_hub.HF_HUB_OFFLINE is True
            raise failure

    with pytest.raises(RuntimeError) as error:
        construct_whisper_model(
            FailingConstructor, plan, device="cpu", compute_type="int8"
        )
    assert error.value is failure
    assert calls == [plan.local_dir]
    assert isolated_hub.HF_HUB_OFFLINE is False
    assert {name: os.environ.get(name) for name in OFFLINE_ENV_VARS} == before
