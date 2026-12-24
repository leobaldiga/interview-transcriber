# ASR engine architecture (draft)

Status: draft design notes on branch `docs/engine-architecture`, off `main` @ dc6e568.
Not yet a contract. Nothing in `app.py` depends on this document.

Scope: how transcription runs leave the application, so that one interface can drive
more than one ASR engine and report which backend actually ran. Engine work is tracked
separately from the SQLite migration (`feature/sqlite`) and is rebuilt on the
post-SQLite `app.py`.

Target shape (option C, recorded in ADR 0001 once it exists): whisper.cpp as the
eventual default engine across Metal/Vulkan/CUDA/CPU, faster-whisper kept as a
selectable CUDA backend, and PR #1 (`feat/whisper-cpp-engine`) kept as reference only.

## Borrowed design

Prior art: `phonology024/babelscribe` @ f507605 (scratch clone, not a dependency).
It is a subtitle engine, not an interview workspace: no diarization, no editor, no
persistent job history. What is worth taking is packaging and process handling.

### 1. Pinned binary asset with a receipt

- One pinned release tag (`BINARY_TAG = "v0.4.0"`, `backend.py:27`), with a small
  `LATER` table (`backend.py:41`) for assets first published in a later build. Never
  "latest": a shipped version must not silently run a different whisper.cpp next month.
- sha256 per asset is checked before anything is unpacked or run (`backend.py:28-29`).
- After unpack, a receipt JSON is written next to the binary (asset, source, tag,
  sha256, verified flag, extraction digests). `doctor` re-hashes and reports drift.
- Unpack into a staging directory outside the search path, then one `os.replace` into
  place, with a PermissionError retry loop for Windows AV holds. A half-installed
  binary never looks installed.
- Cross-platform lock file (`fcntl.flock` / `msvcrt.locking`) around the download, with
  a re-check after acquiring the lock ("the one we waited for installed it").
- An environment override (their `BABELSCRIBE_WHISPER_BIN`) plus a `--bin` flag, and a
  hard error listing the published `(os, arch, flavor)` set with the cmake commands to
  build an unpublished one yourself.

Why it matters here: the current installers choose CUDA 12.8 wheels whenever
`nvidia-smi` exists and leave base dependencies unpinned. A per-platform pinned binary
with a checksum is the direct antidote to that failure mode.

### 2. Flavor selection as an explicit matrix

Their published set (`backend.py:59-64`):

    ("windows", "x64", "vulkan"), ("windows", "x64", "cpu"),
    ("linux",   "x64", "vulkan"), ("linux",   "x64", "cuda"), ("linux", "x64", "cpu"),
    ("macos",   "arm64", "metal"), ("macos", "x64", "cpu")

Absent on purpose: no Windows CUDA, no Linux arm64, no macOS x64 Metal. Vulkan covers
Windows/Linux across vendors; Metal covers Apple Silicon; CUDA is optional extra.

- `vulkan_loader_missing()` (`backend.py:69`) probes `libvulkan.so.1` /
  `vulkan-1.dll` with `ctypes.CDLL` (milliseconds, starts no driver). If the loader is
  absent, fall back to the CPU asset with an actionable message (install `libvulkan1`,
  or update the graphics driver).
- Ranking is GPU-before-CPU among downloaded binaries, except when the GPU build
  cannot start. This is the "backend probe" for option C, already debugged.

### 3. Device discovery by asking the binary

- Parse `ggml_(vulkan|cuda|metal): N = name|detail` lines from the binary's own output
  (`--help` and a one-second silent-wav load). `pick_device` (`backend.py:410`)
  prefers discrete devices via `uma: 0` in the detail so an integrated Intel/AMD APU
  does not win by enumeration order.
- Classify startup failures: missing shared library / Windows `0xC0000135`
  (`DLL_NOT_FOUND`, `backend.py:343`) and illegal instruction
  (`0xC000001D` / SIGILL, `backend.py:397`), then delete the cached binary and
  re-fetch once - a self-healing probe.
- On Windows wrap the subprocess in `SetErrorMode(SEM_FAILCRITICALERRORS)` so a
  missing-DLL message box cannot hang a headless server.

Why it matters here: `compute_devices.py` currently enumerates `cpu` plus CUDA only
(`compute_devices.py:122,140-147`). Asking the binary gives the observed backend
identity that belongs in `observed_compute_json` (records.md declares it as opaque
nullable TEXT, so no schema change is needed).

### 5. Memory-fit model selection

- `ram.py` reads total RAM from `/proc/meminfo` (with cgroup v1/v2 limits),
  `GlobalMemoryStatusEx` on Windows, `sysctl` + `vm_stat` on macOS. No dependency.
- Measured per-model cost table plus `MARGIN_MB = 512` (`ram.py:21`) and a linear
  `LENGTH_MB_PER_MIN = 11` per minute of audio (`ram.py:24,133`). Pick the largest
  model that fits and say so; warn otherwise.

Why it matters here: `model_registry.py` is richer in models but has no fit check, and
CUDA OOM currently has no automatic fallback. A computed "does this fit before
submission" is cheap and prevents the failure outright.

## Open questions for the engine interface

1. `-mc 0` vs `--prompt`. whisper.cpp suppresses repeat-loop hallucination with
   `-mc 0`, but ignores `--prompt` while `-mc 0` is set (babelscribe
   `transcribe.py:98-103` drops back to the default context whenever a prompt is
   given). Correction dictionaries and language hints are prompt-shaped today, so an
   engine interface cannot offer both a vocabulary prompt and unconditional
   anti-loop context suppression. Decide a policy before the interface is frozen: a
   per-job choice, prompt on the first window only, or neither. The current
   faster-whisper path uses a hotwords/initial-prompt argument and does not have this
   coupling.
2. Word timestamps. whisper.cpp `-ojf` emits token-level offsets directly; faster-whisper
   aligns words from cross-attention. Parity on real interview audio is unmeasured and
   needs a diff (babelscribe `align.py` is a usable char-level comparison tool), and
   fine-tunes may degrade or drop timestamps entirely.
3. Tail silence and trailing words. babelscribe pads ~1 s of silence with ffmpeg
   `apad` (`transcribe.py:36`) because Whisper tends to drop the last words on abrupt
   endings. Confirm whether the current pipeline already does this before copying it.
4. Observed backend fields. Which keys belong in `observed_compute_json` (engine,
   flavor/backend, device name, context flags) is a worker-adapter decision; the
   repository must treat that JSON as opaque and not pin CTranslate2 key names.
5. Diarization is out of scope for the ASR interface. pyannote stays torch-bound; the
   sherpa-onnx route in babelscribe `docs/speaker-diarization.md` is the candidate
   experiment (unverified on our data).

## Not yet written

- Engine interface contract (capabilities probe, prepare, transcribe, cancel, cleanup).
- Seam against the OS process adapter that SQLite task 09 will own.
- Per-platform support matrix.
- ADR 0001 (ASR engine strategy) and the diarization portability note.
