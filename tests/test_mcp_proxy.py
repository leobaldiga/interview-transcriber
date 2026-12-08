"""Tests for the MCP proxy's GPU-selection surface (mcp_proxy.py).

The proxy is an integration surface (no unit tests existed for it before).
These tests mock the httpx client so the tool functions run against canned
app responses — no app process, no GPU.

Running this file imports mcp_proxy, which needs the proxy's pinned
dependencies (mcp 1.x — see requirements-mcp.txt; current mcp 2.x renamed
FastMCP and will not import).
"""

import asyncio
import json
import types
from pathlib import Path

import pytest

import mcp_proxy

GPU_A = "GPU-60ce4d58-ba50-b3fa-82da-3e51b259e857"
GPU_B = "GPU-2aeb82bb-6642-0bb1-4304-c24ebbda745c"


class FakeResponse:
    def __init__(self, json_data, status_code=200):
        self._json = json_data
        self.status_code = status_code
        self.text = str(json_data)

    def json(self):
        return self._json

    def raise_for_status(self):
        if self.status_code >= 400:
            raise mcp_proxy.httpx.HTTPStatusError("err", request=None, response=None)


class FakeClient:
    """Records requests; serves canned responses by URL substring."""

    requests: list[dict] = []
    responses: dict[str, object] = {}

    def __init__(self, *args, **kwargs):
        pass

    async def __aenter__(self):
        return self

    async def __aexit__(self, *exc):
        return False

    async def get(self, url):
        FakeClient.requests.append({"method": "GET", "url": url})
        for key, resp in FakeClient.responses.items():
            if key in url:
                return FakeResponse(resp)
        return FakeResponse({}, status_code=404)

    async def post(self, url, files=None, data=None, json=None):
        FakeClient.requests.append(
            {"method": "POST", "url": url, "data": data, "files": files}
        )
        for key, resp in FakeClient.responses.items():
            if key in url:
                return FakeResponse(resp)
        return FakeResponse({}, status_code=404)


def _catalogue_payload(models=None, default="large-v3-turbo", config_error=None):
    return {
        "catalogue_version": 1,
        "effective_default": default,
        "configuration_error": config_error,
        "inventory": {"status": "ok", "cache_path": "/cache", "inventory_error": None},
        "models": models
        if models is not None
        else [
            {
                "id": "large-v3-turbo",
                "label": "large-v3-turbo",
                "engine": "whisper",
                "aliases": ["turbo"],
                "languages": ["multi"],
                "language_hint": None,
                "params": "809M",
                "estimated_vram_gb": 2.0,
                "speed_note": "~8x realtime",
                "accuracy_note": "Near large-v3",
                "note": "App default.",
                "present": True,
                "download_required": False,
                "verified_usable": True,
            },
            {
                "id": "small",
                "label": "small",
                "engine": "whisper",
                "aliases": [],
                "languages": ["multi"],
                "language_hint": None,
                "params": "244M",
                "estimated_vram_gb": 1.0,
                "speed_note": "~4x realtime",
                "accuracy_note": "Drafts",
                "note": "Light.",
                "present": None,
                "download_required": None,
                "verified_usable": None,
            },
        ],
    }


@pytest.fixture()
def fake_http(monkeypatch):
    FakeClient.requests = []
    FakeClient.responses = {"/api/models": _catalogue_payload()}
    mcp_proxy._MODEL_CACHE.clear()
    fake_module = types.SimpleNamespace(
        AsyncClient=FakeClient,
        Timeout=lambda *a, **k: None,
        HTTPStatusError=Exception,
    )
    monkeypatch.setattr(mcp_proxy, "httpx", fake_module)
    return FakeClient


def run(coro):
    return asyncio.run(coro)


def _settings_payload(needs_selection=False, backend="cuda"):
    resolved = {"backend": backend, "id": GPU_A if backend == "cuda" else "cpu"}
    return {
        "settings": {
            "transcription": {"device": {"backend": backend, "id": GPU_A if backend == "cuda" else None}},
            "diarization": {"device": {"backend": "same_as_transcription", "id": None}},
        },
        "resolved": resolved,
        "resolved_device_name": "NVIDIA GeForce GTX 1050 Ti" if backend == "cuda" else None,
        "resolution_error": None,
        "needs_selection": needs_selection,
    }


# --- list_whisper_models messaging -------------------------------------------


def test_models_note_unconfigured(fake_http):
    fake_http.responses["/api/compute/settings"] = _settings_payload(needs_selection=True)
    out = run(mcp_proxy.list_whisper_models())
    assert "No transcription device is configured" in out["coresident_note"]
    assert out["selected_device"] is None


def test_models_note_explicit_cpu(fake_http):
    fake_http.responses["/api/compute/settings"] = _settings_payload(backend="cpu")
    out = run(mcp_proxy.list_whisper_models())
    assert "resolves to CPU" in out["coresident_note"]
    assert out["selected_device"]["backend"] == "cpu"


def test_models_note_selected_gpu(fake_http):
    fake_http.responses["/api/compute/settings"] = _settings_payload()
    out = run(mcp_proxy.list_whisper_models())
    assert "1050 Ti" in out["coresident_note"]
    assert "cannot coordinate with other processes" in out["coresident_note"]


# --- get_compute_selection ----------------------------------------------------


def test_get_compute_selection_roles(fake_http):
    fake_http.responses["/api/compute/settings"] = _settings_payload()
    fake_http.responses["/api/vram"] = {"devices": [{"id": GPU_A, "memory_free_mib": 3900}]}
    out = run(mcp_proxy.get_compute_selection())
    assert out["selected"]["id"] == GPU_A
    assert out["needs_selection"] is False
    assert out["diarization_setting"] == {"backend": "same_as_transcription", "id": None}
    assert out["devices"][0]["id"] == GPU_A


# --- transcribe_audio: override forwarding + VRAM warnings --------------------


def _audio_file(tmp_path):
    p = tmp_path / "interview.mp3"
    p.write_bytes(b"\x00" * 64)
    return p


def test_transcribe_forwards_overrides(fake_http, tmp_path):
    fake_http.responses["/api/vram"] = {"devices": [{"id": GPU_A, "memory_free_mib": 3900}]}
    fake_http.responses["/api/transcribe"] = {"job_id": "job-1"}
    out = run(
        mcp_proxy.transcribe_audio(
            str(_audio_file(tmp_path)),
            "large-v3-turbo",
            transcription_device=GPU_A,
            diarization_device="same",
            whisper_compute_type="int8_float32",
        )
    )
    assert out["job_id"] == "job-1"
    post = [r for r in fake_http.requests if r["method"] == "POST"][0]
    assert post["data"]["transcription_device"] == GPU_A
    assert post["data"]["diarization_device"] == "same"
    assert post["data"]["whisper_compute_type"] == "int8_float32"


def test_unknown_override_device_gets_no_pooled_vram_warning(fake_http, tmp_path):
    # The saved default (GPU_A) is nearly full; the override (GPU_B) is absent
    # from the inventory. The warning must NOT quote GPU_A's pooled numbers.
    fake_http.responses["/api/vram"] = {
        "devices": [{"id": GPU_A, "memory_free_mib": 200}],
        "vram_total": "4.0 GB",
        "vram_used": "3.8 GB",
    }
    fake_http.responses["/api/transcribe"] = {"job_id": "job-2"}
    out = run(
        mcp_proxy.transcribe_audio(
            str(_audio_file(tmp_path)),
            "large-v3-turbo",
            transcription_device=GPU_B,
        )
    )
    assert out["job_id"] == "job-2"
    assert out["warning"] is None


def test_override_low_vram_warns_from_that_device(fake_http, tmp_path):
    fake_http.responses["/api/vram"] = {
        "devices": [{"id": GPU_A, "memory_free_mib": 3900}, {"id": GPU_B, "memory_free_mib": 150}]
    }
    fake_http.responses["/api/transcribe"] = {"job_id": "job-3"}
    out = run(
        mcp_proxy.transcribe_audio(
            str(_audio_file(tmp_path)),
            "large-v3-turbo",
            transcription_device=GPU_B,
        )
    )
    assert out["warning"] is not None
    assert "150 MiB" in out["warning"]


def test_cpu_override_warns_slow(fake_http, tmp_path):
    fake_http.responses["/api/vram"] = {"devices": []}
    fake_http.responses["/api/transcribe"] = {"job_id": "job-4"}
    out = run(
        mcp_proxy.transcribe_audio(
            str(_audio_file(tmp_path)),
            "large-v3-turbo",
            transcription_device="cpu",
        )
    )
    assert "CPU" in out["warning"]


# --- get_job: execution metadata preservation ---------------------------------


def test_get_job_preserves_execution_metadata(fake_http):
    fake_http.responses["/api/jobs/"] = {
        "status": "complete",
        "filename": "interview.mp3",
        "language": "en",
        "files": {"txt": "outputs/MCP/j1/x.txt"},
        "execution": {
            "transcription": {
                "device": "cuda",
                "device_id": GPU_A,
                "device_name": "NVIDIA GeForce GTX 1050 Ti",
                "compute_type": "int8_float32",
                "elapsed_seconds": 42.1,
            },
            "diarization": {
                "device": "cuda",
                "device_id": GPU_A,
                "device_name": "NVIDIA GeForce GTX 1050 Ti",
                "elapsed_seconds": 10.5,
            },
        },
    }
    fake_http.responses["/api/preview/"] = {"content": "hello"}
    out = run(mcp_proxy.get_job("j1"))
    assert out["status"] == "done"
    assert out["execution"]["transcription"]["device_id"] == GPU_A
    assert out["execution"]["transcription"]["compute_type"] == "int8_float32"
    assert out["execution"]["diarization"]["elapsed_seconds"] == 10.5


def _word(text, start, end, speaker="Speaker 0"):
    return {"text": text, "start": start, "end": end, "speaker": speaker}


def _install_transcript(fake_http, words, job_id="job-1", status="complete"):
    fake_http.responses[f"/api/jobs/{job_id}"] = {
        "id": job_id,
        "status": status,
        "duration": 600,
        "files": {"json": f"outputs/MCP/{job_id}/words.json"},
    }
    if status == "complete":
        fake_http.responses[f"/api/preview/{job_id}/json"] = {
            "filename": "interview_words.json",
            "content": json.dumps(
                {"info": {"language": "th", "language_probability": 0.98, "duration": 600},
                 "speakers": ["Speaker 0", "Speaker 1"], "words": words},
                ensure_ascii=False,
            ),
        }


def test_read_transcript_segments_decodes_api_envelope_and_preserves_tokens(fake_http):
    words = [
        _word("ก", 0.0, 0.2),
        _word("\u0e34,", 0.2, 0.4),
        _word("hello!", 0.4, 0.8),
    ]
    _install_transcript(fake_http, words)

    out = run(mcp_proxy.read_transcript_segments("job-1"))

    assert out["source"]["type"] == "app_json_preview"
    assert out["source"]["filename"] == "interview_words.json"
    assert out["time_unit"] == "seconds"
    assert out["info"]["language"] == "th"
    assert out["segments"][0]["text"] == "ก\u0e34,hello!"
    assert out["segments"][0]["speaker"] == "Speaker 0"
    assert out["segments"][0]["start_s"] == 0
    assert out["segments"][0]["end_s"] == 0.8
    assert "words" not in out["segments"][0]
    assert [request["method"] for request in fake_http.requests] == ["GET", "GET"]
    assert all("/api/preview/job-1/json" in request["url"] or "/api/jobs/job-1" in request["url"]
               for request in fake_http.requests)


def test_read_segments_filters_half_open_window_and_keeps_boundary_segments(fake_http):
    _install_transcript(fake_http, [
        _word("first", 0, 1, "Speaker 0"),
        _word("second", 1, 2, "Speaker 0"),
        _word("third", 2, 3, "Speaker 1"),
        _word("fourth", 3, 4, "Speaker 1"),
    ])

    out = run(mcp_proxy.read_transcript_segments("job-1", start_s=1.5, end_s=3))

    assert [segment["text"] for segment in out["segments"]] == ["first second", "third fourth"]
    assert out["requested_coverage"] == {"start_s": 1.5, "end_s": 3.0}
    assert out["returned_coverage"] == {"start_s": 0, "end_s": 4}
    assert out["segments"][0]["boundary_overlap"] == {
        "starts_before_start_s": True,
        "ends_after_end_s": False,
    }
    assert out["segments"][1]["boundary_overlap"]["ends_after_end_s"] is True
    assert out["segments"][0]["speaker"] == "Speaker 0"
    assert out["segments"][1]["speaker"] == "Speaker 1"


def test_read_segments_accepts_nested_overlaps_and_uses_actual_coverage(fake_http):
    _install_transcript(fake_http, [
        _word("outer", 1.0, 2.0),
        _word("nested", 1.5, 1.8),
        _word("overlap", 1.7, 2.4),
        _word("later", 5.0, 5.5),
    ])

    out = run(mcp_proxy.read_transcript_segments(
        "job-1", start_s=2.2, end_s=2.3
    ))

    assert len(out["segments"]) == 1
    assert out["segments"][0]["text"] == "outer nested overlap"
    assert out["segments"][0]["start_s"] == 1.0
    assert out["segments"][0]["end_s"] == 2.4
    assert out["segments"][0]["boundary_overlap"] == {
        "starts_before_start_s": True,
        "ends_after_end_s": True,
    }


def test_read_segments_rejects_genuinely_out_of_order_starts(fake_http):
    _install_transcript(fake_http, [
        _word("later", 2.0, 3.0),
        _word("earlier", 1.5, 1.8),
    ])

    out = run(mcp_proxy.read_transcript_segments("job-1"))

    assert out["error"] == "malformed_timestamped_artifact"
    assert "starts before" in out["message"]


@pytest.mark.parametrize("threshold", ["duration", "text", "word_count"])
def test_thai_combining_mark_stays_with_base_at_segmentation_threshold(
    fake_http, monkeypatch, threshold
):
    if threshold == "duration":
        monkeypatch.setattr(mcp_proxy, "MAX_SEGMENT_DURATION_S", 1.0)
        words = [_word("ก", 0.0, 1.0), _word("\u0e34", 1.0, 1.1), _word("ก", 1.1, 1.2)]
    elif threshold == "text":
        monkeypatch.setattr(mcp_proxy, "MAX_SEGMENT_TEXT_CHARS", 1)
        words = [_word("ก", 0.0, 0.1), _word("\u0e34", 0.1, 0.2), _word("ก", 0.2, 0.3)]
    else:
        monkeypatch.setattr(mcp_proxy, "MAX_SEGMENT_WORDS", 1)
        words = [_word("ก", 0.0, 0.1), _word("\u0e34", 0.1, 0.2), _word("ก", 0.2, 0.3)]
    _install_transcript(fake_http, words)

    out = run(mcp_proxy.read_transcript_segments("job-1"))

    assert out["segments"][0]["text"] == "ก\u0e34"
    if threshold == "duration":
        assert out["segments"][0]["end_s"] == 1.1
    assert "".join(
        word["text"]
        for segment in run(mcp_proxy.read_transcript_segments("job-1", include_words=True))["segments"]
        for word in segment["words"]
    ) == "".join(word["text"] for word in words)


def test_read_segments_paginates_long_single_speaker_without_omissions(fake_http):
    words = [
        _word(f"w{i}", i * 0.1, i * 0.1 + 0.05)
        for i in range(300)
    ]
    _install_transcript(fake_http, words)

    pages = []
    cursor = None
    while True:
        page = run(mcp_proxy.read_transcript_segments(
            "job-1", cursor=cursor, max_segments=2, include_words=True
        ))
        pages.append(page)
        if not page["has_more"]:
            break
        cursor = page["next_cursor"]

    ids = [segment["segment_id"] for page in pages for segment in page["segments"]]
    assert len(pages) > 2
    assert len(ids) == len(set(ids))
    returned_words = [
        word["text"]
        for page in pages
        for segment in page["segments"]
        for word in segment["words"]
    ]
    assert returned_words == [word["text"] for word in words]
    assert all(page["returned_segment_count"] <= 2 for page in pages)


def test_read_segments_response_size_is_bounded_and_words_are_opt_in(fake_http):
    _install_transcript(fake_http, [
        _word("x" * 1000, i, i + 0.5)
        for i in range(150)
    ])

    page = run(mcp_proxy.read_transcript_segments(
        "job-1", max_segments=100, include_words=True
    ))

    assert mcp_proxy._response_size(page) <= mcp_proxy.MAX_SEGMENT_RESPONSE_BYTES
    assert page["has_more"] is True
    assert all("words" in segment for segment in page["segments"])
    assert page["next_cursor"]


def test_read_segments_oversized_source_segment_is_explicit_and_stops(fake_http):
    _install_transcript(fake_http, [_word("x" * 70000, 0, 1)])

    out = run(mcp_proxy.read_transcript_segments("job-1"))

    assert out["error"] == "segment_exceeds_response_limit"
    assert out["blocked_segment_id"]
    assert out["has_more"] is False
    assert out["next_cursor"] is None


@pytest.mark.parametrize(
    ("kwargs", "error"),
    [
        ({"start_s": -1}, "invalid_time_range"),
        ({"end_s": float("inf")}, "invalid_time_range"),
        ({"start_s": 2, "end_s": 2}, "invalid_time_range"),
        ({"max_segments": 0}, "invalid_pagination"),
        ({"max_segments": True}, "invalid_pagination"),
        ({"include_words": "yes"}, "invalid_option"),
        ({"cursor": "not a cursor"}, "invalid_cursor"),
    ],
)
def test_read_segments_rejects_invalid_arguments(fake_http, kwargs, error):
    assert run(mcp_proxy.read_transcript_segments("job-1", **kwargs))["error"] == error
    assert fake_http.requests == []


def test_read_segments_rejects_incompatible_and_stale_cursors(fake_http):
    _install_transcript(fake_http, [_word(f"w{i}", i, i + 0.5) for i in range(10)])
    first = run(mcp_proxy.read_transcript_segments("job-1", max_segments=1))
    assert run(mcp_proxy.read_transcript_segments(
        "job-1", cursor=first["next_cursor"], max_segments=2
    ))["error"] == "cursor_mismatch"
    assert run(mcp_proxy.read_transcript_segments(
        "job-1", cursor=first["next_cursor"], max_segments=1, start_s=0
    ))["error"] == "cursor_mismatch"

    _install_transcript(fake_http, [_word("changed", 0, 1)])
    assert run(mcp_proxy.read_transcript_segments(
        "job-1", cursor=first["next_cursor"], max_segments=1
    ))["error"] == "cursor_mismatch"


@pytest.mark.parametrize(
    ("job_status", "expected_error"),
    [
        ("queued", "job_not_complete"),
        ("complete-ish", "unknown_job_status"),
        ("error", "job_failed"),
    ],
)
def test_read_segments_does_not_read_incomplete_or_unknown_jobs(fake_http, job_status, expected_error):
    _install_transcript(fake_http, [], status=job_status)
    out = run(mcp_proxy.read_transcript_segments("job-1"))
    assert out["error"] == expected_error
    assert len(fake_http.requests) == 1
    assert "preview" not in fake_http.requests[0]["url"]


def test_read_segments_reports_missing_and_malformed_artifacts(fake_http):
    fake_http.responses["/api/jobs/job-1"] = {"status": "complete"}
    unavailable = run(mcp_proxy.read_transcript_segments("job-1"))
    assert unavailable["error"] == "timing_unavailable"
    assert "plaintext-only" in unavailable["message"]

    _install_transcript(fake_http, [_word("hello", 0, 1)])
    fake_http.responses["/api/preview/job-1/json"] = {
        "content": '{"words":', "filename": "bad.json"
    }
    assert run(mcp_proxy.read_transcript_segments("job-1"))["error"] == "malformed_timestamped_artifact"

    _install_transcript(fake_http, [{"text": "broken", "start": float("nan"), "end": 1, "speaker": None}])
    assert run(mcp_proxy.read_transcript_segments("job-1"))["error"] == "malformed_timestamped_artifact"
    _install_transcript(fake_http, [_word("broken", 1, 0)])
    assert run(mcp_proxy.read_transcript_segments("job-1"))["error"] == "malformed_timestamped_artifact"


def test_read_segments_never_submits_or_writes(fake_http, tmp_path, monkeypatch):
    _install_transcript(fake_http, [_word("hello", 0, 1)])
    monkeypatch.setattr(mcp_proxy, "OUTPUTS_DIR", tmp_path)
    before = list(tmp_path.iterdir())

    run(mcp_proxy.read_transcript_segments("job-1"))

    assert all(request["method"] == "GET" for request in fake_http.requests)
    assert list(tmp_path.iterdir()) == before


def test_get_job_adds_bounded_timestamped_preview(fake_http):
    words = [_word(f"word{i}", i, i + 0.3) for i in range(5)]
    _install_transcript(fake_http, words)
    fake_http.responses["/api/preview/job-1/txt"] = {"content": "word0 word1"}

    out = run(mcp_proxy.get_job("job-1", include_preview=True))

    assert out["timestamped_transcript"]["available"] is True
    assert out["timestamped_transcript"]["time_unit"] == "seconds"
    assert out["timestamped_transcript"]["segments"][0]["text"] == "word0 word1 word2 word3 word4"
    assert "words" not in out["timestamped_transcript"]["segments"][0]
    assert out["transcript"] == "word0 word1"
    assert out["truncated"] is False
    assert out["response_bytes"] == mcp_proxy._response_size(out)


def test_get_job_default_is_metadata_only(fake_http):
    _install_transcript(fake_http, [_word("private transcript text", 0, 1)])
    fake_http.responses["/api/preview/job-1/txt"] = {
        "content": "private plaintext transcript"
    }

    out = run(mcp_proxy.get_job("job-1"))

    assert [request["url"] for request in fake_http.requests] == [
        f"{mcp_proxy.TRANSCRIBER_URL}/api/jobs/job-1"
    ]
    assert "private transcript text" not in json.dumps(out)
    assert "private plaintext transcript" not in json.dumps(out)
    assert out["timestamped_transcript_available"] is True
    assert out["transcript_guidance"].startswith("Use read_transcript_segments")
    assert "transcript" not in out
    assert "truncated" not in out
    assert out["response_bytes"] == mcp_proxy._response_size(out)


def test_list_jobs_adds_lightweight_timing_availability(fake_http):
    fake_http.responses["/api/jobs"] = [
        {"id": "job-1", "status": "complete", "files": {"json": "words.json"}},
        {"id": "job-2", "status": "complete", "files": {"txt": "plain.txt"}},
    ]

    out = run(mcp_proxy.list_jobs())

    assert [job["timestamped_transcript_available"] for job in out["jobs"]] == [True, False]


def test_list_jobs_paginates_in_stable_order_without_omissions(fake_http):
    fake_http.responses["/api/jobs"] = [
        {
            "id": f"job-{i:02}",
            "created_at": f"2026-01-{(i + 1) // 2:02}",
            "filename": f"file-{i}",
        }
        for i in range(1, 26)
    ][::-1]

    first = run(mcp_proxy.list_jobs(limit=100))
    second = run(mcp_proxy.list_jobs(limit=100, cursor=first["next_cursor"]))

    assert first["count"] == second["count"] == 25
    assert len(first["jobs"]) == 20
    assert first["has_more"] is True
    assert second["has_more"] is False
    assert second["next_cursor"] is None
    ids = [job["id"] for job in first["jobs"] + second["jobs"]]
    assert ids == [f"job-{i:02}" for i in range(1, 26)]
    assert len(ids) == len(set(ids))
    assert first["response_bytes"] == mcp_proxy._response_size(first)
    assert second["response_bytes"] == mcp_proxy._response_size(second)
    assert first["response_bytes"] <= mcp_proxy.MAX_LIST_JOBS_RESPONSE_BYTES
    assert second["response_bytes"] <= mcp_proxy.MAX_LIST_JOBS_RESPONSE_BYTES
    assert all(request["url"].endswith("/api/jobs") for request in fake_http.requests)


def test_list_jobs_cursor_rejects_different_filters(fake_http):
    fake_http.responses["/api/jobs"] = [
        {"id": f"job-{i}", "created_at": f"2026-01-{i:02}", "group": "alpha"}
        for i in range(1, 8)
    ]

    first = run(mcp_proxy.list_jobs(group="alpha", limit=2))
    out = run(mcp_proxy.list_jobs(group="beta", limit=2, cursor=first["next_cursor"]))

    assert out["error"] == "cursor_filter_mismatch"
    assert "different filters" in out["message"]
    assert out["response_bytes"] == mcp_proxy._response_size(out)


def test_list_jobs_oversized_entry_returns_explicit_error(fake_http):
    fake_http.responses["/api/jobs"] = [
        {"id": "job-large", "filename": "synthetic-" + ("x" * 9000)}
    ]

    out = run(mcp_proxy.list_jobs())

    assert out["error"] == "item_exceeds_budget"
    assert "group" in out["suggested_filter"]
    assert out["response_bytes"] == mcp_proxy._response_size(out)
    assert out["response_bytes"] <= mcp_proxy.MAX_LIST_JOBS_RESPONSE_BYTES


def test_list_jobs_stops_at_whole_entry_byte_budget(fake_http):
    fake_http.responses["/api/jobs"] = [
        {"id": f"job-{i}", "created_at": f"2026-01-0{i}", "filename": "x" * 4500}
        for i in (1, 2)
    ]

    first = run(mcp_proxy.list_jobs(limit=2))
    second = run(mcp_proxy.list_jobs(limit=2, cursor=first["next_cursor"]))

    assert len(first["jobs"]) == len(second["jobs"]) == 1
    assert first["has_more"] is True
    assert second["has_more"] is False
    assert first["response_bytes"] <= mcp_proxy.MAX_LIST_JOBS_RESPONSE_BYTES
    assert second["response_bytes"] <= mcp_proxy.MAX_LIST_JOBS_RESPONSE_BYTES
    assert first["jobs"][0]["id"] != second["jobs"][0]["id"]


def test_list_audio_files_reports_timing_availability(tmp_path, monkeypatch):
    uploads = tmp_path / "uploads"
    uploads.mkdir()
    (uploads / "interview.mp3").write_bytes(b"synthetic")
    monkeypatch.setattr(mcp_proxy, "UPLOADS_DIR", uploads)
    monkeypatch.setattr(mcp_proxy, "_probe_duration", lambda _path: 10.0)
    monkeypatch.setattr(mcp_proxy, "_load_jobs_index", lambda: [{
        "id": "job-1",
        "filename": "interview.mp3",
        "group": "MCP",
        "status": "complete",
        "files": {"json": "words.json"},
    }])

    out = mcp_proxy.list_audio_files()

    assert out["files"][0]["timestamped_transcript_available"] is True
    assert out["files"][0]["job_ids"] == ["job-1"]


def test_legacy_chunk_keeps_character_offset_semantics(tmp_path, monkeypatch):
    transcript = tmp_path / "MCP" / "job-legacy" / "interview.txt"
    transcript.parent.mkdir(parents=True)
    transcript.write_text("กิ hello", encoding="utf-8")
    monkeypatch.setattr(mcp_proxy, "OUTPUTS_DIR", tmp_path)

    out = mcp_proxy.read_transcript_chunk("job-legacy", start_char=2, max_chars=5)

    assert out["start_char"] == 2
    assert out["end_char_exclusive"] == 7
    assert out["text"] == " hell"


def test_get_job_does_not_treat_unknown_status_as_done(fake_http):
    fake_http.responses["/api/jobs/job-unknown"] = {"status": "complete-ish"}

    out = run(mcp_proxy.get_job("job-unknown"))

    assert out["status"] == "unknown"
    assert out["job_status"] == "complete-ish"
    assert len(fake_http.requests) == 1


def _write_search_transcript(root, group, job_id, text, filename="interview.txt"):
    transcript = root / group / job_id / filename
    transcript.parent.mkdir(parents=True, exist_ok=True)
    transcript.write_text(text, encoding="utf-8")
    return transcript


def test_search_transcripts_requires_explicit_scope(tmp_path, monkeypatch):
    monkeypatch.setattr(mcp_proxy, "OUTPUTS_DIR", tmp_path)

    result = mcp_proxy.search_transcripts("term")

    assert "list_groups()/list_jobs()" in result["error"]
    assert "all_groups=true" in result["error"]


def test_search_transcripts_scopes_by_group_and_job_ids(tmp_path, monkeypatch):
    monkeypatch.setattr(mcp_proxy, "OUTPUTS_DIR", tmp_path)
    _write_search_transcript(tmp_path, "Alpha", "job-a", "needle")
    _write_search_transcript(tmp_path, "Beta", "job-b", "needle")
    _write_search_transcript(tmp_path, "Beta", "job-c", "needle")

    group_result = mcp_proxy.search_transcripts("needle", group="alpha")
    ids_result = mcp_proxy.search_transcripts("needle", job_ids=["job-c"])
    all_result = mcp_proxy.search_transcripts("needle", all_groups=True)

    assert [item["job_id"] for item in group_result["matches"]] == ["job-a"]
    assert group_result["group_filter"] == "alpha"
    assert [item["job_id"] for item in ids_result["matches"]] == ["job-c"]
    assert ids_result["job_ids_filter"] == ["job-c"]
    assert {item["job_id"] for item in all_result["matches"]} == {"job-a", "job-b", "job-c"}


def test_search_transcripts_matches_content_not_metadata(tmp_path, monkeypatch):
    monkeypatch.setattr(mcp_proxy, "OUTPUTS_DIR", tmp_path)
    _write_search_transcript(tmp_path, "ARINT", "arint008", "ordinary interview words")
    monkeypatch.setattr(mcp_proxy, "_load_jobs_index", lambda: [{
        "id": "arint008", "filename": "needle.mp3", "title": "needle",
    }])

    result = mcp_proxy.search_transcripts("needle", group="ARINT")

    assert result["count"] == 0
    assert result["transcripts_scanned"] == 1


def test_search_transcripts_bounded_pages_have_no_omissions_or_duplicates(tmp_path, monkeypatch):
    monkeypatch.setattr(mcp_proxy, "OUTPUTS_DIR", tmp_path)
    expected_ids = [f"job-{i:02}" for i in range(12)]
    for job_id in expected_ids:
        _write_search_transcript(tmp_path, "Group", job_id, ("long text " * 400) + "common-term")

    returned = []
    cursor = None
    pages = []
    while True:
        page = mcp_proxy.search_transcripts(
            "common-term",
            group="Group",
            max_results=3,
            context_chars=80,
            cursor=cursor,
        )
        pages.append(page)
        assert page["response_bytes"] == mcp_proxy._response_size(page)
        assert page["response_bytes"] <= mcp_proxy.MAX_SEARCH_RESPONSE_BYTES
        assert len(page["matches"]) <= 3
        assert all(len(hit["snippet"]) <= 80 for item in page["matches"] for hit in item["sample_hits"])
        assert all(len(item["sample_hits"]) == 1 for item in page["matches"])
        returned.extend(item["job_id"] for item in page["matches"])
        if not page["has_more"]:
            break
        cursor = page["next_cursor"]

    assert len(pages) > 1
    assert returned == expected_ids
    assert pages[-1]["search_complete"] is True
    assert len(set(returned)) == len(expected_ids)


def test_search_transcripts_clamps_and_labels_truncated_snippets(tmp_path, monkeypatch):
    monkeypatch.setattr(mcp_proxy, "OUTPUTS_DIR", tmp_path)
    for i in range(11):
        _write_search_transcript(
            tmp_path, "Group", f"job-{i:02}", ("x" * 400) + "needle" + ("y" * 400) + "needle"
        )

    result = mcp_proxy.search_transcripts(
        "needle", group="Group", max_results=500, context_chars=1000, snippets_per_hit=10
    )
    snippet = result["matches"][0]["sample_hits"][0]

    assert len(result["matches"]) == 10
    assert len(result["matches"][0]["sample_hits"]) == 2
    assert len(snippet["snippet"]) == 300
    assert snippet["truncated"] is True
    assert snippet["truncation_label"] == "snippet truncated"


@pytest.mark.parametrize(
    ("text", "query", "context_chars"),
    [
        ("ก\u0e34xzzz", "x", 3),
        ("xก\u0e34z", "x", 2),
    ],
)
def test_search_transcripts_snippets_preserve_thai_combining_sequences(
    tmp_path, monkeypatch, text, query, context_chars
):
    monkeypatch.setattr(mcp_proxy, "OUTPUTS_DIR", tmp_path)
    _write_search_transcript(tmp_path, "Thai", "job-1", text)

    result = mcp_proxy.search_transcripts(
        query, group="Thai", context_chars=context_chars
    )
    snippet = result["matches"][0]["sample_hits"][0]["snippet"]

    assert snippet.startswith("x")
    assert not snippet.startswith("\u0e34")
    assert not snippet.endswith("ก")


def test_search_transcripts_execution_cap_discloses_partial_scan(tmp_path, monkeypatch):
    monkeypatch.setattr(mcp_proxy, "OUTPUTS_DIR", tmp_path)
    monkeypatch.setattr(mcp_proxy, "MAX_SEARCH_TRANSCRIPTS", 2)
    for i in range(3):
        _write_search_transcript(tmp_path, "Group", f"job-{i}", "needle")

    first = mcp_proxy.search_transcripts("needle", group="Group", max_results=5)
    second = mcp_proxy.search_transcripts(
        "needle", group="Group", max_results=5, cursor=first["next_cursor"]
    )

    assert first["search_complete"] is False
    assert first["stop_reason"] == "execution_budget"
    assert first["transcripts_scanned"] == 2
    assert first["has_more"] is True
    assert first["next_cursor"]
    assert second["search_complete"] is True
    assert "stop_reason" not in second


def test_search_transcripts_source_byte_cap_does_not_read_partial_transcript(tmp_path, monkeypatch):
    monkeypatch.setattr(mcp_proxy, "OUTPUTS_DIR", tmp_path)
    monkeypatch.setattr(mcp_proxy, "MAX_SEARCH_SOURCE_BYTES", 4)
    _write_search_transcript(tmp_path, "Group", "job-1", "needle")

    result = mcp_proxy.search_transcripts("needle", group="Group")

    assert result["search_complete"] is False
    assert result["stop_reason"] == "execution_budget"
    assert result["transcripts_scanned"] == 0
    assert result["source_bytes_read"] == 0
    assert result["next_cursor"]


def test_search_transcripts_read_error_is_not_reported_as_complete(tmp_path, monkeypatch):
    monkeypatch.setattr(mcp_proxy, "OUTPUTS_DIR", tmp_path)
    transcript = _write_search_transcript(tmp_path, "Group", "job-1", "needle")
    original_read_bytes = Path.read_bytes

    def fail_read(path):
        if path == transcript:
            raise OSError("synthetic read failure")
        return original_read_bytes(path)

    monkeypatch.setattr(Path, "read_bytes", fail_read)

    result = mcp_proxy.search_transcripts("needle", group="Group")

    assert result["search_complete"] is False
    assert result["stop_reason"] == "transcript_read_error"
    assert result["has_more"] is True
    assert result["next_cursor"]


def test_search_transcripts_oversized_single_hit_is_explicit(tmp_path, monkeypatch):
    monkeypatch.setattr(mcp_proxy, "OUTPUTS_DIR", tmp_path)
    monkeypatch.setattr(mcp_proxy, "MAX_SEARCH_RESPONSE_BYTES", 1024)
    _write_search_transcript(tmp_path, "Group", "job-1", "needle")
    monkeypatch.setattr(mcp_proxy, "_load_jobs_index", lambda: [{
        "id": "job-1", "filename": "f" * 2000,
    }])

    result = mcp_proxy.search_transcripts("needle", group="Group")

    assert result["error"] == "hit_exceeds_response_limit"
    assert result["oversized_hit"] is True
    assert mcp_proxy._response_size(result) <= 1024


# --- Model catalogue proxying (no static list in the proxy) -------------------


def test_no_static_catalogue_is_embedded():
    """The proxy must not ship its own model list; drift is the bug being fixed."""
    assert not hasattr(mcp_proxy, "WHISPER_MODELS")
    assert not hasattr(mcp_proxy, "_VALID_MODELS")


def test_models_come_from_the_upstream_catalogue(fake_http):
    out = run(mcp_proxy.list_whisper_models())
    assert [m["model"] for m in out["models"]] == ["large-v3-turbo", "small"]
    assert out["default"] == "large-v3-turbo"
    assert out["stale"] is False
    assert out["age_seconds"] == 0
    assert any("/api/models" in r["url"] for r in fake_http.requests)


def test_legacy_model_fields_keep_their_names_and_types(fake_http):
    out = run(mcp_proxy.list_whisper_models())
    first = out["models"][0]
    for key in ("model", "params", "vram_gb", "speed", "accuracy", "note"):
        assert key in first, key
        assert isinstance(first[key], str), key
    assert first["model"] == "large-v3-turbo"
    assert first["params"] == "809M"
    # Availability is additive, so old clients that ignore it still work.
    assert first["present"] is True
    assert first["download_required"] is False


def test_unknown_inventory_stays_unknown_in_the_proxy(fake_http):
    out = run(mcp_proxy.list_whisper_models())
    small = [m for m in out["models"] if m["model"] == "small"][0]
    assert small["present"] is None
    assert small["download_required"] is None


def test_effective_default_is_null_not_invented(fake_http):
    fake_http.responses["/api/models"] = _catalogue_payload(
        default=None,
        config_error={"code": "UNKNOWN_MODEL", "message": "bad default"},
    )
    out = run(mcp_proxy.list_whisper_models())
    assert out["default"] is None
    assert out["configuration_error"]["code"] == "UNKNOWN_MODEL"


def test_stale_cache_is_served_within_the_ttl(fake_http, monkeypatch):
    run(mcp_proxy.list_whisper_models())  # populate the cache
    del fake_http.responses["/api/models"]  # upstream now 404s... use a failure
    fake_http.responses["/api/models"] = None

    class Boom(FakeClient):
        async def get(self, url):
            raise RuntimeError("connection refused")

    monkeypatch.setattr(mcp_proxy.httpx, "AsyncClient", Boom)
    out = run(mcp_proxy.list_whisper_models())
    assert out["stale"] is True
    assert out["age_seconds"] >= 0
    assert [m["model"] for m in out["models"]] == ["large-v3-turbo", "small"]


def test_failed_refresh_does_not_reset_the_stale_clock(fake_http, monkeypatch):
    run(mcp_proxy.list_whisper_models())
    url = f"{mcp_proxy.TRANSCRIBER_URL}/api/models"
    mcp_proxy._MODEL_CACHE[url]["fetched_at"] -= 100

    class Boom(FakeClient):
        async def get(self, url):
            raise RuntimeError("connection refused")

    monkeypatch.setattr(mcp_proxy.httpx, "AsyncClient", Boom)
    first = run(mcp_proxy.list_whisper_models())
    second = run(mcp_proxy.list_whisper_models())
    assert first["age_seconds"] >= 100
    assert second["age_seconds"] >= first["age_seconds"]


def test_stale_cache_expires_after_300_seconds(fake_http, monkeypatch):
    run(mcp_proxy.list_whisper_models())
    url = f"{mcp_proxy.TRANSCRIBER_URL}/api/models"
    mcp_proxy._MODEL_CACHE[url]["fetched_at"] -= 301

    class Boom(FakeClient):
        async def get(self, url):
            raise RuntimeError("connection refused")

    monkeypatch.setattr(mcp_proxy.httpx, "AsyncClient", Boom)
    out = run(mcp_proxy.list_whisper_models())
    assert out["error_code"] == "CATALOGUE_UNAVAILABLE"
    assert out["models"] == []


def test_404_reports_upgrade_immediately_and_never_serves_stale(fake_http):
    run(mcp_proxy.list_whisper_models())  # cache is warm
    fake_http.responses.pop("/api/models")  # FakeClient 404s unknown URLs
    out = run(mcp_proxy.list_whisper_models())
    assert out["error_code"] == "UPSTREAM_NEEDS_UPGRADE"
    assert "upgrade" in out["error"].lower()
    assert out["models"] == []


def test_no_previous_success_and_upstream_down(fake_http, monkeypatch):
    class Boom(FakeClient):
        async def get(self, url):
            raise RuntimeError("connection refused")

    monkeypatch.setattr(mcp_proxy.httpx, "AsyncClient", Boom)
    out = run(mcp_proxy.list_whisper_models())
    assert out["error_code"] == "CATALOGUE_UNAVAILABLE"


def test_alias_resolves_to_the_canonical_id(fake_http, tmp_path):
    fake_http.responses["/api/vram"] = {"devices": []}
    fake_http.responses["/api/transcribe"] = {"job_id": "job-alias"}
    out = run(mcp_proxy.transcribe_audio(str(_audio_file(tmp_path)), "turbo"))
    assert out["job_id"] == "job-alias"
    post = [r for r in fake_http.requests if r["method"] == "POST"][0]
    assert post["data"]["whisper_model"] == "large-v3-turbo"


def test_unknown_model_is_rejected_with_catalogue_options(fake_http, tmp_path):
    out = run(mcp_proxy.transcribe_audio(str(_audio_file(tmp_path)), "large-v9"))
    assert "not in the supported list" in out["error"]
    assert [m["model"] for m in out["supported_models"]] == ["large-v3-turbo", "small"]
    assert not [r for r in fake_http.requests if r["method"] == "POST"]
