#!/usr/bin/env python3
from __future__ import annotations

import os
import platform
import shutil
import subprocess
import sys
from pathlib import Path
from typing import NoReturn


BASE_DIR = Path(__file__).resolve().parent
IS_WINDOWS = platform.system().lower().startswith("win")


def echo(msg: str = "") -> None:
    print(msg, flush=True)


def fail(msg: str, code: int = 1) -> "NoReturn":
    echo(f"[ERROR] {msg}")
    raise SystemExit(code)


def run(cmd: list[str], quiet: bool = False, env: dict[str, str] | None = None) -> None:
    if quiet:
        result = subprocess.run(
            cmd,
            cwd=BASE_DIR,
            env=env,
            stdout=subprocess.PIPE,
            stderr=subprocess.STDOUT,
            text=True,
        )
        if result.returncode != 0:
            if result.stdout:
                print(result.stdout)
            fail(f"Command failed: {' '.join(cmd)}", result.returncode)
    else:
        result = subprocess.run(cmd, cwd=BASE_DIR, env=env)
        if result.returncode != 0:
            fail(f"Command failed: {' '.join(cmd)}", result.returncode)


def command_exists(name: str) -> bool:
    return shutil.which(name) is not None


def find_python() -> str:
    candidates = []
    if os.environ.get("PYTHON"):
        candidates.append(os.environ["PYTHON"])
    if IS_WINDOWS:
        candidates.extend(["python", "py"])
    else:
        candidates.extend(["python3", "python"])

    for candidate in candidates:
        path = shutil.which(candidate)
        if path:
            return candidate
    fail("Python not found on PATH.")
    return ""


def get_python_version(py: str) -> tuple[int, int]:
    code = "import sys; print(f'{sys.version_info.major}.{sys.version_info.minor}')"
    out = subprocess.check_output([py, "-c", code], text=True).strip()
    major, minor = out.split(".")
    return int(major), int(minor)


def venv_python(venv_dir: Path) -> Path:
    if IS_WINDOWS:
        return venv_dir / "Scripts" / "python.exe"
    return venv_dir / "bin" / "python"


def remove_dir(path: Path) -> None:
    if path.exists():
      shutil.rmtree(path)


def pip_install(py_exe: Path, packages: list[str], index_url: str | None = None, quiet: bool = False) -> None:
    cmd = [str(py_exe), "-m", "pip", "install"]
    if index_url:
        cmd.extend(["--index-url", index_url])
    cmd.extend(packages)
    if quiet:
        cmd.append("--quiet")
    run(cmd, quiet=False)


def gpu_torch_index_url() -> str | None:
    if command_exists("nvidia-smi"):
        return "https://download.pytorch.org/whl/cu128"
    return None


def prompt_hf_token(token_path: Path) -> None:
    echo("")
    echo("HuggingFace token (required for pyannote diarization pipeline).")
    echo("Get yours at: https://huggingface.co/settings/tokens")
    echo("You must also accept the model terms at:")
    echo("  https://huggingface.co/pyannote/speaker-diarization-3.1")
    echo("")

    if token_path.exists() and token_path.stat().st_size > 0:
        echo("[SKIP] .hftoken already exists — remove it to re-enter.")
        return

    try:
        token = input("Paste your HuggingFace token (hf_...): ").strip()
    except EOFError:
        token = ""

    if token:
        token_path.write_text(token + "\n", encoding="utf-8")
        try:
            os.chmod(token_path, 0o600)
        except OSError:
            pass
        echo("[OK] Token saved to .hftoken")
    else:
        echo("[WARN] No token entered — diarization will fail at runtime.")
        token_path.touch(exist_ok=True)


def write_env(env_path: Path) -> None:
    if env_path.exists():
        echo("[SKIP] .env already exists")
        return

    env_path.write_text(
        "HOST=0.0.0.0\n"
        "PORT=8765\n",
        encoding="utf-8",
    )
    echo("[OK] .env created")


# --- Model catalogue controls (offline; no venv, no cache resolution) --------


def _load_catalogue():
    """Import the registry lazily so --list-models works before any venv exists."""
    sys.path.insert(0, str(BASE_DIR))
    import model_registry  # noqa: PLC0415 — deliberately deferred

    try:
        return model_registry, model_registry.load_catalogue()
    except model_registry.CatalogueError as exc:
        fail(f"Model catalogue is invalid: {exc}")


def list_models() -> int:
    """Print the packaged catalogue. Works offline, before the service starts."""
    model_registry, catalogue = _load_catalogue()
    default_id = None
    for entry in catalogue.models:
        if entry.default:
            default_id = entry.id
    echo("")
    echo(f"Model catalogue: {catalogue.path}")
    echo(f"Schema version:  {catalogue.schema_version}")
    echo("")
    for entry in catalogue.models:
        marker = "*" if entry.id == default_id else " "
        languages = ", ".join(entry.languages) or "-"
        echo(f" {marker} {entry.id}")
        echo(f"     label:     {entry.label}")
        echo(f"     languages: {languages}")
        echo(f"     source:    {entry.source}")
        if entry.revision:
            echo(f"     revision:  {entry.revision}")
        if entry.aliases:
            echo(f"     aliases:   {', '.join(entry.aliases)}")
    echo("")
    echo("(* = catalogue default)")
    return 0


def _env_value(env_path: Path, key: str) -> str | None:
    if not env_path.exists():
        return None
    for line in env_path.read_text(encoding="utf-8").splitlines():
        line = line.strip()
        if line.startswith(f"{key}="):
            return line.split("=", 1)[1].strip()
    return None


def set_env_value(env_path: Path, key: str, value: str) -> None:
    """Set KEY=value in .env, preserving every other line."""
    lines: list[str] = []
    if env_path.exists():
        lines = env_path.read_text(encoding="utf-8").splitlines()
    replaced = False
    for i, line in enumerate(lines):
        if line.strip().startswith(f"{key}="):
            lines[i] = f"{key}={value}"
            replaced = True
            break
    if not replaced:
        lines.append(f"{key}={value}")
    env_path.write_text("\n".join(lines) + "\n", encoding="utf-8")


def set_model(model_id: str) -> int:
    """Validate a model id against the catalogue and record it in .env."""
    model_registry, catalogue = _load_catalogue()
    entry = catalogue.resolve(model_id)
    if entry is None:
        fail(
            f"Unknown model '{model_id}'. Run --list-models to see the catalogue."
        )
    env_path = BASE_DIR / ".env"
    set_env_value(env_path, "WHISPER_MODEL", entry.id)
    echo(f"[OK] WHISPER_MODEL={entry.id} written to {env_path}")
    if entry.id != model_id:
        echo(f"[INFO] alias '{model_id}' resolved to canonical id '{entry.id}'")
    return 0


def _parse_env_file(env_path: Path) -> dict:
    """Parse KEY=value lines from .env (no dotenv dependency).

    Blank/comment lines are ignored; one layer of surrounding quotes is
    stripped. Production launches with `export $(grep -v '^#' .env | xargs)`,
    so .env values override the shell for keys it defines — mirror that.
    """
    parsed: dict[str, str] = {}
    if not env_path.exists():
        return parsed
    for line in env_path.read_text(encoding="utf-8").splitlines():
        line = line.strip()
        if not line or line.startswith("#") or "=" not in line:
            continue
        key, _, value = line.partition("=")
        key = key.strip()
        if not key:
            continue
        value = value.strip()
        if len(value) >= 2 and value[0] == value[-1] and value[0] in ("'", '"'):
            value = value[1:-1]
        parsed[key] = value
    return parsed


def prefetch(model_id: str | None) -> int:
    """Download ONE model's artifacts into the worker-resolved HF cache.

    ``model_id`` may be None, meaning "resolve the effective configured
    default" (WHISPER_MODEL from .env, falling back to the packaged default).
    Never iterates the whole catalogue — there is no download-all.

    The interpreter and the download subprocess environment are derived from
    the production-equivalent environment: os.environ overlaid by .env (with
    .env winning for keys it defines), then worker_runtime.build_worker_env
    applied on top. Never prints tokens or credential-bearing values.
    """
    import worker_runtime  # noqa: PLC0415

    model_registry, catalogue = _load_catalogue()

    if model_id:
        entry = catalogue.resolve(model_id)
        if entry is None:
            fail(f"Unknown model '{model_id}'. Run --list-models to see the catalogue.")
    else:
        configured = _env_value(BASE_DIR / ".env", "WHISPER_MODEL")
        entry, error = model_registry.resolve_effective_default(catalogue, configured)
        if entry is None:
            fail(error["message"] if error else "No default model could be resolved.")

    # Production-equivalent environment: shell overlaid by .env (.env wins).
    overlaid = dict(os.environ)
    overlaid.update(_parse_env_file(BASE_DIR / ".env"))

    # Resolve the worker interpreter from THIS mapping (worker_runtime reads
    # os.environ), restoring the process environment afterwards.
    saved_env = dict(os.environ)
    try:
        os.environ.clear()
        os.environ.update(overlaid)
        try:
            py_exe = worker_runtime.resolve_worker_python(worker_runtime.ROLE_WHISPER)
        except worker_runtime.WorkerRuntimeError as exc:
            fail(f"No worker environment available for prefetch: {exc}")
        # Build the worker env from the production-equivalent mapping so .env
        # HF_* values win over shell values inside build_worker_env's copy.
        env = dict(os.environ)
        env.update(worker_runtime.build_worker_env(py_exe, {"backend": "cpu", "id": "cpu"}))
    finally:
        os.environ.clear()
        os.environ.update(saved_env)

    token = overlaid.get("HF_TOKEN") or _read_token_file()
    if token:
        env["HF_TOKEN"] = token

    echo(f"[..] Prefetching {entry.id} ({entry.source}) into the worker cache")
    code = (
        "import sys\n"
        "from huggingface_hub import snapshot_download\n"
        "snapshot_download(repo_id=sys.argv[1], revision=sys.argv[2] or None)\n"
    )
    result = subprocess.run(
        [str(py_exe), "-c", code, entry.source, entry.revision or ""],
        cwd=BASE_DIR,
        env=env,
    )
    if result.returncode != 0:
        fail(f"Prefetch failed for {entry.id}")
    echo(f"[OK] {entry.id} prefetched")
    return 0


def _read_token_file() -> str | None:
    for name in (".hftoken", ".hf_token"):
        p = BASE_DIR / name
        if p.exists():
            value = p.read_text(encoding="utf-8").strip()
            if value:
                return value
    return None


def create_venv(py: str, path: Path) -> Path:
    remove_dir(path)
    run([py, "-m", "venv", str(path)])
    py_exe = venv_python(path)
    if not py_exe.exists():
        fail(f"Virtualenv python not found at {py_exe}")
    run([str(py_exe), "-m", "pip", "install", "--upgrade", "pip", "setuptools", "wheel"])
    return py_exe


def build_parser() -> "argparse.ArgumentParser":
    import argparse  # noqa: PLC0415

    parser = argparse.ArgumentParser(
        prog="install.py",
        description="Interview Transcriber setup, plus offline model-catalogue controls.",
    )
    parser.add_argument(
        "--list-models",
        action="store_true",
        help="Print the packaged model catalogue and exit (offline; no venv needed).",
    )
    parser.add_argument(
        "--model",
        metavar="ID",
        help="Validate a model id against the catalogue and write WHISPER_MODEL to .env.",
    )
    parser.add_argument(
        "--prefetch",
        nargs="?",
        const="",
        metavar="ID",
        help=(
            "Download model artifacts into the worker-resolved HF cache and exit. "
            "With an ID, prefetches that model; with no ID, prefetches only the "
            "effective configured default (WHISPER_MODEL from .env, else the "
            "catalogue default). Opt-in; never loads a model."
        ),
    )
    return parser


def main(argv: "list[str] | None" = None) -> None:
    parser = build_parser()
    args = parser.parse_args(argv)

    # Model controls run before any venv work so they work on a bare machine.
    # They compute ONE coherent operation so --model and --prefetch compose
    # in a single invocation (setup.sh forwards both flags at once).
    if args.list_models:
        raise SystemExit(list_models())

    if args.model or args.prefetch is not None:
        model_id = args.model
        if args.prefetch is not None:
            # Explicit --prefetch ID wins; otherwise fall back to --model;
            # otherwise (bare --prefetch) prefetch(None) resolves the
            # effective configured default from .env.
            model_id = args.prefetch or model_id
            # Write the selection first so a bare --prefetch after --model
            # sees the new WHISPER_MODEL, and so --model alone still works.
            if args.model:
                set_model(args.model)
            raise SystemExit(prefetch(model_id))
        raise SystemExit(set_model(args.model))

    echo("")
    echo("==========================================")
    echo("  Interview Transcriber v5 — Setup")
    echo("==========================================")
    echo("")

    py = find_python()
    major, minor = get_python_version(py)
    if major < 3 or (major == 3 and minor < 10):
        fail(f"Python 3.10+ required (found {major}.{minor})")
    echo(f"[OK] Python {major}.{minor}")

    torch_index = gpu_torch_index_url()
    if torch_index:
        echo("[OK] NVIDIA GPU detected — using CUDA PyTorch wheels")
    else:
        echo("[WARN] nvidia-smi not found — using default CPU PyTorch wheels")

    echo("")
    echo("Creating .venv (FastAPI + faster-whisper + VAD deps)...")
    app_venv = create_venv(py, BASE_DIR / ".venv")
    app_torch = ["torch", "torchaudio"]
    pip_install(app_venv, app_torch, index_url=torch_index)
    pip_install(
        app_venv,
        [
            "fastapi",
            "uvicorn[standard]",
            "python-multipart",
            "jinja2",
            "faster-whisper",
            "soundfile",
            "ffmpeg-python",
        ],
    )
    echo("[OK] .venv created")

    echo("")
    echo("Creating .venv-pyannote (PyTorch + pyannote.audio)...")
    echo("  This downloads large PyTorch wheels — may take a few minutes.")
    pyannote_venv = create_venv(py, BASE_DIR / ".venv-pyannote")
    pip_install(
        pyannote_venv,
        ["torch==2.8.0", "torchvision==0.23.0", "torchaudio==2.8.0"],
        index_url=torch_index,
    )
    pip_install(
        pyannote_venv,
        [
            "pyannote.audio==3.3.2",
            "huggingface_hub==0.25.2",
            "matplotlib",
        ],
    )
    echo("[OK] .venv-pyannote created")

    prompt_hf_token(BASE_DIR / ".hftoken")

    (BASE_DIR / "outputs").mkdir(parents=True, exist_ok=True)
    (BASE_DIR / "uploads").mkdir(parents=True, exist_ok=True)
    echo("[OK] outputs/ and uploads/ directories created")

    write_env(BASE_DIR / ".env")

    echo("")
    echo("==========================================")
    echo("  Setup complete!")
    echo("==========================================")
    echo("")
    echo("Start the server:")
    echo("")

    if IS_WINDOWS:
        echo(r"  .\.venv\Scripts\python.exe app.py")
    else:
        echo("  ./.venv/bin/python app.py")

    echo("")
    echo("If needed, export settings from .env before launch.")
    echo("Then open http://localhost:8765")
    echo("")
    echo("Optional — run the workers on a different GPU (e.g. a Pascal card):")
    echo("  python3 scripts/setup_worker_envs.py   # then set WHISPER_WORKER_PYTHON /")
    echo("                                         # PYANNOTE_WORKER_PYTHON in your shell")
    echo("  See docs/pascal-worker-profile.md and docs/gpu-selection.md.")
    echo("")


if __name__ == "__main__":
    main()
