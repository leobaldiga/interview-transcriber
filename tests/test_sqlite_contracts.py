"""Characterization tests for SQLite task 01.

Two deliberate scopes are labelled in every test name/docstring:

1. SYNTHETIC FIXTURE SHAPE — parses the checked-in synthetic contract fixtures
   and asserts internal consistency. This proves nothing about the running
   application; it only keeps the fixture files mutually coherent.
2. ROUTE CHARACTERIZATION — drives the real FastAPI routes with
   ``fastapi.testclient.TestClient`` against a throwaway storage root and
   compares the responses to the API fixtures that documents/sqlite/contracts.md
   publishes as the compatibility contract. A route/fixture drift fails a test.

The route tests do not mock persistence: they exercise the same helper code the
browser and MCP clients hit (``_resolve_job_path``, ``_load_words_payload``,
``_rewrite_job_outputs``, ``build_diarized_transcript``, ``build_srt``). They
never start inference, touch a model, read real interview data, or write outside
``tmp_path``; ``app.BASE_DIR``/``OUTPUT_DIR``/``JOBS_INDEX_PATH`` are redirected
before the test client's startup/lifespan runs so no real jobs index is loaded
or rewritten.
"""

import json
from pathlib import Path

import pytest
from fastapi.testclient import TestClient

import app

FIXTURES = Path(__file__).parent / "fixtures" / "sqlite_contracts"
API = FIXTURES / "api"
LEGACY = FIXTURES / "legacy"

GROUP = "Research Demo"
JOB_ID = "fixture-job-01"

# The synthetic transcript used by every route test: Thai text with combining
# marks, microsecond-accurate float timings, and an explicit word order.
THAI_WORDS = {
    "info": {"language": "th", "language_probability": 0.99, "duration": 12.5},
    "speakers": ["Speaker 0"],
    "words": [
        {"text": "สวัสดี", "start": 0.125001, "end": 0.625009, "speaker": "Speaker 0"},
        {"text": "ครับ", "start": 0.700001, "end": 1.100009, "speaker": "Speaker 0"},
    ],
}


def _load(name: str) -> dict:
    return json.loads((API / name).read_text(encoding="utf-8"))


@pytest.fixture
def storage(tmp_path, monkeypatch):
    """Redirect every storage root into tmp_path before any app startup runs."""
    base = tmp_path.resolve()
    outputs = base / "outputs"
    uploads = base / "uploads"
    outputs.mkdir(parents=True)
    uploads.mkdir(parents=True)

    monkeypatch.setattr(app, "BASE_DIR", base)
    monkeypatch.setattr(app, "OUTPUT_DIR", outputs)
    monkeypatch.setattr(app, "UPLOAD_DIR", uploads)
    monkeypatch.setattr(app, "JOBS_INDEX_PATH", outputs / "jobs.json")

    app.jobs.clear()
    app._queue_order.clear()
    app._active_pids.clear()
    app._live_segments.clear()
    yield base
    app.jobs.clear()
    app._queue_order.clear()
    app._active_pids.clear()
    app._live_segments.clear()


@pytest.fixture
def client(storage):
    # Entering the context triggers lifespan startup, which reads the (empty)
    # redirected jobs index — never the repository's real outputs/jobs.json.
    with TestClient(app.app) as test_client:
        yield test_client


def _seed_job(base: Path, *, words: dict | None = None, job_id: str = JOB_ID) -> Path:
    """Materialize an on-disk job the way the transcriber leaves one, and register it."""
    payload = json.loads(json.dumps(words if words is not None else THAI_WORDS, ensure_ascii=False))
    job_dir = base / "outputs" / GROUP / job_id
    job_dir.mkdir(parents=True, exist_ok=True)
    (job_dir / "synthetic_thai_words.json").write_text(
        json.dumps(payload, ensure_ascii=False, indent=2), encoding="utf-8"
    )
    (job_dir / "synthetic_thai.txt").write_text(
        app.build_diarized_transcript(payload["words"]), encoding="utf-8"
    )
    (job_dir / "synthetic_thai.srt").write_text(app.build_srt(payload["words"]), encoding="utf-8")

    job = {
        "id": job_id,
        "filename": "synthetic_thai.wav",
        "group": GROUP,
        "status": "complete",
        "created_at": "2026-01-02T03:04:05.123456",
        "completed_at": "2026-01-02T03:05:06.654321",
        "duration": 12.5,
        "language": "th",
        "num_speakers": len(payload["speakers"]),
        "files": {
            "txt": f"outputs/{GROUP}/{job_id}/synthetic_thai.txt",
            "srt": f"outputs/{GROUP}/{job_id}/synthetic_thai.srt",
            "json": f"outputs/{GROUP}/{job_id}/synthetic_thai_words.json",
        },
    }
    app.jobs[job_id] = job
    return job_dir


def _read_json(path: Path) -> dict:
    return json.loads(path.read_text(encoding="utf-8"))


# --------------------------------------------------------------------------- #
# Scope 1: synthetic fixture shape (no application behavior claimed)
# --------------------------------------------------------------------------- #


def test_synthetic_fixture_shape_is_consistent():
    """SYNTHETIC FIXTURE SHAPE: the checked-in example files agree with each other."""
    index = json.loads((LEGACY / "jobs-index.json").read_text(encoding="utf-8"))
    legacy_job = json.loads((LEGACY / "job.json").read_text(encoding="utf-8"))
    legacy_words = json.loads((LEGACY / "words.json").read_text(encoding="utf-8"))
    api_job = _load("job.json")
    api_words = _load("words-response.json")

    assert index[0]["id"] == legacy_job["id"] == api_job["id"] == JOB_ID
    assert legacy_job["legacy_unknown"] == {"keep": True}
    assert legacy_words["fixture_unknown_field"] == {"preserve": "synthetic"}
    # The API fixture preserves Thai text and exact float timing from the source.
    assert legacy_words["words"][0]["text"] == api_words["words"][0]["text"] == "สวัสดี"
    assert legacy_words["words"][0]["start"] == api_words["words"][0]["start"] == 0.125001
    assert api_job["files"]["json"].endswith("_words.json")


# --------------------------------------------------------------------------- #
# Scope 2: route characterization against the real application
# --------------------------------------------------------------------------- #


def test_job_detail_route_matches_api_fixture(client, storage):
    """ROUTE CHARACTERIZATION: GET /api/jobs/{id} returns the published API shape."""
    _seed_job(storage)

    response = client.get(f"/api/jobs/{JOB_ID}")

    assert response.status_code == 200
    expected = _load("job.json")
    assert response.json() == expected
    # Guard the fields that carry the browser/MCP contract, not just the whole blob.
    body = response.json()
    assert body["id"] == JOB_ID
    assert body["files"]["json"].endswith("_words.json")
    assert body["language"] == "th"
    assert body["created_at"] == "2026-01-02T03:04:05.123456"


def test_words_route_matches_api_fixture(client, storage):
    """ROUTE CHARACTERIZATION: GET /api/words/{id} returns structured, timed words."""
    _seed_job(storage)

    response = client.get(f"/api/words/{JOB_ID}")

    assert response.status_code == 200
    body = response.json()
    assert body == _load("words-response.json")
    assert [w["text"] for w in body["words"]] == ["สวัสดี", "ครับ"]
    assert [w["start"] for w in body["words"]] == [0.125001, 0.700001]
    assert body["speakers"] == ["Speaker 0"]
    # Characterized absence, not an oversight: today's payload carries no
    # revision identifier, so a client cannot detect plaintext/timed divergence
    # from this response. `docs/sqlite/contracts.md` §10.1 records that as a
    # proposed additive API change (approval gated with Q2) and does not assume
    # the field exists. If a task ever adds it, this assertion is the one that
    # must be changed deliberately, together with that approval.
    assert "revision_id" not in body
    assert all("revision_id" not in w for w in body["words"])


def test_manual_transcript_save_changes_txt_without_touching_words_or_srt(client, storage):
    """ROUTE CHARACTERIZATION: POST /api/transcript/{id} rewrites TXT only.

    This is the behavior `docs/sqlite/contracts.md` §10.1 must preserve: a
    plaintext edit on a *timed* job changes what TXT serves and leaves the
    structured/timed representation (words + SRT) fully retrievable. The
    contract reaches that by keeping `current_revision_id` (plaintext authority)
    and `timed_revision_id` (timed authority) distinct; this test pins the
    observable API behavior that design has to match.
    """
    job_dir = _seed_job(storage)
    words_path = job_dir / "synthetic_thai_words.json"
    srt_path = job_dir / "synthetic_thai.srt"
    txt_path = job_dir / "synthetic_thai.txt"
    words_before = words_path.read_bytes()
    srt_before = srt_path.read_bytes()

    # Capture the timed payloads as served *before* the edit.
    words_http_before = client.get(f"/api/words/{JOB_ID}")
    srt_http_before = client.get(f"/api/preview/{JOB_ID}/srt")
    srt_dl_before = client.get(f"/api/download/{JOB_ID}/srt")
    assert words_http_before.status_code == 200
    assert srt_http_before.status_code == 200
    assert srt_dl_before.status_code == 200

    response = client.post(
        f"/api/transcript/{JOB_ID}", data={"content": "[Speaker 0]: human edited text"}
    )

    assert response.status_code == 200
    assert response.json() == {"ok": True}
    assert txt_path.read_text(encoding="utf-8") == "[Speaker 0]: human edited text"
    # Manual save must not silently rewrite the structured revision or its SRT.
    assert words_path.read_bytes() == words_before
    assert srt_path.read_bytes() == srt_before
    # And the plaintext is what the preview route now serves.
    preview = client.get(f"/api/preview/{JOB_ID}/txt")
    assert preview.status_code == 200
    assert preview.json()["content"] == "[Speaker 0]: human edited text"

    # The finding-2 requirement: timed data stays available after a plaintext save.
    words_http_after = client.get(f"/api/words/{JOB_ID}")
    assert words_http_after.status_code == 200
    assert words_http_after.json() == words_http_before.json()

    srt_http_after = client.get(f"/api/preview/{JOB_ID}/srt")
    assert srt_http_after.status_code == 200
    assert srt_http_after.json() == srt_http_before.json()

    srt_dl_after = client.get(f"/api/download/{JOB_ID}/srt")
    assert srt_dl_after.status_code == 200
    assert srt_dl_after.content == srt_dl_before.content
    # Preserved timings are the structured source's, not an alignment of the edit.
    assert "00:00:00,125 --> 00:00:01,100" in srt_dl_after.content.decode("utf-8")


def test_speaker_rename_route_updates_structured_data_and_regenerates_exports(client, storage):
    """ROUTE CHARACTERIZATION: POST .../speakers/rename mutates words + TXT + SRT."""
    job_dir = _seed_job(storage)
    words_path = job_dir / "synthetic_thai_words.json"

    response = client.post(
        f"/api/jobs/{JOB_ID}/speakers/rename",
        data={"old_name": "Speaker 0", "new_name": "Interviewer"},
    )

    assert response.status_code == 200
    assert response.json() == _load("speaker-rename-response.json")

    stored = _read_json(words_path)
    assert stored == _load("words-after-rename.json")
    # Timing precision and word order survive the rename unchanged.
    assert [w["start"] for w in stored["words"]] == [0.125001, 0.700001]
    assert [w["text"] for w in stored["words"]] == ["สวัสดี", "ครับ"]
    assert stored["speakers"] == ["Interviewer"]
    assert [w["speaker"] for w in stored["words"]] == ["Interviewer", "Interviewer"]

    txt = (job_dir / "synthetic_thai.txt").read_text(encoding="utf-8")
    srt = (job_dir / "synthetic_thai.srt").read_text(encoding="utf-8")
    assert txt == "[Interviewer]: สวัสดีครับ"
    assert srt == "1\n00:00:00,125 --> 00:00:01,100\n[Interviewer]: สวัสดีครับ\n"


def test_speaker_merge_route_updates_structured_data_and_regenerates_exports(client, storage):
    """ROUTE CHARACTERIZATION: POST .../speakers/merge collapses speakers + exports."""
    merge_words = {
        "info": {"language": "th", "duration": 2.0},
        "speakers": ["Speaker 0", "Speaker 1"],
        "words": [
            {"text": "สวัสดี", "start": 0.125001, "end": 0.625009, "speaker": "Speaker 0"},
            {"text": "ครับ", "start": 0.700001, "end": 1.100009, "speaker": "Speaker 1"},
            {"text": "ขอบคุณ", "start": 1.200004, "end": 1.800007, "speaker": "Speaker 0"},
        ],
    }
    job_dir = _seed_job(storage, words=merge_words)
    words_path = job_dir / "synthetic_thai_words.json"

    response = client.post(
        f"/api/jobs/{JOB_ID}/speakers/merge",
        data={"speakers": json.dumps(["Speaker 0", "Speaker 1"]), "target_name": "Interviewer"},
    )

    assert response.status_code == 200
    assert response.json() == _load("speaker-merge-response.json")

    stored = _read_json(words_path)
    assert stored == _load("words-after-merge.json")
    assert [w["start"] for w in stored["words"]] == [0.125001, 0.700001, 1.200004]
    assert stored["speakers"] == ["Interviewer"]

    txt = (job_dir / "synthetic_thai.txt").read_text(encoding="utf-8")
    srt = (job_dir / "synthetic_thai.srt").read_text(encoding="utf-8")
    # Merging into one speaker collapses the former speaker boundaries.
    assert txt == "[Interviewer]: สวัสดีครับขอบคุณ"
    assert srt == "1\n00:00:00,125 --> 00:00:01,800\n[Interviewer]: สวัสดีครับขอบคุณ\n"
    assert app.jobs[JOB_ID]["num_speakers"] == 1


def test_route_error_responses_match_recorded_shapes(client, storage):
    """ROUTE CHARACTERIZATION: existing error statuses/bodies are the API contract."""
    _seed_job(storage)

    cases = {
        "job_not_found": client.get("/api/jobs/does-not-exist"),
        "words_not_found": client.get("/api/words/does-not-exist"),
        "speaker_not_found": client.post(
            f"/api/jobs/{JOB_ID}/speakers/rename",
            data={"old_name": "Nobody", "new_name": "Interviewer"},
        ),
        "merge_too_few": client.post(
            f"/api/jobs/{JOB_ID}/speakers/merge",
            data={"speakers": json.dumps(["Speaker 0"]), "target_name": "Interviewer"},
        ),
        "merge_bad_json": client.post(
            f"/api/jobs/{JOB_ID}/speakers/merge",
            data={"speakers": "not-json", "target_name": "Interviewer"},
        ),
    }
    expected = _load("error-responses.json")

    for name, response in cases.items():
        assert response.status_code == expected[name]["status"], name
        assert response.json() == expected[name]["body"], name


def test_preview_and_download_serve_files_selected_by_job_metadata(client, storage):
    """ROUTE CHARACTERIZATION: export routes resolve through job["files"], not a fixed name."""
    _seed_job(storage)

    preview = client.get(f"/api/preview/{JOB_ID}/txt")
    assert preview.status_code == 200
    assert preview.json() == {"content": "[Speaker 0]: สวัสดีครับ", "filename": "synthetic_thai.txt"}

    download = client.get(f"/api/download/{JOB_ID}/txt")
    assert download.status_code == 200
    assert download.content == "[Speaker 0]: สวัสดีครับ".encode("utf-8")

    missing_kind = client.get(f"/api/download/{JOB_ID}/mp4")
    assert missing_kind.status_code == 404
    assert missing_kind.json() == {"detail": "No mp4 file for this job"}
