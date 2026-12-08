#!/usr/bin/env bash
# Interview Transcriber v5 — Setup Script
# Ubuntu 24.04 + NVIDIA GPU
set -euo pipefail

# ── 0. Model catalogue controls ─────────────────────────────────────
# These are forwarded to install.py, which owns the catalogue parser.
# --list-models must work on a bare machine: it exits before any venv is
# created, any dependency is installed, or anything on the host is modified.
SETUP_MODEL=""
SETUP_PREFETCH=""
SETUP_LIST_MODELS=""

while [ $# -gt 0 ]; do
  case "$1" in
    --list-models)
      SETUP_LIST_MODELS=1
      shift
      ;;
    --model)
      if [ $# -lt 2 ]; then
        echo "[ERROR] --model requires a model id (try --list-models)" >&2
        exit 2
      fi
      SETUP_MODEL="$2"
      shift 2
      ;;
    --model=*)
      SETUP_MODEL="${1#*=}"
      shift
      ;;
    --prefetch)
      SETUP_PREFETCH="1"
      if [ $# -ge 2 ] && [ "${2#--}" = "$2" ]; then
        SETUP_PREFETCH="$2"
        shift 2
      else
        shift
      fi
      ;;
    --prefetch=*)
      SETUP_PREFETCH="${1#*=}"
      shift
      ;;
    -h|--help)
      cat <<'USAGE'
Usage: ./setup.sh [--list-models] [--model ID] [--prefetch[=ID]]

  --list-models     Print the packaged model catalogue and exit (offline).
  --model ID        Write WHISPER_MODEL=ID to .env after setup.
  --prefetch[=ID]   Download model artifacts into the worker cache (opt-in).
USAGE
      exit 0
      ;;
    *)
      echo "[ERROR] Unknown argument: $1 (try --help)" >&2
      exit 2
      ;;
  esac
done

if [ -n "$SETUP_LIST_MODELS" ]; then
  LIST_PYTHON=$(command -v python3 || true)
  if [ -z "$LIST_PYTHON" ]; then
    echo "[ERROR] python3 not found. Install with: sudo apt install python3" >&2
    exit 1
  fi
  exec "$LIST_PYTHON" "$(dirname "$0")/install.py" --list-models
fi

echo ""
echo "=========================================="
echo "  Interview Transcriber v5 — Setup"
echo "=========================================="
echo ""

# ── 1. Python version check ─────────────────────────────────────────
PYTHON=$(command -v python3 || true)
if [ -z "$PYTHON" ]; then
  echo "[ERROR] python3 not found. Install with: sudo apt install python3"
  exit 1
fi
PY_VER=$($PYTHON -c "import sys; print(f'{sys.version_info.major}.{sys.version_info.minor}')")
PY_MAJOR=$(echo "$PY_VER" | cut -d. -f1)
PY_MINOR=$(echo "$PY_VER" | cut -d. -f2)
if [ "$PY_MAJOR" -lt 3 ] || { [ "$PY_MAJOR" -eq 3 ] && [ "$PY_MINOR" -lt 10 ]; }; then
  echo "[ERROR] Python 3.10+ required (found $PY_VER)"
  exit 1
fi
echo "[OK] Python $PY_VER"

# ── 2. Check for pip ────────────────────────────────────────────────
if ! $PYTHON -m pip --version &>/dev/null; then
  echo "[ERROR] pip not found. Install with: sudo apt install python3-pip"
  exit 1
fi

# ── 3. Detect GPU for PyTorch wheel choice ──────────────────────────
TORCH_INDEX_URL=""
if command -v nvidia-smi >/dev/null 2>&1; then
  TORCH_INDEX_URL="https://download.pytorch.org/whl/cu128"
  echo "[OK] NVIDIA GPU detected — using CUDA PyTorch wheels"
else
  echo "[WARN] nvidia-smi not found — using default CPU PyTorch wheels"
fi

# ── 4. Create .venv (FastAPI + faster-whisper + torch for VAD) ─────
echo ""
echo "Creating .venv (FastAPI + faster-whisper + VAD deps)..."
rm -rf .venv
$PYTHON -m venv .venv
.venv/bin/pip install --upgrade pip setuptools wheel --quiet

if [ -n "$TORCH_INDEX_URL" ]; then
  .venv/bin/pip install \
    torch torchaudio \
    --index-url "$TORCH_INDEX_URL" \
    --quiet
else
  .venv/bin/pip install \
    torch torchaudio \
    --quiet
fi

.venv/bin/pip install \
  fastapi \
  "uvicorn[standard]" \
  python-multipart \
  jinja2 \
  faster-whisper \
  soundfile \
  ffmpeg-python \
  --quiet
echo "[OK] .venv created"

# ── 5. Create .venv-pyannote (PyTorch + pyannote) ───────────────────
echo ""
echo "Creating .venv-pyannote (PyTorch + pyannote.audio)..."
rm -rf .venv-pyannote
$PYTHON -m venv .venv-pyannote
.venv-pyannote/bin/pip install --upgrade pip setuptools wheel --quiet

if [ -n "$TORCH_INDEX_URL" ]; then
  .venv-pyannote/bin/pip install \
    "torch==2.8.0" "torchvision==0.23.0" "torchaudio==2.8.0" \
    --index-url "$TORCH_INDEX_URL" \
    --quiet
else
  .venv-pyannote/bin/pip install \
    "torch==2.8.0" "torchvision==0.23.0" "torchaudio==2.8.0" \
    --quiet
fi

.venv-pyannote/bin/pip install \
  "pyannote.audio==3.3.2" \
  "huggingface_hub==0.25.2" \
  matplotlib \
  --quiet
echo "[OK] .venv-pyannote created"

# ── 6. HuggingFace token ────────────────────────────────────────────
echo ""
echo "HuggingFace token (required for pyannote diarization pipeline)."
echo "Get yours at: https://huggingface.co/settings/tokens"
echo "You must also accept the model terms at:"
echo "  https://huggingface.co/pyannote/speaker-diarization-3.1"
echo ""
if [ -f ".hftoken" ] && [ -s ".hftoken" ]; then
  echo "[SKIP] .hftoken already exists — remove it to re-enter."
else
  read -rp "Paste your HuggingFace token (hf_...): " HF_TOKEN_INPUT
  if [ -n "$HF_TOKEN_INPUT" ]; then
    echo "$HF_TOKEN_INPUT" > .hftoken
    chmod 600 .hftoken
    echo "[OK] Token saved to .hftoken"
  else
    echo "[WARN] No token entered — diarization will fail at runtime."
    touch .hftoken
  fi
fi

# ── 7. Create outputs/ directory ────────────────────────────────────
mkdir -p outputs uploads
echo "[OK] outputs/ and uploads/ directories created"

# ── 8. Write .env ───────────────────────────────────────────────────
if [ ! -f ".env" ]; then
  cat > .env <<'EOF'
HOST=0.0.0.0
PORT=8765
EOF
  echo "[OK] .env created"
else
  echo "[SKIP] .env already exists"
fi

# ── 9. Model selection (forwarded to install.py) ────────────────────
# install.py owns the catalogue parser and the worker cache/prefetch
# interface, so setup.sh forwards rather than reimplements them.
if [ -n "$SETUP_MODEL" ] || [ -n "$SETUP_PREFETCH" ]; then
  echo ""
  # Forward as ONE invocation so --model and --prefetch compose: install.py
  # writes the selection and prefetches that same model in a single call.
  INSTALL_ARGS=()
  if [ -n "$SETUP_MODEL" ]; then
    INSTALL_ARGS+=("--model" "$SETUP_MODEL")
  fi
  if [ -n "$SETUP_PREFETCH" ]; then
    if [ "$SETUP_PREFETCH" = "1" ]; then
      INSTALL_ARGS+=("--prefetch")
    else
      INSTALL_ARGS+=("--prefetch=$SETUP_PREFETCH")
    fi
  fi
  .venv/bin/python install.py "${INSTALL_ARGS[@]}"
fi

# ── Done ────────────────────────────────────────────────────────────
echo ""
echo "=========================================="
echo "  Setup complete!"
echo "=========================================="
echo ""
echo "Start the server:"
echo ""
echo "  source .venv/bin/activate"
echo "  export \$(grep -v '^#' .env | xargs)"
echo "  python app.py"
echo ""
echo "Then open http://localhost:8765 (or your Tailscale IP)."
echo ""
echo "Optional — run the workers on a different GPU (e.g. a Pascal card):"
echo "  python3 scripts/setup_worker_envs.py   # then set WHISPER_WORKER_PYTHON /"
echo "                                         # PYANNOTE_WORKER_PYTHON in your shell"
echo "  See docs/pascal-worker-profile.md and docs/gpu-selection.md."
echo ""