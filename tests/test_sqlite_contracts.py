"""Characterization of the legacy transcript representations for SQLite task 01."""

import asyncio
import json
from pathlib import Path

import app


FIXTURES = Path(__file__).parent / "fixtures" / "sqlite_contracts"


def test_synthetic_legacy_and_api_fixtures_preserve_contract_fields():
    index = json.loads((FIXTURES / "legacy" / "jobs-index.json").read_text(encoding="utf-8"))
    job = json.loads((FIXTURES / "legacy" / "job.json").read_text(encoding="utf-8"))
    words = json.loads((FIXTURES / "legacy" / "words.json").read_text(encoding="utf-8"))
    api_job = json.loads((FIXTURES / "api" / "job.json").read_text(encoding="utf-8"))
    api_words = json.loads((FIXTURES / "api" / "words-response.json").read_text(encoding="utf-8"))

    assert index[0]["id"] == job["id"] == api_job["id"] == "fixture-job-01"
    assert job["legacy_unknown"] == {"keep": True}
    assert words["fixture_unknown_field"] == {"preserve": "synthetic"}
    assert words["words"][0]["text"] == api_words["words"][0]["text"] == "สวัสดี"
    assert words["words"][0]["start"] == api_words["words"][0]["start"] == 0.125001
    assert api_job["files"]["json"].endswith("_words.json")


def test_manual_transcript_save_changes_plaintext_without_changing_word_json(tmp_path, monkeypatch):
    job_id = "characterization-text-edit"
    txt_path = tmp_path / "transcript.txt"
    words_path = tmp_path / "words.json"
    txt_path.write_text("[Speaker 0]: machine text", encoding="utf-8")
    original_words = {"info": {"language": "th"}, "speakers": ["Speaker 0"], "words": [
        {"text": "สวัสดี", "start": 0.125001, "end": 0.625009, "speaker": "Speaker 0"}
    ]}
    words_path.write_text(json.dumps(original_words, ensure_ascii=False), encoding="utf-8")
    monkeypatch.setitem(app.jobs, job_id, {
        "id": job_id,
        "files": {"txt": str(txt_path), "json": str(words_path)},
    })

    asyncio.run(app.save_transcript(job_id, content="[Speaker 0]: human text"))

    assert txt_path.read_text(encoding="utf-8") == "[Speaker 0]: human text"
    assert json.loads(words_path.read_text(encoding="utf-8")) == original_words


def test_speaker_edit_rewrites_word_json_and_regenerates_text_exports(tmp_path, monkeypatch):
    job_id = "characterization-speaker-edit"
    words_path = tmp_path / "words.json"
    txt_path = tmp_path / "transcript.txt"
    srt_path = tmp_path / "transcript.srt"
    payload = {
        "info": {"language": "th", "duration": 1.0},
        "speakers": ["Speaker 0"],
        "words": [
            {"text": "สวัสดี", "start": 0.1, "end": 0.5, "speaker": "Speaker 0"},
            {"text": "ครับ", "start": 0.6, "end": 0.9, "speaker": "Speaker 0"},
        ],
    }
    words_path.write_text(json.dumps(payload, ensure_ascii=False), encoding="utf-8")
    monkeypatch.setitem(app.jobs, job_id, {
        "id": job_id,
        "files": {"json": str(words_path), "txt": str(txt_path), "srt": str(srt_path)},
    })
    monkeypatch.setattr(app, "_save_job_json", lambda _job_id: None)
    monkeypatch.setattr(app, "_save_jobs_index", lambda: None)

    _, edited = app._load_words_payload(job_id)
    edited["words"][0]["speaker"] = "Interviewer"
    edited["words"][1]["speaker"] = "Interviewer"
    app._rewrite_job_outputs(job_id, words_path, edited)

    stored = json.loads(words_path.read_text(encoding="utf-8"))
    assert stored["speakers"] == ["Interviewer"]
    assert [word["speaker"] for word in stored["words"]] == ["Interviewer", "Interviewer"]
    assert "Interviewer" in txt_path.read_text(encoding="utf-8")
    assert "Interviewer" in srt_path.read_text(encoding="utf-8")
