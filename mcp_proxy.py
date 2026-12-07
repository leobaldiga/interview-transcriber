"""
whisper-mcp proxy — exposes the Interview Transcriber app (FastAPI on :8765)
to LLM clients as an MCP (Streamable HTTP) tool server.

This is a thin proxy: it owns no models and does no GPU work. It discovers
audio files in the app's uploads/ dir, submits transcription jobs through the
app's existing /api/transcribe endpoint (so outputs land in
outputs/<group>/<job_id>/ exactly as the web UI produces them), polls job
status, and returns transcript content for completed jobs.

Transport: Streamable HTTP at /mcp on port 8002 (same as any Streamable HTTP
MCP server). Note: with mcp >= 1.28 the endpoint is /mcp (NO trailing slash) —
/mcp/ 307-redirects to /mcp.

Run:
    ./.venv/bin/pip install -r requirements-mcp.txt
    ./.venv/bin/python mcp_proxy.py
"""

from __future__ import annotations

import base64
import hashlib
import json
import math
import os
import re
import subprocess
import time
import unicodedata
from pathlib import Path
from typing import Any

import httpx
from mcp.server.fastmcp import FastMCP
from mcp.server.transport_security import TransportSecuritySettings

# --- Configuration (env-overridable) -----------------------------------------
TRANSCRIBER_URL = os.getenv("TRANSCRIBER_URL", "http://localhost:8765").rstrip("/")
# Repo root of the interview-transcriber app (where uploads/ and outputs/ live).
TRANSCRIBER_DIR = Path(os.getenv("TRANSCRIBER_DIR", Path(__file__).resolve().parent))
UPLOADS_DIR = Path(os.getenv("UPLOADS_DIR", TRANSCRIBER_DIR / "uploads"))
OUTPUTS_DIR = Path(os.getenv("OUTPUTS_DIR", TRANSCRIBER_DIR / "outputs"))
JOBS_INDEX = OUTPUTS_DIR / "jobs.json"

PORT = int(os.getenv("PORT", "8002"))
HOST = os.getenv("HOST", "0.0.0.0")
# Warn (non-blocking) when free VRAM drops below this many MiB.
VRAM_WARN_MB = int(os.getenv("VRAM_WARN_MB", "2048"))
# Truncate transcript text returned in get_job() to keep tool responses small.
MAX_TRANSCRIPT_CHARS = int(os.getenv("MAX_TRANSCRIPT_CHARS", "4000"))

AUDIO_EXTS = {".mp3", ".wav", ".m4a", ".ogg", ".flac", ".mp4", ".webm", ".aac"}
MAX_SEGMENT_RESPONSE_BYTES = 64 * 1024
MAX_SEGMENTS_PER_RESPONSE = 100
MAX_SEGMENT_DURATION_S = 5.0
MAX_SEGMENT_TEXT_CHARS = 240
MAX_SEGMENT_WORDS = 80
SEGMENT_PAUSE_S = 1.5
MAX_LIST_JOBS_RESPONSE_BYTES = 8192
MAX_LIST_JOBS_LIMIT = 20
MAX_SEARCH_RESPONSE_BYTES = 12 * 1024
MAX_SEARCH_TRANSCRIPTS = 50
MAX_SEARCH_SOURCE_BYTES = 50 * 1024 * 1024

# Host header values the Streamable HTTP transport will accept (DNS-rebinding
# protection rejects anything not listed; no "*" wildcard, only exact matches
# and "host:*" port patterns). The default covers localhost-family host headers
# plus the usual Docker client routes (the open-webui service name and
# host.docker.internal). Operators whose clients send a LAN or VPN address, or a
# DNS name, allow those host headers via MCP_ALLOWED_HOSTS.
# Override via comma-separated MCP_ALLOWED_HOSTS; setting it REPLACES the
# default list entirely, so include every host header clients may send.
_DEFAULT_ALLOWED_HOSTS = [
    "whisper-mcp:*",
    "host.docker.internal:*",
    "localhost:*",
    "127.0.0.1:*",
    "[::1]:*",
]
_allowed_hosts = (
    [h.strip() for h in os.getenv("MCP_ALLOWED_HOSTS", "").split(",") if h.strip()]
    or _DEFAULT_ALLOWED_HOSTS
)
mcp = FastMCP(
    "interview-transcriber",
    transport_security=TransportSecuritySettings(allowed_hosts=_allowed_hosts),
)


# --- Whisper model catalogue (proxied from the transcriber) ------------------
# The proxy owns no model catalogue. GET /api/models on the transcriber is the
# only source of ids, availability, and the effective default; a static list
# here would make removed or renamed models look valid again.
#
# Degraded modes are per-upstream and in-memory: a failed refresh serves the
# last successful payload marked stale (up to MODEL_CACHE_TTL_SECONDS), and a
# failed refresh never resets that clock. A 404 means the upstream predates the
# endpoint, so it is reported immediately instead of serving stale data.

MODEL_CACHE_TTL_SECONDS = 300.0

# upstream URL -> {"payload": dict, "fetched_at": monotonic seconds}
_MODEL_CACHE: dict[str, dict[str, Any]] = {}


class ModelCatalogueUnavailable(Exception):
    """The catalogue could not be obtained and no usable cache exists."""

    def __init__(self, message: str, code: str):
        super().__init__(message)
        self.message = message
        self.code = code


def _adapter_entry(entry: dict[str, Any]) -> dict[str, Any]:
    """Map one /api/models entry onto the legacy MCP model shape.

    Legacy fields (model, params, vram_gb, speed, accuracy, note) keep their
    names and string types; availability is surfaced additively so existing
    clients that ignore unknown keys keep working.
    """
    vram = entry.get("estimated_vram_gb")
    vram_text = f"~{vram:g}" if isinstance(vram, (int, float)) else "unknown"
    return {
        "model": entry.get("id"),
        "params": entry.get("params") or "unknown",
        "vram_gb": vram_text,
        "speed": entry.get("speed_note") or "unknown",
        "accuracy": entry.get("accuracy_note") or "unknown",
        "note": entry.get("note") or "",
        # Additive availability metadata (not part of the legacy contract).
        "present": entry.get("present"),
        "download_required": entry.get("download_required"),
        "verified_usable": entry.get("verified_usable"),
        "aliases": list(entry.get("aliases") or []),
    }


async def _fetch_model_catalogue() -> dict[str, Any]:
    """Return the transcriber's catalogue, with stale fallback.

    Raises ModelCatalogueUnavailable when the upstream is down and the cache is
    empty or older than MODEL_CACHE_TTL_SECONDS, or when the upstream 404s.
    """
    url = f"{TRANSCRIBER_URL}/api/models"
    cached = _MODEL_CACHE.get(url)
    try:
        async with httpx.AsyncClient(timeout=5.0) as c:
            r = await c.get(url)
            if r.status_code == 404:
                # Never serve stale here: a 404 means the running app predates
                # the endpoint, so cached data would describe a different build.
                raise ModelCatalogueUnavailable(
                    "The transcriber at "
                    f"{TRANSCRIBER_URL} does not expose /api/models — it needs to be "
                    "upgraded to a version that ships the packaged model catalogue.",
                    "UPSTREAM_NEEDS_UPGRADE",
                )
            r.raise_for_status()
            payload = r.json()
    except ModelCatalogueUnavailable:
        raise
    except Exception as exc:
        if cached is not None:
            age = time.monotonic() - cached["fetched_at"]
            if age <= MODEL_CACHE_TTL_SECONDS:
                stale = dict(cached["payload"])
                stale["stale"] = True
                stale["age_seconds"] = int(age)
                return stale
        raise ModelCatalogueUnavailable(
            f"The transcriber's model catalogue is unavailable ({exc}). "
            "Check that the app is running and reachable.",
            "CATALOGUE_UNAVAILABLE",
        ) from exc

    _MODEL_CACHE[url] = {"payload": payload, "fetched_at": time.monotonic()}
    fresh = dict(payload)
    fresh["stale"] = False
    fresh["age_seconds"] = 0
    return fresh


def _catalogue_models(payload: dict[str, Any]) -> list[dict[str, Any]]:
    return [_adapter_entry(m) for m in payload.get("models") or []]


def _resolve_catalogue_model(payload: dict[str, Any], requested: str) -> str | None:
    """Resolve an accepted identifier (canonical id or alias) to a canonical id."""
    if not requested:
        return None
    for entry in payload.get("models") or []:
        if entry.get("id") == requested:
            return entry["id"]
        if requested in (entry.get("aliases") or []):
            return entry["id"]
    return None


# --- Helpers -----------------------------------------------------------------

def _probe_duration(path: Path) -> float | None:
    try:
        out = subprocess.check_output(
            ["ffprobe", "-v", "error", "-show_entries", "format=duration",
             "-of", "default=noprint_wrappers=1:nokey=1", str(path)],
            stderr=subprocess.DEVNULL, timeout=15,
        ).decode().strip()
        return float(out)
    except Exception:
        return None


def _load_jobs_index() -> list[dict]:
    try:
        if JOBS_INDEX.exists():
            return json.loads(JOBS_INDEX.read_text(encoding="utf-8"))
    except Exception:
        pass
    return []


# 8-hex-char hash prefix the transcriber app prepends to every upload (can
# stack, e.g. "e36f1af0_09ae599a_<orig>"). Strip ALL leading such prefixes so
# sibling copies and web-UI-submitted (un-prefixed) jobs match the same base.
# Only strip prefixes that contain a hex letter a-f — pure-digit 8-char prefixes
# are dates (e.g. 20260416_), not hashes.
_HEX_PREFIX_RE = re.compile(r"^([0-9a-f]{8})_")


def _normalize_name(name: str) -> str:
    name = os.path.basename(name)
    while True:
        m = _HEX_PREFIX_RE.match(name)
        if not m or not any(c in "abcdef" for c in m.group(1)):
            break
        name = name[m.end():]
    return name


def _completed_jobs_by_base() -> dict[str, list[dict]]:
    """Map normalized base filename -> [{id, group}, ...] for completed jobs."""
    out: dict[str, list[dict]] = {}
    for j in _load_jobs_index():
        if j.get("status") == "complete" and j.get("filename"):
            base = _normalize_name(j["filename"])
            jid = j.get("id") or j.get("job_id")
            if jid:
                files = j.get("files") or {}
                out.setdefault(base, []).append({
                    "id": jid,
                    "group": j.get("group"),
                    "timestamped_transcript_available": bool(
                        files.get("json") if isinstance(files, dict) else False
                    ),
                })
    return out


def _list_uploads(group: str | None = None) -> list[dict]:
    """List uploaded audio files, optionally filtered to those with a completed
    job in `group` (case-insensitive exact match on the job's group name).
    """
    if not UPLOADS_DIR.exists():
        return []
    done = _completed_jobs_by_base()  # base filename -> completed-job metadata
    group_norm = group.strip().lower() if group else None
    out = []
    for p in sorted(UPLOADS_DIR.iterdir()):
        if not p.is_file() or p.suffix.lower() not in AUDIO_EXTS:
            continue
        entries = done.get(_normalize_name(p.name), [])
        groups = sorted({e["group"] for e in entries if e.get("group")})
        if group_norm is not None:
            entries = [e for e in entries if (e.get("group") or "").strip().lower() == group_norm]
            if not entries:
                continue  # file has no completed job in the requested group — skip
        job_ids = [e["id"] for e in entries]
        out.append({
            "name": p.name,
            "path": str(p),
            "size_mb": round(p.stat().st_size / 1024 / 1024, 1),
            "duration_s": _probe_duration(p),
            "transcribed": bool(job_ids),
            "job_ids": job_ids,
            "groups": groups,
            "timestamped_transcript_available": any(
                e.get("timestamped_transcript_available") for e in entries
            ),
        })
    return out


def _list_groups() -> list[dict]:
    """Distinct groups across all jobs with counts, for discovery."""
    counts: dict[str, int] = {}
    for j in _load_jobs_index():
        g = (j.get("group") or "").strip()
        if g:
            counts[g] = counts.get(g, 0) + 1
    return [{"group": g, "job_count": n} for g, n in sorted(counts.items(), key=lambda kv: -kv[1])]


async def _get_vram() -> dict[str, Any] | None:
    try:
        async with httpx.AsyncClient(timeout=5.0) as c:
            r = await c.get(f"{TRANSCRIBER_URL}/api/vram")
            r.raise_for_status()
            return r.json()
    except Exception:
        return None


def _parse_free_vram_mb(vram: dict | None) -> int | None:
    if not vram:
        return None
    try:
        total = float(vram.get("vram_total", "").split()[0]) if vram.get("vram_total") else None
        used = float(vram.get("vram_used", "").split()[0]) if vram.get("vram_used") else None
        if total is not None and used is not None:
            return int((total - used) * 1024)
    except Exception:
        pass
    return None


async def _get_compute_settings() -> dict[str, Any] | None:
    """Fetch the app's saved compute settings (selected device etc.)."""
    try:
        async with httpx.AsyncClient(timeout=5.0) as c:
            r = await c.get(f"{TRANSCRIBER_URL}/api/compute/settings")
            r.raise_for_status()
            return r.json()
    except Exception:
        return None


async def _selected_device_summary() -> dict[str, Any] | None:
    """Best-effort summary of the currently selected processing device."""
    settings = await _get_compute_settings()
    if not settings or settings.get("resolution_error") or settings.get("needs_selection"):
        return None
    resolved = settings.get("resolved") or {}
    if not resolved:
        return None
    return {
        "backend": resolved.get("backend"),
        "id": resolved.get("id"),
        "name": settings.get("resolved_device_name"),
    }


def _is_cjk_or_thai(text: str) -> bool:
    return any(
        0x0E00 <= ord(char) <= 0x0E7F
        or 0x4E00 <= ord(char) <= 0x9FFF
        or 0x3000 <= ord(char) <= 0x303F
        for char in text
    )


def _join_transcript_words(words: list[str]) -> str:
    combined = "".join(words)
    return combined if _is_cjk_or_thai(combined) else " ".join(words)


def _continues_thai_combining_sequence(previous_text: str, next_text: str) -> bool:
    if not previous_text or not next_text:
        return False
    next_char = next_text[0]
    if not (0x0E00 <= ord(next_char) <= 0x0E7F and unicodedata.category(next_char).startswith("M")):
        return False
    for char in reversed(previous_text):
        if not unicodedata.category(char).startswith("M"):
            return 0x0E00 <= ord(char) <= 0x0E7F
    return False


def _valid_time_bound(value: Any) -> bool:
    if not isinstance(value, (int, float)) or isinstance(value, bool):
        return False
    try:
        return math.isfinite(value) and value >= 0
    except OverflowError:
        return False


def _segment_transcript_words(words: list[dict], content_hash: str) -> list[dict]:
    segments: list[dict] = []
    current: list[dict] = []

    def finish():
        if not current:
            return
        source_words = [word["text"] for word in current]
        segments.append({
            "segment_id": f"{content_hash[:16]}-{len(segments):06d}",
            "start_s": min(word["start"] for word in current),
            "end_s": max(word["end"] for word in current),
            "speaker": current[0]["speaker"],
            "text": _join_transcript_words(source_words),
            "_words": current.copy(),
        })
        current.clear()

    for word in words:
        if current:
            next_text = _join_transcript_words(
                [item["text"] for item in current] + [word["text"]]
            )
            speaker_changed = word["speaker"] != current[-1]["speaker"]
            joins_combining_mark = (
                not speaker_changed
                and _continues_thai_combining_sequence(current[-1]["text"], word["text"])
            )
            current_end = max(item["end"] for item in current)
            proposed_end = max(current_end, word["end"])
            should_break = speaker_changed or (
                not joins_combining_mark
                and (
                    word["start"] - current_end > SEGMENT_PAUSE_S
                    or proposed_end - current[0]["start"] > MAX_SEGMENT_DURATION_S
                    or len(current) >= MAX_SEGMENT_WORDS
                    or len(next_text) > MAX_SEGMENT_TEXT_CHARS
                )
            )
            if should_break:
                finish()
        current.append(word)
    finish()
    return segments


def _encode_segment_cursor(
    content_hash: str, next_index: int, start_s: float | None, end_s: float | None,
    max_segments: int, include_words: bool,
) -> str:
    data = {
        "v": 1,
        "sha256": content_hash,
        "next_index": next_index,
        "start_s": start_s,
        "end_s": end_s,
        "max_segments": max_segments,
        "include_words": include_words,
    }
    return base64.urlsafe_b64encode(
        json.dumps(data, separators=(",", ":"), allow_nan=False).encode()
    ).decode().rstrip("=")


def _decode_segment_cursor(cursor: str) -> dict | None:
    if not cursor or len(cursor) > 2048 or not re.fullmatch(r"[A-Za-z0-9_-]+", cursor):
        return None
    try:
        padded = cursor + "=" * (-len(cursor) % 4)
        value = json.loads(base64.urlsafe_b64decode(padded).decode("utf-8"))
    except (ValueError, UnicodeDecodeError, json.JSONDecodeError):
        return None
    return value if isinstance(value, dict) else None


def _response_size(value: dict) -> int:
    return len(json.dumps(value, ensure_ascii=False, separators=(",", ":")).encode("utf-8"))


def _with_response_bytes(value: dict) -> dict:
    """Add the serialized UTF-8 size of a response, including the size field."""
    value["response_bytes"] = 0
    while True:
        size = _response_size(value)
        if value["response_bytes"] == size:
            return value
        value["response_bytes"] = size


def _encode_jobs_cursor(
    group_filter: str | None,
    filename_filter: str | None,
    created_at: str,
    job_id: str,
) -> str:
    data = {
        "v": 1,
        "group": group_filter,
        "filename": filename_filter,
        "created_at": created_at,
        "id": job_id,
    }
    return base64.urlsafe_b64encode(
        json.dumps(data, separators=(",", ":"), ensure_ascii=False).encode("utf-8")
    ).decode("ascii").rstrip("=")


def _decode_jobs_cursor(cursor: str) -> dict | None:
    if not cursor or len(cursor) > 2048 or not re.fullmatch(r"[A-Za-z0-9_-]+", cursor):
        return None
    try:
        padded = cursor + "=" * (-len(cursor) % 4)
        value = json.loads(base64.urlsafe_b64decode(padded).decode("utf-8"))
    except (ValueError, UnicodeDecodeError, json.JSONDecodeError):
        return None
    if (
        not isinstance(value, dict)
        or value.get("v") != 1
        or not isinstance(value.get("created_at"), str)
        or not isinstance(value.get("id"), str)
    ):
        return None
    return value



def _search_response(value: dict) -> dict:
    value["response_bytes"] = 0
    for _ in range(3):
        value["response_bytes"] = _response_size(value)
    return value


def _search_cursor(index: int, fingerprint: str) -> str:
    encoded = json.dumps(
        {"index": index, "fingerprint": fingerprint},
        separators=(",", ":"),
    ).encode("utf-8")
    return base64.urlsafe_b64encode(encoded).decode("ascii").rstrip("=")


def _search_cursor_index(cursor: str | None, fingerprint: str, candidate_count: int) -> int | None:
    if cursor is None:
        return 0
    if not isinstance(cursor, str) or len(cursor) > 512 or not re.fullmatch(r"[A-Za-z0-9_-]+", cursor):
        return None
    try:
        padded = cursor + "=" * (-len(cursor) % 4)
        value = json.loads(base64.urlsafe_b64decode(padded).decode("utf-8"))
    except (ValueError, UnicodeDecodeError, json.JSONDecodeError):
        return None
    index = value.get("index") if isinstance(value, dict) else None
    if (
        not isinstance(index, int)
        or isinstance(index, bool)
        or index < 0
        or index > candidate_count
        or value.get("fingerprint") != fingerprint
    ):
        return None
    return index


def _search_snippet(text: str, hit_start: int, query_length: int, context_chars: int) -> dict:
    left_context = max(0, context_chars - min(query_length, context_chars)) // 2
    start = max(0, hit_start - left_context)
    end = min(len(text), start + context_chars)
    if end - start < context_chars:
        start = max(0, end - context_chars)

    if start and start < len(text) and _continues_thai_combining_sequence(text[:start], text[start:]):
        while start < end and unicodedata.category(text[start]).startswith("M"):
            start += 1
    if end < len(text) and _continues_thai_combining_sequence(text[start:end], text[end:]):
        while end > start and unicodedata.category(text[end - 1]).startswith("M"):
            end -= 1
        if end > start and 0x0E00 <= ord(text[end - 1]) <= 0x0E7F:
            end -= 1

    return {
        "line_no": text.count("\n", 0, hit_start) + 1,
        "snippet": text[start:end],
        "truncated": start > 0 or end < len(text),
        "truncation_label": "snippet truncated" if start > 0 or end < len(text) else None,
    }


async def _fetch_segment_source(job_id: str) -> tuple[dict | None, dict | None, dict | None]:
    """Fetch a completed job and its JSON through the app's read-only API."""
    try:
        async with httpx.AsyncClient(timeout=15.0) as client:
            job_response = await client.get(f"{TRANSCRIBER_URL}/api/jobs/{job_id}")
            if job_response.status_code == 404:
                return None, None, {"error": "unknown_job", "message": f"Unknown job_id: {job_id}"}
            job_response.raise_for_status()
            job = job_response.json()
    except Exception as exc:
        return None, None, {"error": "job_fetch_failed", "message": f"Failed to fetch job: {type(exc).__name__}: {exc}"}

    if not isinstance(job, dict):
        return None, None, {"error": "malformed_job", "message": "Job API response was not an object."}
    status = job.get("status")
    if status != "complete":
        if status == "error":
            return job, None, {
                "error": "job_failed",
                "message": job.get("error") or "Job failed.",
                "job_status": status,
            }
        if status in ("queued", "transcribing", "diarizing", "merging", "building_outputs"):
            return job, None, {
                "error": "job_not_complete",
                "message": "Transcript timestamps are available only after the job is complete.",
                "job_status": status,
            }
        return job, None, {
            "error": "unknown_job_status",
            "message": "The app returned an unrecognized job status; it was not treated as complete.",
            "job_status": status,
        }

    try:
        async with httpx.AsyncClient(timeout=30.0) as client:
            preview_response = await client.get(
                f"{TRANSCRIBER_URL}/api/preview/{job_id}/json"
            )
            if preview_response.status_code == 404:
                return job, None, {
                    "error": "timing_unavailable",
                    "message": (
                        "No readable JSON timestamp artifact is available; plaintext-only "
                        "transcripts have no timing and timestamps were not estimated."
                    ),
                    "timing_available": False,
                }
            preview_response.raise_for_status()
            envelope = preview_response.json()
    except Exception as exc:
        return job, None, {
            "error": "timestamped_artifact_fetch_failed",
            "message": f"Failed to fetch transcript JSON preview: {type(exc).__name__}: {exc}",
        }

    if (
        not isinstance(envelope, dict)
        or not isinstance(envelope.get("content"), str)
        or not isinstance(envelope.get("filename"), str)
    ):
        return job, None, {
            "error": "malformed_timestamped_artifact",
            "message": "JSON preview must contain string fields 'content' and 'filename'.",
        }
    try:
        payload = json.loads(envelope["content"])
    except (TypeError, ValueError, json.JSONDecodeError):
        return job, None, {
            "error": "malformed_timestamped_artifact",
            "message": "The JSON preview content is not valid JSON.",
        }
    if (
        not isinstance(payload, dict)
        or not isinstance(payload.get("info"), dict)
        or not isinstance(payload.get("speakers"), list)
        or any(not isinstance(speaker, str) for speaker in payload.get("speakers", []))
        or not isinstance(payload.get("words"), list)
    ):
        return job, None, {
            "error": "malformed_timestamped_artifact",
            "message": "Transcript JSON must contain info, speakers, and words fields of the expected types.",
        }
    info = payload["info"]
    if (
        ("language" in info and info["language"] is not None and not isinstance(info["language"], str))
        or any(
            key in info and info[key] is not None and not _valid_time_bound(info[key])
            for key in ("language_probability", "duration")
        )
    ):
        return job, None, {
            "error": "malformed_timestamped_artifact",
            "message": "Transcript info contains an invalid language, probability, or duration value.",
        }

    normalized_words = []
    previous_start = -1
    for index, word in enumerate(payload["words"]):
        if (
            not isinstance(word, dict)
            or not isinstance(word.get("text"), str)
            or not _valid_time_bound(word.get("start"))
            or not _valid_time_bound(word.get("end"))
            or word["end"] < word["start"]
            or "speaker" not in word
            or (word["speaker"] is not None and not isinstance(word["speaker"], str))
        ):
            return job, None, {
                "error": "malformed_timestamped_artifact",
                "message": f"Transcript word {index} has invalid text, timestamps, or speaker label.",
            }
        if word["start"] < previous_start:
            return job, None, {
                "error": "malformed_timestamped_artifact",
                "message": f"Transcript word {index} starts before the preceding word.",
            }
        previous_start = word["start"]
        normalized_words.append({
            "text": word["text"],
            "start": word["start"],
            "end": word["end"],
            "speaker": word.get("speaker"),
        })
    return job, {
        "envelope": envelope,
        "payload": payload,
        "words": normalized_words,
        "content_hash": hashlib.sha256(envelope["content"].encode("utf-8")).hexdigest(),
    }, None


# --- Tools -------------------------------------------------------------------

@mcp.tool()
async def list_whisper_models() -> dict:
    """List available Whisper transcription models with VRAM / speed / accuracy notes.

    VRAM notes are indicative; the actual device is whatever the app's saved
    compute settings select (call get_compute_selection() to see it). A small
    card (e.g. a 4 GB GTX 1050 Ti) may not fit large-class models — prefer
    large-v3-turbo / medium / small there.

    IMPORTANT for the assistant: before calling transcribe_audio(), you MUST ask
    the user which model to use. Present these options (call this tool to fetch
    them) and let the user choose. Default recommendation when unsure: use the
    'default' field returned here.
    """
    try:
        catalogue = await _fetch_model_catalogue()
    except ModelCatalogueUnavailable as exc:
        return {
            "error": exc.message,
            "error_code": exc.code,
            "models": [],
            "default": None,
        }

    selection = await _selected_device_summary()
    if selection and selection.get("backend") == "cuda":
        coresident_note = (
            f"Transcription runs on the selected GPU ({selection.get('name') or selection.get('id')}). "
            "Its free VRAM is what matters for model fit. On a small card (e.g. 4 GB), "
            "prefer large-v3-turbo / medium / small. Note: the app serializes its own "
            "workers, but it cannot coordinate with other processes on that GPU — an "
            "LLM server on the same card can still cause out-of-memory errors."
        )
    elif selection and selection.get("backend") == "cpu":
        coresident_note = (
            "Transcription resolves to CPU (either explicitly saved or because no GPU "
            "is available) — models will run much slower than on a GPU. Pick a GPU in "
            "the app's Compute settings if speed matters."
        )
    else:
        coresident_note = (
            "No transcription device is configured yet (or the saved one is unavailable). "
            "Submissions without a device override will be rejected until a device is "
            "selected in the app's Compute settings."
        )
    result = {
        "default": catalogue.get("effective_default"),
        "coresident_note": coresident_note,
        "selected_device": selection,
        "models": _catalogue_models(catalogue),
        # Additive degraded-mode metadata (legacy clients ignore unknown keys).
        "stale": bool(catalogue.get("stale")),
        "age_seconds": catalogue.get("age_seconds", 0),
    }
    config_error = catalogue.get("configuration_error")
    if config_error:
        result["configuration_error"] = config_error
    inventory = catalogue.get("inventory")
    if inventory:
        result["inventory"] = inventory
    return result


@mcp.tool()
def list_audio_files(group: str = "") -> dict:
    """List audio files available for transcription from the app's uploads/ dir.

    Returns name, path, size (MB), duration (s), the group(s) any completed
    transcript belongs to, whether the file has already been transcribed, and
    whether timestamped JSON is available.
    Drop new files into the app's uploads/ directory on the host to make them
    appear here.

    IMPORTANT for efficiency: if you're looking for a file within a known
    research group/project (e.g. "ARINT", "MCP"), pass `group` to narrow the
    list instead of listing every file and scanning titles yourself. Call
    list_groups() first if you don't know the exact group name. For finding
    a file by topic/content rather than filename, use search_transcripts()
    instead — it searches inside transcripts, not just filenames.

    Args:
        group: Optional. Only return files with a completed transcript in this
            group (case-insensitive exact match). Leave empty to list all files.

    Pass any 'path' (or 'name') to transcribe_audio().
    """
    files = _list_uploads(group=group or None)
    return {
        "uploads_dir": str(UPLOADS_DIR),
        "group_filter": group or None,
        "count": len(files),
        "files": files,
        "note": "Pass a 'path' value to transcribe_audio(). Files with "
                "'transcribed': true already have a completed transcript — use "
                "read_transcript_segments(job_id) with one of that file's 'job_ids' "
                "for timestamp-aware retrieval; read_transcript_chunk(job_id) is "
                "legacy plaintext only. Use get_job(job_id) for "
                "metadata/status). Use list_groups() or search_transcripts() to narrow.",
    }


@mcp.tool()
async def get_compute_selection() -> dict:
    """Get the transcriber's saved compute selection, plus the per-device VRAM inventory.

    'selected' resolves the TRANSCRIPTION role (the diarization device follows
    its own saved setting — returned raw under 'diarization_setting'; a
    'same_as_transcription' entry follows this job's transcription device).
    Returns {selected: {backend, id, name} | null, needs_selection, devices: [...]}.
    If needs_selection is true, no default device is configured — the user must
    pick one in the app's Compute settings (or pass a device override to
    transcribe_audio()) before jobs will be accepted.
    """
    settings = await _get_compute_settings()
    vram = await _get_vram()
    if not settings:
        return {"error": "Could not reach the transcriber app's compute settings API."}
    resolved = settings.get("resolved") or {}
    return {
        "selected": {
            "backend": resolved.get("backend"),
            "id": resolved.get("id"),
            "name": settings.get("resolved_device_name"),
        } if resolved else None,
        "needs_selection": bool(settings.get("needs_selection")),
        "resolution_error": settings.get("resolution_error"),
        "diarization_setting": ((settings.get("settings") or {}).get("diarization") or {}).get("device"),
        "devices": (vram or {}).get("devices", []),
    }


@mcp.tool()
def list_groups() -> dict:
    """List the distinct output groups used across all transcription jobs, with
    job counts for each. Use this to discover valid `group` values before
    calling list_audio_files(group=...) or list_jobs(group=...) /
    search_transcripts(group=...) to narrow results, instead of listing every
    file/job in the whole system.
    """
    groups = _list_groups()
    return {"count": len(groups), "groups": groups}


@mcp.tool()
async def transcribe_audio(
    audio_path: str,
    whisper_model: str,
    language: str = "auto",
    num_speakers: int = 0,
    group: str = "MCP",
    transcription_device: str = "",
    diarization_device: str = "",
    whisper_compute_type: str = "",
) -> dict:
    """Submit an audio file for transcription + diarization through the Interview Transcriber app.

    IMPORTANT for the assistant: you MUST confirm the whisper model choice with
    the user before calling this tool. Call list_whisper_models() to show options.
    If whisper_model is empty or not in the supported list, this tool returns the
    model list and asks you to re-call with a valid model.

    The job runs on the app's existing async queue (one GPU job at a time), so it
    returns immediately with a job_id. Poll get_job(job_id) until status == 'done',
    then prefer read_transcript_segments(job_id) for timestamp-aware retrieval.

    Args:
        audio_path: Path to the audio file. Absolute, or a name resolved under the
            app's uploads/ dir (e.g. "20260401_ARINT003.mp3"). Use list_audio_files().
        whisper_model: REQUIRED. One of the models from list_whisper_models().
        language: ISO 639-1 code (e.g. "en", "th") or "auto" to auto-detect.
            Set explicitly for best non-English accuracy.
        num_speakers: Optional hint for diarization (exact speaker count).
        group: Output group name (creates outputs/<group>/<job_id>/). Default "MCP".
        transcription_device: Optional per-job override — GPU UUID or "cpu".
            Empty = the app's saved default. The proxy never picks a GPU itself.
        diarization_device: Optional per-job override — GPU UUID, "cpu", or "same"
            (follow this job's transcription device). Empty = saved default.
        whisper_compute_type: Optional per-job precision override (e.g.
            "int8_float32"). Empty = saved default / auto policy.

    Returns:
        {job_id, status:"queued", vram, warning?} on success,
        {error, models} if whisper_model is invalid.
    """
    # Validate model choice — enforce the "ask the user first" contract.
    # The catalogue is the only authority on accepted identifiers; aliases
    # resolve to their canonical id before the request reaches the app.
    try:
        catalogue = await _fetch_model_catalogue()
    except ModelCatalogueUnavailable as exc:
        return {"error": exc.message, "error_code": exc.code}
    canonical_model = _resolve_catalogue_model(catalogue, whisper_model)
    if canonical_model is None:
        return {
            "error": (
                f"whisper_model '{whisper_model}' is not in the supported list. "
                "Ask the user which model to use, then re-call with a valid value."
            ),
            "supported_models": _catalogue_models(catalogue),
            "default": catalogue.get("effective_default"),
        }
    whisper_model = canonical_model

    # Resolve the audio file (absolute path, or name under uploads/).
    p = Path(audio_path)
    if not p.is_absolute():
        p = UPLOADS_DIR / audio_path
    if not p.exists():
        return {
            "error": f"Audio file not found: {p}. Use list_audio_files() to see "
                     f"available files in {UPLOADS_DIR}.",
            "uploads_dir": str(UPLOADS_DIR),
        }

    # Pre-flight VRAM check — device-specific, never pooled across GPUs.
    # If a per-job override names a GPU, use that device's inventory entry; if
    # the override isn't in the inventory we deliberately do NOT fall back to
    # the saved default's numbers — the app's submission validation will
    # reject or explain the unknown device.
    vram = await _get_vram()
    free_mb = None
    if transcription_device and transcription_device not in ("cpu", "same", ""):
        for dev in (vram or {}).get("devices", []):
            if dev.get("id") == transcription_device:
                free_mb = dev.get("memory_free_mib")
                break
    elif not transcription_device:
        free_mb = _parse_free_vram_mb(vram)
    warning = None
    if transcription_device == "cpu":
        warning = (
            "This job overrides transcription to CPU — expect much slower transcription."
        )
    elif free_mb is not None and free_mb < VRAM_WARN_MB:
        warning = (
            f"Low free VRAM on the target device (~{free_mb} MiB free). Consider a "
            "lighter model (large-v3-turbo / medium / small) or move to a GPU with "
            "headroom. Job submitted anyway — the app's queue serializes its own "
            "GPU work, but cannot protect against other processes on that GPU."
        )

    # Submit via the app's existing multipart endpoint (loopback). Streams the file
    # from disk so multi-GB interviews don't load fully into memory.
    try:
        async with httpx.AsyncClient(timeout=httpx.Timeout(600.0, connect=5.0)) as c:
            with open(p, "rb") as fh:
                resp = await c.post(
                    f"{TRANSCRIBER_URL}/api/transcribe",
                    files={"file": (p.name, fh, "application/octet-stream")},
                    data={
                        "language": language,
                        "num_speakers": "" if num_speakers <= 0 else str(num_speakers),
                        "group": group,
                        "whisper_model": whisper_model,
                        "transcription_device": transcription_device,
                        "diarization_device": diarization_device,
                        "whisper_compute_type": whisper_compute_type,
                    },
                )
            resp.raise_for_status()
            job_id = resp.json().get("job_id")
    except httpx.HTTPStatusError as e:
        return {"error": f"Transcriber rejected the job: {e.response.status_code} "
                         f"{e.response.text[:300]}"}
    except Exception as e:
        return {"error": f"Failed to submit job: {type(e).__name__}: {e}"}

    if not job_id:
        return {"error": "Transcriber did not return a job_id."}

    return {
        "job_id": job_id,
        "status": "queued",
        "whisper_model": whisper_model,
        "language": language,
        "group": group,
        "filename": p.name,
        "vram": vram,
        "warning": warning,
        "poll": f"Call get_job(\"{job_id}\") to check progress.",
    }


@mcp.tool()
async def get_job(job_id: str, include_preview: bool = False) -> dict:
    """Get status + result of a transcription job. Poll until status == 'done'.

    Maps the app's job statuses (queued / transcribing / diarizing / merging /
    building_outputs / complete / error) to running / done / error.

    By default, completed jobs return metadata only; transcript content belongs
    to read_transcript_segments(job_id). Set include_preview=True to also return
    the legacy bounded plaintext and timestamped previews.
    """
    try:
        async with httpx.AsyncClient(timeout=10.0) as c:
            r = await c.get(f"{TRANSCRIBER_URL}/api/jobs/{job_id}")
            if r.status_code == 404:
                return _with_response_bytes({
                    "status": "error", "error": f"Unknown job_id: {job_id}"
                })
            r.raise_for_status()
            job = r.json()
    except Exception as e:
        return _with_response_bytes({
            "status": "error",
            "error": f"Failed to fetch job: {type(e).__name__}: {e}",
        })

    status = job.get("status", "")
    if status in ("queued", "transcribing", "diarizing", "merging", "building_outputs"):
        return _with_response_bytes({
            "job_id": job_id,
            "status": "running",
            "step": job.get("step"),
            "filename": job.get("filename"),
        })
    if status == "error":
        return _with_response_bytes({
            "job_id": job_id,
            "status": "error",
            "error": job.get("error") or "job failed",
            "step": job.get("step"),
        })
    if status != "complete":
        return _with_response_bytes({
            "job_id": job_id,
            "status": "unknown",
            "job_status": status or None,
            "step": job.get("step"),
            "filename": job.get("filename"),
            "warning": "Unrecognized job status; job was not treated as complete.",
        })

    files = job.get("files", {}) or {}
    duration_s = job.get("duration")
    timestamped_available = bool((files.get("json") if isinstance(files, dict) else None))
    timestamped_preview = {
        "available": timestamped_available,
        "source": "app_json_preview" if timestamped_available else None,
        "tool": "read_transcript_segments",
        "time_unit": "seconds",
        "segments": [],
    }
    if not timestamped_available:
        timestamped_preview["warning"] = "No JSON timestamp artifact is listed for this job."
    execution = job.get("execution") or {}
    transcription_exec = execution.get("transcription") or {}
    diarization_exec = execution.get("diarization") or {}
    result = {
        "job_id": job_id,
        "status": "done",
        "filename": job.get("filename"),
        "language": job.get("language"),
        "duration_s": duration_s,
        "num_speakers": job.get("num_speakers"),
        "whisper_model": job.get("whisper_model"),
        "group": job.get("group"),
        "execution": {
            "transcription": {
                k: transcription_exec.get(k)
                for k in ("device", "device_id", "device_name", "compute_type", "elapsed_seconds")
                if transcription_exec.get(k) is not None
            },
            "diarization": {
                k: diarization_exec.get(k)
                for k in ("device", "device_id", "device_name", "elapsed_seconds")
                if diarization_exec.get(k) is not None
            },
        },
        "transcript_path": files.get("txt"),
        "srt_path": files.get("srt"),
        "json_path": files.get("json"),
        "audio_path": job.get("audio_path") or files.get("audio"),
        "timestamped_transcript_available": timestamped_available,
        "timestamped_transcript": timestamped_preview,
        "transcript_guidance": (
            "Use read_transcript_segments(job_id) to retrieve timestamped transcript content."
            if timestamped_available
            else "No timestamped transcript is listed for this job."
        ),
    }
    if include_preview:
        transcript = ""
        try:
            async with httpx.AsyncClient(timeout=15.0) as c:
                pr = await c.get(f"{TRANSCRIBER_URL}/api/preview/{job_id}/txt")
                if pr.status_code == 200:
                    transcript = pr.json().get("content", "")
        except Exception:
            pass

        truncated = False
        if len(transcript) > MAX_TRANSCRIPT_CHARS:
            transcript = (
                transcript[:MAX_TRANSCRIPT_CHARS]
                + f"\n...[preview truncated ({len(transcript) - MAX_TRANSCRIPT_CHARS} more chars); "
                f"call read_transcript_chunk('{job_id}', start_char=0) to read the full transcript]"
            )
            truncated = True
        result["transcript"] = transcript
        result["truncated"] = truncated

        if timestamped_available:
            preview = await read_transcript_segments(job_id, max_segments=3)
            if preview.get("error"):
                timestamped_preview["available"] = False
                timestamped_preview["warning"] = preview["message"]
            else:
                timestamped_preview.update({
                    key: preview[key]
                    for key in ("segments", "returned_coverage", "has_more", "next_cursor")
                })
    return _with_response_bytes(result)


@mcp.tool()
async def list_jobs(
    group: str = "",
    filename_contains: str = "",
    limit: int = 5,
    cursor: str = "",
) -> dict:
    """List transcription jobs known to the app (lightweight: no transcript bodies).

    Each entry has id, filename, group, status, language, duration, num_speakers,
    created_at, completed_at, and timestamped transcript availability. Results
    are ordered by created_at then id, ascending. Use the opaque next_cursor
    unchanged to fetch the next page; cursors are bound to the active filters.
    The limit defaults to 5 and is clamped to 1–20. Each complete response is
    limited to 8192 UTF-8 bytes; an entry that cannot fit is returned as an
    explicit item_exceeds_budget error.

    IMPORTANT for efficiency: narrow with `group` and/or `filename_contains`
    instead of listing every job and scanning it yourself. Call list_groups()
    first if you don't know the exact group name. To find jobs by topic/content
    rather than filename, use search_transcripts() instead.

    Args:
        group: Optional. Only return jobs in this group (case-insensitive exact match).
        filename_contains: Optional. Only return jobs whose filename contains this
            substring (case-insensitive).
        limit: Maximum number of entries to return (default 5, clamped to 1–20).
        cursor: Opaque continuation token returned as next_cursor.
    """
    try:
        async with httpx.AsyncClient(timeout=10.0) as c:
            r = await c.get(f"{TRANSCRIBER_URL}/api/jobs")
            r.raise_for_status()
            jobs = r.json()
    except Exception as e:
        return _with_response_bytes({
            "error": f"Failed to list jobs: {type(e).__name__}: {e}"
        })

    group_norm = group.strip().lower() if group else None
    needle = filename_contains.strip().lower() if filename_contains else None
    if group_norm is not None:
        jobs = [j for j in jobs if (j.get("group") or "").strip().lower() == group_norm]
    if needle is not None:
        jobs = [j for j in jobs if needle in (j.get("filename") or "").lower()]
    matching_count = len(jobs)

    decoded_cursor = None
    if cursor:
        decoded_cursor = _decode_jobs_cursor(cursor)
        if decoded_cursor is None:
            return _with_response_bytes({
                "error": "invalid_cursor",
                "message": "The cursor is invalid. Restart pagination without a cursor.",
            })
        if (
            decoded_cursor.get("group") != group_norm
            or decoded_cursor.get("filename") != needle
        ):
            return _with_response_bytes({
                "error": "cursor_filter_mismatch",
                "message": "The cursor was created with different filters. Restart pagination.",
            })

    def sort_key(job: dict) -> tuple[str, str]:
        return str(job.get("created_at") or ""), str(job.get("id") or "")

    jobs = sorted(jobs, key=sort_key)
    if decoded_cursor is not None:
        after = (decoded_cursor["created_at"], decoded_cursor["id"])
        jobs = [job for job in jobs if sort_key(job) > after]

    try:
        page_limit = max(1, min(MAX_LIST_JOBS_LIMIT, int(limit)))
    except (TypeError, ValueError):
        page_limit = 5

    entries = [
        {
            "id": j.get("id"),
            "filename": j.get("filename"),
            "group": j.get("group"),
            "status": j.get("status"),
            "language": j.get("language"),
            "duration": j.get("duration"),
            "num_speakers": j.get("num_speakers"),
            "created_at": j.get("created_at"),
            "completed_at": j.get("completed_at"),
            "timestamped_transcript_available": bool(
                (j.get("files") or {}).get("json")
                if isinstance(j.get("files"), dict) else False
            ),
        }
        for j in jobs
    ]
    group_filter = group or None
    filename_filter = filename_contains or None

    def response_for(page: list[dict], has_more: bool) -> dict:
        next_cursor = None
        if has_more and page:
            last = page[-1]
            next_cursor = _encode_jobs_cursor(
                group_norm, needle, str(last.get("created_at") or ""), str(last.get("id") or "")
            )
        return _with_response_bytes({
            "group_filter": group_filter,
            "filename_filter": filename_filter,
            "count": matching_count,
            "jobs": page,
            "has_more": has_more,
            "next_cursor": next_cursor,
        })

    page: list[dict] = []
    for index, entry in enumerate(entries[:page_limit]):
        candidate_page = page + [entry]
        has_more = index < len(entries) - 1
        candidate = response_for(candidate_page, has_more)
        if candidate["response_bytes"] > MAX_LIST_JOBS_RESPONSE_BYTES:
            if not page:
                return _with_response_bytes({
                    "error": "item_exceeds_budget",
                    "message": "A job entry cannot fit within the 8192-byte response budget.",
                    "suggested_filter": "Narrow with group and/or filename_contains.",
                })
            break
        page.append(entry)

    has_more = len(page) < len(entries)
    response = response_for(page, has_more)
    if response["response_bytes"] > MAX_LIST_JOBS_RESPONSE_BYTES:
        return _with_response_bytes({
            "error": "item_exceeds_budget",
            "message": "A job entry cannot fit within the 8192-byte response budget.",
            "suggested_filter": "Narrow with group and/or filename_contains.",
        })
    return response


@mcp.tool()
def search_transcripts(
    query: str,
    group: str = "",
    job_ids: list[str] | None = None,
    all_groups: bool = False,
    max_results: int = 5,
    context_chars: int = 160,
    snippets_per_hit: int = 1,
    cursor: str | None = None,
) -> dict:
    """Search transcript text only within an explicitly selected scope.

    Matching is case-insensitive substring matching, not regex. Use
    list_jobs() for filename or identifier lookups. A group or non-empty
    job_ids list scopes the search; collection-wide searching requires
    all_groups=True. Results contain bounded plaintext snippets, not timing;
    use read_transcript_segments(job_id) afterward for timestamp-aware retrieval.

    Pages contain at most 5 matching jobs by default (maximum 10), with one
    snippet per job by default (maximum 2). Snippets default to 160 characters
    (maximum 300). Each call reads at most 50 transcripts and approximately
    50 MiB of source text. Pass next_cursor unchanged to continue.

    Args:
        query: Non-empty keyword or phrase to find in transcript text.
        group: Optional case-insensitive exact group scope.
        job_ids: Optional non-empty list restricting the search to these IDs.
        all_groups: Explicitly opt in to collection-wide searching.
        max_results: Matching jobs per page, clamped to 1–10 (default 5).
        context_chars: Maximum snippet text length, clamped to 1–300 (default 160).
        snippets_per_hit: Snippets returned per job, clamped to 1–2 (default 1).
        cursor: Opaque continuation token returned as next_cursor.
    """
    query = (query or "").strip()
    if not query:
        return {"error": "query must be a non-empty keyword or phrase."}
    if not isinstance(group, str):
        return {"error": "group must be a string."}
    if not isinstance(all_groups, bool):
        return {"error": "all_groups must be a boolean."}
    group_norm = group.strip().lower() or None
    if job_ids is not None:
        if not isinstance(job_ids, list) or any(not isinstance(job_id, str) or not job_id.strip() for job_id in job_ids):
            return {"error": "job_ids must be a list of non-empty job IDs."}
        job_ids = list(dict.fromkeys(job_id.strip() for job_id in job_ids))
        if not job_ids:
            job_ids = None
    if not group_norm and not job_ids and not all_groups:
        return {
            "error": "Search scope is required. Use list_groups()/list_jobs(), pass a group or job_ids, or deliberately set all_groups=true."
        }
    for name, value in (("max_results", max_results), ("context_chars", context_chars), ("snippets_per_hit", snippets_per_hit)):
        if not isinstance(value, int) or isinstance(value, bool) or value < 1:
            return {"error": f"{name} must be a positive integer."}
    max_results = min(max_results, 10)
    context_chars = min(context_chars, 300)
    snippets_per_hit = min(snippets_per_hit, 2)

    scope = {
        "group_filter": group.strip() or None,
        "job_ids_filter": job_ids,
        "all_groups": all_groups,
    }
    cursor_context = {
        "query": query.lower(),
        **scope,
        "max_results": max_results,
        "context_chars": context_chars,
        "snippets_per_hit": snippets_per_hit,
    }
    fingerprint = hashlib.sha256(
        json.dumps(cursor_context, ensure_ascii=False, sort_keys=True, separators=(",", ":")).encode("utf-8")
    ).hexdigest()[:24]

    group_dirs = []
    if OUTPUTS_DIR.exists():
        group_dirs = [
            directory for directory in OUTPUTS_DIR.iterdir()
            if directory.is_dir() and (not group_norm or directory.name.strip().lower() == group_norm)
        ]
    candidates = []
    if job_ids:
        for group_dir in sorted(group_dirs):
            for job_id in job_ids:
                job_dir = group_dir / job_id
                if job_dir.is_dir():
                    txt_files = sorted(job_dir.glob("*.txt"))
                    if txt_files:
                        candidates.append((group_dir, job_dir, txt_files[0]))
    else:
        for group_dir in sorted(group_dirs):
            for job_dir in sorted(group_dir.iterdir()):
                if job_dir.is_dir():
                    txt_files = sorted(job_dir.glob("*.txt"))
                    if txt_files:
                        candidates.append((group_dir, job_dir, txt_files[0]))

    start_index = _search_cursor_index(cursor, fingerprint, len(candidates))
    if start_index is None:
        return {"error": "invalid_cursor"}
    jobs_by_id = {
        item.get("id"): item
        for item in _load_jobs_index()
        if isinstance(item, dict) and item.get("id")
    }

    matches: list[dict] = []
    match_indices: list[int] = []
    transcripts_scanned = 0
    source_bytes_read = 0
    index = start_index
    stop_reason = None
    search_complete = True
    has_more = False
    next_cursor = None
    needle = query.lower()

    def envelope() -> dict:
        return _search_response({
            "query": query,
            **scope,
            "transcripts_scanned": transcripts_scanned,
            "source_bytes_read": source_bytes_read,
            "count": len(matches),
            "matches": matches,
            "has_more": has_more,
            "next_cursor": next_cursor,
            "search_complete": search_complete,
            **({"stop_reason": stop_reason} if stop_reason else {}),
            "note": "Plaintext search has no timing; use read_transcript_segments(job_id) for timestamp-aware retrieval.",
        })

    def continuation(at: int) -> str | None:
        return _search_cursor(at, fingerprint) if at < len(candidates) else None

    if _response_size(envelope()) > MAX_SEARCH_RESPONSE_BYTES:
        return _search_response({"error": "search_scope_exceeds_response_limit"})

    while index < len(candidates):
        if transcripts_scanned >= MAX_SEARCH_TRANSCRIPTS or source_bytes_read >= MAX_SEARCH_SOURCE_BYTES:
            search_complete = False
            stop_reason = "execution_budget"
            has_more = True
            next_cursor = _search_cursor(index, fingerprint)
            break

        group_dir, job_dir, transcript_path = candidates[index]
        try:
            file_size = transcript_path.stat().st_size
        except OSError:
            transcripts_scanned += 1
            search_complete = False
            stop_reason = "transcript_read_error"
            has_more = True
            next_cursor = _search_cursor(index, fingerprint)
            break
        remaining_bytes = MAX_SEARCH_SOURCE_BYTES - source_bytes_read
        if file_size > remaining_bytes:
            search_complete = False
            stop_reason = "execution_budget"
            has_more = True
            next_cursor = _search_cursor(index, fingerprint)
            break
        try:
            raw_text = transcript_path.read_bytes()
        except OSError:
            transcripts_scanned += 1
            search_complete = False
            stop_reason = "transcript_read_error"
            has_more = True
            next_cursor = _search_cursor(index, fingerprint)
            break
        transcripts_scanned += 1
        source_bytes_read += len(raw_text)
        text = raw_text.decode("utf-8", errors="replace")
        hit_starts = [
            match.start()
            for match in re.finditer(re.escape(query), text, flags=re.IGNORECASE)
        ]
        if hit_starts:
            if len(matches) >= max_results:
                search_complete = False
                stop_reason = "page_full"
                has_more = True
                next_cursor = _search_cursor(index, fingerprint)
                break
            metadata = jobs_by_id.get(job_dir.name, {})
            hit_count = len(hit_starts)
            record = {
                "job_id": job_dir.name,
                "filename": metadata.get("filename") or transcript_path.name,
                "title": metadata.get("title"),
                "group": metadata.get("group") or group_dir.name,
                "hit_count": hit_count,
                "sample_hits": [
                    _search_snippet(text, hit_start, len(query), context_chars)
                    for hit_start in hit_starts[:snippets_per_hit]
                ],
            }
            matches.append(record)
            match_indices.append(index)
            trial = envelope()
            if _response_size(trial) > MAX_SEARCH_RESPONSE_BYTES:
                matches.pop()
                match_indices.pop()
                single_hit = _search_response({
                    "query": query,
                    **scope,
                    "transcripts_scanned": transcripts_scanned,
                    "source_bytes_read": source_bytes_read,
                    "count": 1,
                    "matches": [record],
                    "has_more": False,
                    "next_cursor": None,
                    "search_complete": True,
                })
                if _response_size(single_hit) > MAX_SEARCH_RESPONSE_BYTES:
                    error_result = _search_response({
                        "error": "hit_exceeds_response_limit",
                        "oversized_hit": True,
                        "job_id": job_dir.name,
                        **scope,
                        "transcripts_scanned": transcripts_scanned,
                        "source_bytes_read": source_bytes_read,
                        "count": len(matches),
                        "matches": matches,
                        "has_more": index + 1 < len(candidates),
                        "next_cursor": continuation(index + 1),
                        "search_complete": index + 1 >= len(candidates),
                    })
                    if _response_size(error_result) > MAX_SEARCH_RESPONSE_BYTES:
                        error_result = _search_response({
                            "error": "hit_exceeds_response_limit",
                            "oversized_hit": True,
                            "has_more": index + 1 < len(candidates),
                            "next_cursor": continuation(index + 1),
                            "search_complete": index + 1 >= len(candidates),
                        })
                    return error_result
                search_complete = False
                stop_reason = "response_budget"
                has_more = True
                next_cursor = _search_cursor(index, fingerprint)
                return envelope()
        index += 1

    if index >= len(candidates):
        search_complete = True
        has_more = False
        next_cursor = None
    result = envelope()
    if _response_size(result) > MAX_SEARCH_RESPONSE_BYTES:
        if matches:
            matches.pop()
            resume_index = match_indices.pop()
            search_complete = False
            stop_reason = "response_budget"
            has_more = True
            next_cursor = _search_cursor(resume_index, fingerprint)
            result = envelope()
        if _response_size(result) > MAX_SEARCH_RESPONSE_BYTES:
            return _search_response({"error": "response_exceeds_limit"})
    return result


@mcp.tool()
async def read_transcript_segments(
    job_id: str,
    start_s: float | None = None,
    end_s: float | None = None,
    cursor: str | None = None,
    max_segments: int = 50,
    include_words: bool = False,
) -> dict:
    """Read a completed transcript as bounded timestamped segments.

    Uses the app's read-only JSON preview and stored word timestamps. Requested
    windows are half-open [start_s, end_s); a segment is included when its
    interval overlaps that window, and is returned whole when it crosses a
    boundary. Derived segments break on speaker changes, pauses over 1.5 s,
    5-second duration, 80 words, or 240 joined text characters. Thai/CJK
    joining follows the app's script-aware rule (no inserted spaces). Source
    tokens are never split; an individually oversized segment is reported.

    For every continuation call, repeat the original start_s, end_s,
    max_segments, and include_words values and pass next_cursor unchanged.
    Example: read_transcript_segments(job_id, start_s=0, end_s=600,
    cursor=next_cursor, max_segments=50, include_words=False).
    Cursors are tied to the source content and all of those request options.
    A page is limited to 100 segments and 64 KiB; a single oversized segment is
    reported without splitting or skipping its tokens. Plaintext-only artifacts
    return timing unavailable; timestamps are never estimated.

    Args:
        job_id: Exact job ID from list_jobs() or get_job().
        start_s: Optional inclusive start of a seconds-based half-open window.
        end_s: Optional exclusive end of the requested window.
        cursor: Opaque next_cursor from the previous page.
        max_segments: Page limit from 1 to 100.
        include_words: Include the source word records only when true.
    """
    if not re.fullmatch(r"[A-Za-z0-9_-]+", job_id or ""):
        return {"error": "invalid_job_id", "message": "Use the exact job ID returned by list_jobs()."}
    if start_s is not None and not _valid_time_bound(start_s):
        return {"error": "invalid_time_range", "message": "start_s must be a finite nonnegative number of seconds."}
    if end_s is not None and not _valid_time_bound(end_s):
        return {"error": "invalid_time_range", "message": "end_s must be a finite nonnegative number of seconds."}
    if start_s is not None and end_s is not None and end_s <= start_s:
        return {"error": "invalid_time_range", "message": "end_s must be greater than start_s."}
    if isinstance(max_segments, bool) or not isinstance(max_segments, int) or not 1 <= max_segments <= MAX_SEGMENTS_PER_RESPONSE:
        return {
            "error": "invalid_pagination",
            "message": f"max_segments must be an integer from 1 to {MAX_SEGMENTS_PER_RESPONSE}.",
        }
    if not isinstance(include_words, bool):
        return {"error": "invalid_option", "message": "include_words must be a boolean."}
    decoded_cursor = None
    if cursor is not None:
        if not isinstance(cursor, str) or not (decoded_cursor := _decode_segment_cursor(cursor)):
            return {"error": "invalid_cursor", "message": "cursor is malformed or too large."}

    job, source, error = await _fetch_segment_source(job_id)
    if error:
        return error

    envelope = source["envelope"]
    payload = source["payload"]
    content_hash = source["content_hash"]
    normalized_start = float(start_s) if start_s is not None else None
    normalized_end = float(end_s) if end_s is not None else None
    first_index = 0
    if decoded_cursor is not None:
        expected = {
            "v": 1,
            "sha256": content_hash,
            "start_s": normalized_start,
            "end_s": normalized_end,
            "max_segments": max_segments,
            "include_words": include_words,
        }
        if any(decoded_cursor.get(key) != value for key, value in expected.items()):
            return {
                "error": "cursor_mismatch",
                "message": "cursor does not match the current source content or request options.",
            }
        first_index = decoded_cursor.get("next_index")
        if isinstance(first_index, bool) or not isinstance(first_index, int) or first_index < 0:
            return {"error": "invalid_cursor", "message": "cursor has an invalid segment position."}

    words = source["words"]
    if not words:
        return {
            "error": "timing_unavailable",
            "message": "The JSON artifact contains no stored word timestamps; timing was not estimated.",
            "source": "app_json_preview",
        }
    segments = _segment_transcript_words(words, content_hash)
    if first_index > len(segments):
        return {"error": "cursor_mismatch", "message": "cursor segment position is no longer valid."}
    candidates = []
    for index, segment in enumerate(segments):
        if index < first_index:
            continue
        if normalized_start is not None and segment["end_s"] <= normalized_start:
            continue
        if normalized_end is not None and segment["start_s"] >= normalized_end:
            continue
        candidates.append((index, segment))

    requested_coverage = {"start_s": normalized_start, "end_s": normalized_end}
    boundary_note = (
        "Complete segments are returned when they overlap the requested half-open interval; "
        "a boundary segment can extend beyond it."
    )
    info = payload["info"]
    compact_info = {
        key: info[key]
        for key in ("language", "language_probability", "duration")
        if key in info and isinstance(info[key], (str, int, float, type(None)))
    }

    def make_segment(source_segment: dict) -> dict:
        item = {
            key: source_segment[key]
            for key in ("segment_id", "start_s", "end_s", "speaker", "text")
        }
        item["boundary_overlap"] = {
            "starts_before_start_s": (
                normalized_start is not None and source_segment["start_s"] < normalized_start
            ),
            "ends_after_end_s": (
                normalized_end is not None and source_segment["end_s"] > normalized_end
            ),
        }
        if include_words:
            item["words"] = source_segment["_words"]
        return item

    def make_response(returned_segments: list[dict], has_more: bool, next_index: int | None) -> dict:
        if returned_segments:
            coverage = {
                "start_s": min(item["start_s"] for item in returned_segments),
                "end_s": max(item["end_s"] for item in returned_segments),
            }
        else:
            coverage = {"start_s": None, "end_s": None}
        return {
            "job_id": job_id,
            "source": {
                "type": "app_json_preview",
                "endpoint": f"/api/preview/{job_id}/json",
                "filename": envelope["filename"],
                "content_sha256": content_hash,
                "timestamps": "stored word start/end values",
                "segment_boundaries": "derived from stored word records",
            },
            "time_unit": "seconds",
            "info": compact_info,
            "speakers": payload["speakers"],
            "requested_coverage": requested_coverage,
            "returned_coverage": coverage,
            "coverage_semantics": boundary_note,
            "segments": returned_segments,
            "returned_segment_count": len(returned_segments),
            "warnings": [
                "Segment boundaries are derived from stored word records; original segment boundaries were unavailable.",
                *([boundary_note] if normalized_start is not None or normalized_end is not None else []),
            ],
            "has_more": has_more,
            "next_cursor": _encode_segment_cursor(
                content_hash, next_index, normalized_start, normalized_end,
                max_segments, include_words,
            ) if has_more and next_index is not None else None,
        }

    metadata_response = make_response(
        [], bool(candidates), candidates[0][0] if candidates else None
    )
    if _response_size(metadata_response) > MAX_SEGMENT_RESPONSE_BYTES:
        return {
            "error": "response_metadata_exceeds_size_limit",
            "message": "Transcript metadata exceeds the configured response-size limit.",
            "max_response_bytes": MAX_SEGMENT_RESPONSE_BYTES,
            "has_more": False,
            "next_cursor": None,
        }

    selected: list[dict] = []
    for candidate_position, (source_index, source_segment) in enumerate(candidates):
        if len(selected) >= max_segments:
            break
        proposed = selected + [make_segment(source_segment)]
        has_more = candidate_position + 1 < len(candidates)
        next_index = candidates[candidate_position + 1][0] if has_more else None
        response = make_response(proposed, has_more, next_index)
        if _response_size(response) > MAX_SEGMENT_RESPONSE_BYTES:
            if not selected:
                return {
                    "error": "segment_exceeds_response_limit",
                    "message": "A complete source segment exceeds the response-size limit; no text was truncated or skipped.",
                    "blocked_segment_id": source_segment["segment_id"],
                    "max_response_bytes": MAX_SEGMENT_RESPONSE_BYTES,
                    "has_more": False,
                    "next_cursor": None,
                }
            break
        selected = proposed

    has_more = len(selected) < len(candidates)
    next_index = candidates[len(selected)][0] if has_more else None
    response = make_response(selected, has_more, next_index)
    if _response_size(response) > MAX_SEGMENT_RESPONSE_BYTES:
        return {
            "error": "response_exceeds_size_limit",
            "message": "The response metadata exceeds the configured size limit.",
            "max_response_bytes": MAX_SEGMENT_RESPONSE_BYTES,
            "has_more": False,
            "next_cursor": None,
        }
    return response


@mcp.tool()
def read_transcript_chunk(
    job_id: str,
    start_char: int,
    max_chars: int = 12000,
) -> dict:
    """    Legacy plaintext-only retrieval by zero-based character offsets. Prefer
    read_transcript_segments(job_id) when stored timestamps are needed; this
    tool does not return timing and character offsets must never be treated as
    audio-time estimates.

    Start at start_char=0. Continue using next_start_char until has_more=false.
    Offsets are zero-based Python character offsets, not bytes or tokens.
    Each response includes a SHA-256 fingerprint; stop if it changes between calls.
    Use this tool, not read_file or resource URIs, for long interview retrieval.
    Read all chunks before claiming full coverage. Earlier chunks may still leave
    the model context: retain an evidence table with quotes and offsets.
    """
    import hashlib

    if not re.fullmatch(r"[A-Za-z0-9_-]+", job_id):
        return {"error": "Invalid job_id; use the exact ID returned by list_jobs."}
    if start_char < 0 or not 1 <= max_chars <= 20000:
        return {
            "error": "start_char must be nonnegative; max_chars must be 1..20000."
        }

    root = OUTPUTS_DIR.resolve()
    candidates = []
    for candidate in root.glob(f"*/{job_id}/*.txt"):
        resolved = candidate.resolve()
        if resolved.is_relative_to(root) and resolved.is_file():
            candidates.append(resolved)
    candidates = sorted(set(candidates))

    if len(candidates) != 1:
        return {
            "error": "Expected exactly one transcript file for this job.",
            "candidate_count": len(candidates),
        }

    path = candidates[0]
    try:
        raw = path.read_bytes()
        text = raw.decode("utf-8", errors="replace")
    except OSError as exc:
        return {
            "error": f"Cannot read transcript: {type(exc).__name__}: {exc}"
        }

    total = len(text)
    if start_char > total:
        return {
            "error": "start_char exceeds transcript length.",
            "total_chars": total,
        }

    end = min(start_char + max_chars, total)
    return {
        "job_id": job_id,
        "transcript_filename": path.name,
        "sha256": hashlib.sha256(raw).hexdigest(),
        "start_char": start_char,
        "end_char_exclusive": end,
        "total_chars": total,
        "has_more": end < total,
        "next_start_char": end if end < total else None,
        "text": text[start_char:end],
    }



# --- Run as Streamable HTTP at /mcp (no trailing slash) ----------------------
# MCP client setup (Streamable HTTP):
#   URL: http://YOUR_HOST:8002/mcp   (NO trailing slash with mcp >= 1.28;
#   /mcp/ 307-redirects to /mcp and drops the POST body)

def _make_app():
    return mcp.streamable_http_app()


if __name__ == "__main__":
    import uvicorn
    print(f"[whisper-mcp] proxying {TRANSCRIBER_URL} | uploads={UPLOADS_DIR}")
    print(f"[whisper-mcp] MCP endpoint: http://{HOST}:{PORT}/mcp  (no trailing slash)")
    uvicorn.run(_make_app(), host=HOST, port=PORT, log_level="info")
