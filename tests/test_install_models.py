"""Focused tests for the installer's offline model-catalogue controls.

These cover --list-models, --model, and --prefetch. They never download
anything, never create a venv, and never touch the real .env: BASE_DIR is
redirected into tmp_path and the worker interpreter is faked.
"""

import os
import subprocess
import types

import pytest

import install
import model_registry


CATALOGUE = {
    "schema_version": 1,
    "models": [
        {
            "id": "large-v3-turbo",
            "engine": "whisper",
            "label": "large-v3-turbo",
            "source": "Systran/faster-whisper-large-v3-turbo",
            "revision": "abc123",
            "aliases": ["turbo"],
            "languages": ["multi"],
            "default": True,
        },
        {
            "id": "small",
            "engine": "whisper",
            "label": "small",
            "source": "Systran/faster-whisper-small",
            "languages": ["multi"],
        },
        {
            "id": "nectec/Pathumma-whisper-th-medium",
            "engine": "whisper",
            "label": "Pathumma Thai medium",
            "source": "nectec/Pathumma-whisper-th-medium",
            "languages": ["th"],
            "language_hint": "th",
        },
    ],
}


@pytest.fixture()
def sandbox(tmp_path, monkeypatch):
    """Redirect BASE_DIR and the catalogue into a temp dir."""
    import json

    cat_path = tmp_path / "models.json"
    cat_path.write_text(json.dumps(CATALOGUE), encoding="utf-8")
    monkeypatch.setattr(install, "BASE_DIR", tmp_path)
    monkeypatch.setenv(model_registry.CATALOGUE_PATH_ENV, str(cat_path))
    return tmp_path


def test_list_models_prints_the_catalogue_offline(sandbox, capsys):
    assert install.list_models() == 0
    out = capsys.readouterr().out
    assert "large-v3-turbo" in out
    assert "small" in out
    assert "nectec/Pathumma-whisper-th-medium" in out
    assert "Systran/faster-whisper-small" in out
    assert "* large-v3-turbo" in out  # default marker
    assert "turbo" in out  # aliases are shown


def test_list_models_does_not_resolve_a_cache(sandbox, monkeypatch):
    """Catalogue-only operations must not import the inventory/cache layer."""
    import sys

    for name in ("model_inventory", "worker_runtime", "torch", "faster_whisper"):
        monkeypatch.delitem(sys.modules, name, raising=False)
    install.list_models()
    assert "model_inventory" not in sys.modules
    assert "torch" not in sys.modules


def test_set_model_writes_canonical_id(sandbox):
    assert install.set_model("turbo") == 0
    text = (sandbox / ".env").read_text(encoding="utf-8")
    assert "WHISPER_MODEL=large-v3-turbo" in text


def test_set_model_preserves_other_env_lines(sandbox):
    (sandbox / ".env").write_text("HOST=0.0.0.0\nPORT=8765\n", encoding="utf-8")
    install.set_model("small")
    text = (sandbox / ".env").read_text(encoding="utf-8")
    assert "HOST=0.0.0.0" in text
    assert "PORT=8765" in text
    assert "WHISPER_MODEL=small" in text


def test_set_model_replaces_an_existing_value(sandbox):
    (sandbox / ".env").write_text("WHISPER_MODEL=large-v3\n", encoding="utf-8")
    install.set_model("small")
    text = (sandbox / ".env").read_text(encoding="utf-8")
    assert text.count("WHISPER_MODEL=") == 1
    assert "WHISPER_MODEL=small" in text


def test_set_model_rejects_unknown_id_without_writing(sandbox):
    with pytest.raises(SystemExit) as exc:
        install.set_model("large-v9")
    assert exc.value.code == 1
    assert not (sandbox / ".env").exists()


def _fake_worker(sandbox, *, resolve=None, build=None):
    """A stand-in worker_runtime module for prefetch tests."""
    return types.SimpleNamespace(
        ROLE_WHISPER="whisper",
        WorkerRuntimeError=RuntimeError,
        resolve_worker_python=resolve or (lambda role: sandbox / "worker-python"),
        build_worker_env=build or (lambda py, device: {"WORKER_MARKER": "1"}),
    )


def _install_fake_worker(monkeypatch, fake_worker):
    monkeypatch.setitem(__import__("sys").modules, "worker_runtime", fake_worker)


def _record_run(monkeypatch):
    calls = []

    def fake_run(cmd, **kwargs):
        calls.append({"cmd": cmd, "kwargs": kwargs})
        return subprocess.CompletedProcess(cmd, 0)

    monkeypatch.setattr(install.subprocess, "run", fake_run)
    return calls


def test_prefetch_uses_the_worker_interpreter_and_env(sandbox, monkeypatch):
    _install_fake_worker(monkeypatch, _fake_worker(sandbox))
    calls = _record_run(monkeypatch)

    assert install.prefetch("turbo") == 0
    assert len(calls) == 1
    cmd = calls[0]["cmd"]
    assert str(sandbox / "worker-python") == cmd[0]
    assert "Systran/faster-whisper-large-v3-turbo" in cmd
    assert "abc123" in cmd  # revision is honoured
    assert calls[0]["kwargs"]["env"]["WORKER_MARKER"] == "1"


def test_bare_prefetch_resolves_the_effective_default_only(sandbox, monkeypatch):
    """Bare --prefetch (no id, no WHISPER_MODEL) fetches the packaged default."""
    _install_fake_worker(monkeypatch, _fake_worker(sandbox, build=lambda py, device: {}))
    calls = _record_run(monkeypatch)
    assert install.prefetch(None) == 0
    assert len(calls) == 1
    assert "Systran/faster-whisper-large-v3-turbo" in calls[0]["cmd"]


def test_bare_prefetch_uses_whisper_model_from_env(sandbox, monkeypatch):
    (sandbox / ".env").write_text("WHISPER_MODEL=small\n", encoding="utf-8")
    _install_fake_worker(monkeypatch, _fake_worker(sandbox, build=lambda py, device: {}))
    calls = _record_run(monkeypatch)
    assert install.prefetch(None) == 0
    assert len(calls) == 1
    assert "Systran/faster-whisper-small" in calls[0]["cmd"]


def test_bare_prefetch_with_invalid_default_fails_without_download(sandbox, monkeypatch):
    (sandbox / ".env").write_text("WHISPER_MODEL=large-v9\n", encoding="utf-8")
    _install_fake_worker(monkeypatch, _fake_worker(sandbox, build=lambda py, device: {}))
    calls = _record_run(monkeypatch)
    with pytest.raises(SystemExit) as exc:
        install.prefetch(None)
    assert exc.value.code == 1
    assert calls == []


def test_main_model_and_prefetch_compose_in_one_invocation(sandbox, monkeypatch):
    """`--model small --prefetch` writes the selection AND prefetches only small."""
    _install_fake_worker(monkeypatch, _fake_worker(sandbox, build=lambda py, device: {}))
    calls = _record_run(monkeypatch)
    with pytest.raises(SystemExit) as exc:
        install.main(["--model", "small", "--prefetch"])
    assert exc.value.code == 0
    assert len(calls) == 1
    assert "Systran/faster-whisper-small" in calls[0]["cmd"]
    assert "WHISPER_MODEL=small" in (sandbox / ".env").read_text(encoding="utf-8")


def test_main_model_alone_writes_selection_without_download(sandbox, monkeypatch):
    _install_fake_worker(monkeypatch, _fake_worker(sandbox, build=lambda py, device: {}))
    calls = _record_run(monkeypatch)
    with pytest.raises(SystemExit) as exc:
        install.main(["--model", "small"])
    assert exc.value.code == 0
    assert calls == []
    assert "WHISPER_MODEL=small" in (sandbox / ".env").read_text(encoding="utf-8")


def test_main_explicit_prefetch_id_downloads_that_model(sandbox, monkeypatch):
    _install_fake_worker(monkeypatch, _fake_worker(sandbox, build=lambda py, device: {}))
    calls = _record_run(monkeypatch)
    with pytest.raises(SystemExit) as exc:
        install.main(["--prefetch", "turbo"])
    assert exc.value.code == 0
    assert len(calls) == 1
    assert "Systran/faster-whisper-large-v3-turbo" in calls[0]["cmd"]


def test_prefetch_env_uses_dotenv_worker_python_and_cache(sandbox, monkeypatch):
    """WHISPER_WORKER_PYTHON and HF_HUB_CACHE that exist only in .env are used."""
    fake_py = str(sandbox / "env-worker-python")
    (sandbox / ".env").write_text(
        f"WHISPER_WORKER_PYTHON={fake_py}\nHF_HUB_CACHE=/from/env/cache\n",
        encoding="utf-8",
    )
    monkeypatch.delenv("WHISPER_WORKER_PYTHON", raising=False)
    monkeypatch.delenv("HF_HUB_CACHE", raising=False)

    def resolve(role):
        return os.environ["WHISPER_WORKER_PYTHON"]  # must see the .env value

    _install_fake_worker(
        monkeypatch,
        _fake_worker(sandbox, resolve=resolve, build=lambda py, device: {}),
    )
    calls = _record_run(monkeypatch)
    assert install.prefetch("small") == 0
    assert calls[0]["cmd"][0] == fake_py
    assert calls[0]["kwargs"]["env"]["HF_HUB_CACHE"] == "/from/env/cache"


def test_prefetch_dotenv_overrides_shell_for_shared_keys(sandbox, monkeypatch):
    """.env wins over the shell (matching `export $(... .env)` in production)."""
    monkeypatch.setenv("HF_HUB_CACHE", "/from/shell/cache")
    (sandbox / ".env").write_text("HF_HUB_CACHE=/from/env/cache\n", encoding="utf-8")
    _install_fake_worker(monkeypatch, _fake_worker(sandbox, build=lambda py, device: {}))
    calls = _record_run(monkeypatch)
    assert install.prefetch("small") == 0
    assert calls[0]["kwargs"]["env"]["HF_HUB_CACHE"] == "/from/env/cache"


def test_main_list_models_never_resolves_a_worker(sandbox, monkeypatch):
    calls = _record_run(monkeypatch)
    with pytest.raises(SystemExit) as exc:
        install.main(["--list-models"])
    assert exc.value.code == 0
    assert calls == []


def test_prefetch_fails_without_a_worker(sandbox, monkeypatch):
    def boom(role):
        raise RuntimeError("WORKER_NOT_CONFIGURED")

    _install_fake_worker(monkeypatch, _fake_worker(sandbox, resolve=boom, build=lambda py, device: {}))
    with pytest.raises(SystemExit) as exc:
        install.prefetch("small")
    assert exc.value.code == 1


def test_prefetch_rejects_unknown_id(sandbox, monkeypatch):
    _install_fake_worker(monkeypatch, _fake_worker(sandbox, build=lambda py, device: {}))
    with pytest.raises(SystemExit):
        install.prefetch("large-v9")


def test_no_flags_means_normal_setup(sandbox, monkeypatch):
    """Without a model flag the installer must not enter a model-control path."""
    parser = install.build_parser()
    args = parser.parse_args([])
    assert args.list_models is False
    assert args.model is None
    assert args.prefetch is None


def test_prefetch_flag_is_opt_in(sandbox):
    parser = install.build_parser()
    assert parser.parse_args(["--prefetch"]).prefetch == ""
    assert parser.parse_args(["--prefetch", "small"]).prefetch == "small"
    assert parser.parse_args([]).prefetch is None
