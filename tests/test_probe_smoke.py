"""The whisper smoke probe must exercise and report the production compute type.

We stub ``faster_whisper`` (no model download, no GPU, no real image) and pass
an on-disk audio path so the tone generator (numpy/soundfile) is never used.
"""

import sys
import types
from pathlib import Path

import pytest

REPO_ROOT = Path(__file__).resolve().parent.parent
if str(REPO_ROOT / "scripts") not in sys.path:
    sys.path.insert(0, str(REPO_ROOT / "scripts"))

import probe_compute  # noqa: E402


class _Inner:
    def __init__(self, compute_type):
        self.compute_type = compute_type


def _install_fake_faster_whisper(monkeypatch, *, resolved="int8_float16", record=None):
    mod = types.ModuleType("faster_whisper")

    class _Info:
        language = "en"

    class WhisperModel:
        def __init__(self, model, device, compute_type, revision=None):
            if record is not None:
                record.append({"model": model, "device": device, "compute_type": compute_type})
            self.model = _Inner(resolved) if resolved is not None else None

        def transcribe(self, path, **kwargs):
            return iter([object()]), _Info()

    mod.WhisperModel = WhisperModel
    monkeypatch.setitem(sys.modules, "faster_whisper", mod)


def _audio(tmp_path):
    p = tmp_path / "tone.wav"
    p.write_bytes(b"RIFF")
    return str(p)


def test_probe_loads_with_the_requested_compute_type(tmp_path, monkeypatch):
    record = []
    _install_fake_faster_whisper(monkeypatch, resolved="int8_float16", record=record)
    result = probe_compute.probe_whisper_smoke(
        {"backend": "cpu"}, "mobiuslabsgmbh/faster-whisper-large-v3-turbo", _audio(tmp_path),
        compute_type="float16",
    )
    assert record[0]["compute_type"] == "float16"
    assert result["requested_compute_type"] == "float16"
    # Reports the type CTranslate2 actually resolved when introspectable.
    assert result["compute_type"] == "int8_float16"


def test_probe_reports_requested_type_when_not_introspectable(tmp_path, monkeypatch):
    _install_fake_faster_whisper(monkeypatch, resolved=None)
    result = probe_compute.probe_whisper_smoke(
        {"backend": "cpu"}, "org/model", _audio(tmp_path), compute_type="int8"
    )
    assert result["compute_type"] == "int8"


def test_probe_defaults_to_auto_compute_type(tmp_path, monkeypatch):
    record = []
    _install_fake_faster_whisper(monkeypatch, resolved="float32", record=record)
    result = probe_compute.probe_whisper_smoke(
        {"backend": "cpu"}, "org/model", _audio(tmp_path)
    )
    assert record[0]["compute_type"] == "auto"
    assert result["requested_compute_type"] == "auto"
