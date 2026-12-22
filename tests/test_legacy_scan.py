"""Task 06 acceptance tests for ``storage/legacy_scan.py``.

The scanner is read-only and report-first: sources stay byte-for-byte
unchanged, no database/network/worker access happens, and conflicts are
reported for operator resolution rather than merged (Q1/Q6). These tests use
synthetic trees only — never interview data.
"""

from __future__ import annotations

import hashlib
import json
import sqlite3
import socket
from pathlib import Path

import pytest

from storage.errors import StorageError
from storage.legacy_scan import (
    inspect_legacy,
    main,
    render_scan_text,
    scan_legacy,
    write_scan_report,
)
from storage.records import LegacySource, RootMappings

_JOB_JSON = json.loads(
    Path("tests/fixtures/sqlite_contracts/legacy/job.json").read_text(
        encoding="utf-8"
    )
)
_WORDS_JSON = json.loads(
    Path("tests/fixtures/sqlite_contracts/legacy/words.json").read_text(
        encoding="utf-8"
    )
)


def _write_job_dir(
    base: Path,
    group: str = "Research Demo",
    job_id: str = "fixture-job-01",
    *,
    job_json: dict | None = None,
    words: dict | None = None,
    txt: str | None = "สวัสดีครับ",
    srt: str | None = None,
    audio: bool = True,
    files: dict | None = None,
) -> Path:
    job_dir = base / "outputs" / group / job_id
    job_dir.mkdir(parents=True, exist_ok=True)
    payload = dict(_JOB_JSON)
    if job_json is not None:
        payload.update(job_json)
    payload.setdefault("id", job_id)
    payload.setdefault("group", group)
    if files is not None:
        payload["files"] = files
    (job_dir / "job.json").write_text(
        json.dumps(payload, ensure_ascii=False), encoding="utf-8"
    )
    if words is not False:
        (job_dir / "synthetic_thai_words.json").write_text(
            json.dumps(words if words is not None else _WORDS_JSON, ensure_ascii=False),
            encoding="utf-8",
        )
    if txt is not None:
        (job_dir / "synthetic_thai.txt").write_text(txt, encoding="utf-8")
    if srt is not None:
        (job_dir / "synthetic_thai.srt").write_text(srt, encoding="utf-8")
    if audio:
        uploads = base / "uploads"
        uploads.mkdir(exist_ok=True)
        (uploads / f"{job_id}_synthetic_thai.wav").write_bytes(b"RIFF-data")
    return job_dir


def _write_index(base: Path, entries: list[dict]) -> None:
    (base / "outputs" / "jobs.json").write_text(
        json.dumps(entries, ensure_ascii=False), encoding="utf-8"
    )


def _default_index_entry(job_id: str = "fixture-job-01") -> dict:
    return {
        "id": job_id,
        "filename": "synthetic_thai.wav",
        "group": "Research Demo",
        "status": "complete",
        "created_at": "2026-01-02T03:04:05.123456",
        "completed_at": "2026-01-02T03:05:06.654321",
        "duration": 12.5,
        "language": "th",
        "files": {
            "txt": f"outputs/Research Demo/{job_id}/synthetic_thai.txt",
            "srt": f"outputs/Research Demo/{job_id}/synthetic_thai.srt",
            "json": f"outputs/Research Demo/{job_id}/synthetic_thai_words.json",
            "audio": f"uploads/{job_id}_synthetic_thai.wav",
        },
        "num_speakers": 1,
        "error": None,
    }


_SRT = "1\n00:00:00,125 --> 00:00:01,100\nสวัสดีครับ\n\n"


def _make_tree(tmp_path: Path) -> Path:
    base = tmp_path / "legacy"
    _write_job_dir(base, srt=_SRT)
    _write_index(base, [_default_index_entry()])
    return base


def _mappings(base: Path) -> RootMappings:
    return RootMappings(
        media=str(base / "uploads"),
        artifact=str(base / "outputs"),
        legacy=str(base),
    )


def _source(base: Path) -> LegacySource:
    return LegacySource(root_id="legacy", path=str(base), kind="directory")


def _tree_hashes(base: Path) -> dict[str, str]:
    hashes: dict[str, str] = {}
    for path in sorted(base.rglob("*")):
        if path.is_file():
            hashes[str(path.relative_to(base))] = hashlib.sha256(
                path.read_bytes()
            ).hexdigest()
    return hashes


@pytest.fixture(autouse=True)
def _trap_db_and_network(monkeypatch):
    """No DB/network access may happen during a scan (task 06 boundary)."""

    def _fail(*args, **kwargs):
        raise AssertionError("scanner attempted database or network access")

    monkeypatch.setattr(sqlite3, "connect", _fail)
    monkeypatch.setattr(socket, "socket", _fail)
    monkeypatch.setattr(socket, "create_connection", _fail)


# ---------------------------------------------------------------------------
# read-only behavior


class TestReadOnly:
    def test_sources_byte_for_byte_unchanged(self, tmp_path):
        base = _make_tree(tmp_path)
        before = _tree_hashes(base)
        scan_legacy(_source(base), _mappings(base))
        assert _tree_hashes(base) == before
        # no new files or directories either
        assert not [p for p in base.rglob("*") if "report" in p.name]

    def test_scan_of_missing_root_fails_cleanly(self, tmp_path):
        result = scan_legacy(
            LegacySource(
                root_id="legacy", path=str(tmp_path / "nope"), kind="directory"
            ),
            RootMappings(),
        )
        assert result.status == "failed"
        assert result.counts.jobs_normalized == 0
        assert any(i.code == "missing_file" for i in result.issues)


# ---------------------------------------------------------------------------
# normalization fidelity


class TestNormalization:
    def test_words_json_becomes_timed_candidate_with_verbatim_word_data(
        self, tmp_path
    ):
        base = _make_tree(tmp_path)
        result = scan_legacy(_source(base), _mappings(base))
        words = [
            t
            for t in result.transcripts
            if t.segments and t.segments[0].word_data_json is not None
        ]
        assert len(words) == 1
        candidate = words[0]
        assert candidate.has_timing is True
        assert candidate.origin == "legacy_unknown"
        assert candidate.language_code == "th"
        assert candidate.duration_s == 12.5
        (segment,) = candidate.segments
        assert segment.speaker_label == "Speaker 0"
        assert segment.start_s == pytest.approx(0.125001)
        assert segment.end_s == pytest.approx(1.100009)
        # word data is preserved verbatim, key for key
        assert json.loads(segment.word_data_json) == _WORDS_JSON["words"]

    def test_speaker_turns_split_segments(self, tmp_path):
        base = tmp_path / "legacy"
        words = {
            "info": {"language": "th", "duration": 3.0},
            "speakers": ["Speaker 0", "Speaker 1"],
            "words": [
                {"text": "สวัสดี", "start": 0.1, "end": 0.5, "speaker": "Speaker 0"},
                {"text": "ครับ", "start": 0.6, "end": 0.9, "speaker": "Speaker 0"},
                {"text": "ค่ะ", "start": 1.0, "end": 1.4, "speaker": "Speaker 1"},
            ],
        }
        _write_job_dir(base, words=words)
        result = scan_legacy(_source(base), _mappings(base))
        words_candidate = [
            t
            for t in result.transcripts
            if t.segments and t.segments[0].word_data_json is not None
        ][0]
        assert [s.speaker_label for s in words_candidate.segments] == [
            "Speaker 0",
            "Speaker 1",
        ]
        assert words_candidate.segments[0].end_s == pytest.approx(0.9)
        assert words_candidate.segments[1].start_s == pytest.approx(1.0)
        # each turn keeps only its own words, verbatim
        assert len(json.loads(words_candidate.segments[0].word_data_json)) == 2
        assert len(json.loads(words_candidate.segments[1].word_data_json)) == 1

    def test_txt_becomes_text_candidate(self, tmp_path):
        base = _make_tree(tmp_path)
        result = scan_legacy(_source(base), _mappings(base))
        txt = [t for t in result.transcripts if t.text_body is not None]
        assert len(txt) == 1
        assert txt[0].origin == "text_only_import"
        assert txt[0].has_timing is False
        assert txt[0].text_body == "สวัสดีครับ"

    def test_srt_becomes_timed_candidate(self, tmp_path):
        base = tmp_path / "legacy"
        srt = "1\n00:00:00,125 --> 00:00:01,100\nสวัสดีครับ\n\n"
        _write_job_dir(base, srt=srt, txt=None)
        result = scan_legacy(_source(base), _mappings(base))
        srt_candidate = [
            t for t in result.transcripts if t.source_ref.endswith(".srt")
        ]
        assert len(srt_candidate) == 1
        (segment,) = srt_candidate[0].segments
        assert segment.start_s == pytest.approx(0.125)
        assert segment.end_s == pytest.approx(1.1)
        assert segment.text == "สวัสดีครับ"

    def test_run_record_from_job_json(self, tmp_path):
        base = _make_tree(tmp_path)
        result = scan_legacy(_source(base), _mappings(base))
        (run,) = result.runs
        assert run.job_public_id == "fixture-job-01"
        assert run.attempt == 1
        assert run.status == "complete"
        assert run.started_at_raw == "2026-01-02T03:04:05.123456"
        assert run.ended_at_raw == "2026-01-02T03:05:06.654321"
        assert run.model_source == "fixture-model"

    def test_unknown_fields_preserved_not_interpreted(self, tmp_path):
        base = _make_tree(tmp_path)
        result = scan_legacy(_source(base), _mappings(base))
        (job,) = result.jobs
        unknown = json.loads(job.unknown_fields_json)
        assert unknown == {"legacy_unknown": {"keep": True}}

    def test_artifacts_mapped_with_hash_and_size(self, tmp_path):
        base = _make_tree(tmp_path)
        result = scan_legacy(_source(base), _mappings(base))
        by_kind = {a.kind: a for a in result.artifacts}
        assert set(by_kind) == {
            "transcript_txt",
            "transcript_json",
            "subtitle_srt",
            "audio_conversion",
        }
        assert by_kind["audio_conversion"].root_id == "media"
        assert by_kind["transcript_txt"].root_id == "artifact"
        assert (
            by_kind["transcript_txt"].relative_path
            == "Research Demo/fixture-job-01/synthetic_thai.txt"
        )
        expected = hashlib.sha256(
            (base / "outputs/Research Demo/fixture-job-01/synthetic_thai.txt")
            .read_bytes()
        ).hexdigest()
        assert by_kind["transcript_txt"].sha256 == expected
        assert by_kind["transcript_txt"].size_bytes > 0

    def test_dictionaries_preserve_insertion_order(self, tmp_path):
        base = _make_tree(tmp_path)
        (base / "outputs" / "dictionary.json").write_text(
            '{"กข": "คำแทน", "second": "2nd"}', encoding="utf-8"
        )
        (base / "outputs" / "Research Demo" / "dictionary.json").write_text(
            '{"spk": "Speaker"}', encoding="utf-8"
        )
        result = scan_legacy(_source(base), _mappings(base))
        global_dict = [d for d in result.dictionaries if d.scope_kind == "global"]
        group_dict = [d for d in result.dictionaries if d.scope_kind == "group"]
        assert [(e.source_key, e.replacement, e.ordinal) for e in global_dict[0].entries] == [
            ("กข", "คำแทน", 0),
            ("second", "2nd", 1),
        ]
        assert group_dict[0].group_name == "Research Demo"
        assert [(e.source_key, e.ordinal) for e in group_dict[0].entries] == [
            ("spk", 0)
        ]


# ---------------------------------------------------------------------------
# discovery and partial scans


class TestDiscovery:
    def test_missing_index_still_finds_jobs(self, tmp_path):
        base = tmp_path / "legacy"
        _write_job_dir(base)  # no jobs.json written
        result = scan_legacy(_source(base), _mappings(base))
        assert result.counts.jobs_normalized == 1
        assert any(i.code == "missing_file" for i in result.issues)

    def test_unindexed_job_discovered_and_reported(self, tmp_path):
        base = tmp_path / "legacy"
        _write_job_dir(base, job_id="indexed-01")
        _write_job_dir(base, job_id="unindexed-02")
        _write_index(base, [_default_index_entry("indexed-01")])
        result = scan_legacy(_source(base), _mappings(base))
        assert result.counts.jobs_normalized == 2
        assert {j.public_id for j in result.jobs} == {"indexed-01", "unindexed-02"}

    def test_index_entry_without_directory_reported(self, tmp_path):
        base = _make_tree(tmp_path)
        entries = [_default_index_entry(), _default_index_entry("ghost-02")]
        _write_index(base, entries)
        result = scan_legacy(_source(base), _mappings(base))
        assert result.counts.jobs_normalized == 1
        ghost = [i for i in result.issues if i.job_public_id == "ghost-02"]
        assert ghost and ghost[0].code == "missing_file"

    def test_valid_records_survive_malformed_siblings(self, tmp_path):
        base = tmp_path / "legacy"
        _write_job_dir(base, job_id="good-01")
        bad_dir = base / "outputs" / "Research Demo" / "bad-02"
        bad_dir.mkdir(parents=True)
        (bad_dir / "job.json").write_text("{ not json", encoding="utf-8")
        result = scan_legacy(_source(base), _mappings(base))
        assert result.status == "partial"
        assert result.counts.jobs_normalized == 1
        assert result.jobs[0].public_id == "good-01"
        assert any(
            i.code == "malformed_json" and i.job_public_id == "bad-02"
            for i in result.issues
        )

    def test_orphan_directory_reported(self, tmp_path):
        base = _make_tree(tmp_path)
        orphan = base / "outputs" / "Research Demo" / "orphan-99"
        orphan.mkdir()
        (orphan / "leftover.txt").write_text("data", encoding="utf-8")
        result = scan_legacy(_source(base), _mappings(base))
        assert any(i.code == "orphan_directory" for i in result.issues)


# ---------------------------------------------------------------------------
# conflicts


class TestConflicts:
    def test_duplicate_public_id_is_blocking(self, tmp_path):
        base = tmp_path / "legacy"
        # two groups, same job id in each
        _write_job_dir(base, group="GroupA", job_id="dup-01")
        _write_job_dir(base, group="GroupB", job_id="dup-01")
        result = scan_legacy(_source(base), _mappings(base))
        dup = [i for i in result.issues if i.code == "duplicate_public_id"]
        assert dup and dup[0].blocking
        assert result.counts.jobs_normalized == 1

    def test_index_job_json_contradiction_is_blocking(self, tmp_path):
        base = _make_tree(tmp_path)
        entries = [_default_index_entry()]
        entries[0]["status"] = "error"
        _write_index(base, entries)
        result = scan_legacy(_source(base), _mappings(base))
        contradiction = [
            i for i in result.issues if i.code == "contradictory_source"
        ]
        assert contradiction and contradiction[0].blocking
        assert set(contradiction[0].conflicting_values) == {"jobs.json", "job.json"}

    def test_conflicting_transcript_authority_is_blocking_for_operator(
        self, tmp_path
    ):
        # Q1: a plaintext export alongside machine exports is never merged
        base = _make_tree(tmp_path)
        result = scan_legacy(_source(base), _mappings(base))
        authority = [
            i for i in result.issues if i.code == "conflicting_transcript_authority"
        ]
        assert authority and authority[0].blocking
        assert authority[0].proposed_action and "Q1" in authority[0].proposed_action
        # all three candidates are still reported; nothing was chosen
        assert result.counts.transcript_candidates == 3

    def test_single_transcript_source_has_no_authority_conflict(self, tmp_path):
        base = tmp_path / "legacy"
        _write_job_dir(base, txt=None)
        result = scan_legacy(_source(base), _mappings(base))
        assert not [
            i for i in result.issues if i.code == "conflicting_transcript_authority"
        ]

    def test_missing_file_reported(self, tmp_path):
        base = _make_tree(tmp_path)
        (base / "outputs/Research Demo/fixture-job-01/synthetic_thai.txt").unlink()
        result = scan_legacy(_source(base), _mappings(base))
        missing = [i for i in result.issues if i.code == "missing_file"]
        assert missing

    def test_unmappable_path_reported(self, tmp_path):
        base = tmp_path / "legacy"
        _write_job_dir(base, job_id="odd-01")
        job_json_path = base / "outputs/Research Demo/odd-01/job.json"
        payload = json.loads(job_json_path.read_text(encoding="utf-8"))
        payload["files"]["audio"] = "/elsewhere/not/mapped.wav"
        job_json_path.write_text(json.dumps(payload), encoding="utf-8")
        result = scan_legacy(_source(base), _mappings(base))
        unmapped = [i for i in result.issues if i.code == "unmappable_path"]
        assert unmapped
        assert result.unmappable_paths


# ---------------------------------------------------------------------------
# determinism


class TestDeterminism:
    def test_repeated_scans_are_identical(self, tmp_path):
        base = _make_tree(tmp_path)
        first = scan_legacy(_source(base), _mappings(base))
        second = scan_legacy(_source(base), _mappings(base))
        assert first.jobs == second.jobs
        assert first.runs == second.runs
        assert first.transcripts == second.transcripts
        assert first.artifacts == second.artifacts
        assert first.dictionaries == second.dictionaries
        assert first.issues == second.issues
        assert first.counts == second.counts
        assert first.unmappable_paths == second.unmappable_paths
        assert first.status == second.status


# ---------------------------------------------------------------------------
# reports


class TestReports:
    def test_write_scan_report_outside_roots(self, tmp_path):
        base = _make_tree(tmp_path)
        result = scan_legacy(_source(base), _mappings(base))
        destination = tmp_path / "reports" / "scan.json"
        written = write_scan_report(result, destination)
        assert written.is_file()
        payload = json.loads(written.read_text(encoding="utf-8"))
        assert payload["schema_version"] == 1
        assert payload["dry_run"] is True
        assert payload["counts"]["jobs_normalized"] == 1

    def test_report_destination_inside_source_rejected(self, tmp_path):
        base = _make_tree(tmp_path)
        result = scan_legacy(_source(base), _mappings(base))
        with pytest.raises(StorageError) as exc:
            write_scan_report(result, base / "outputs" / "scan.json")
        assert exc.value.code == "unsafe_report_destination"
        # nothing was written
        assert not (base / "outputs" / "scan.json").exists()

    def test_report_destination_colliding_with_source_file_rejected(
        self, tmp_path
    ):
        base = _make_tree(tmp_path)
        result = scan_legacy(_source(base), _mappings(base))
        target = base / "outputs" / "jobs.json"
        with pytest.raises(StorageError):
            write_scan_report(result, target)
        # the source file is untouched
        assert json.loads(target.read_text(encoding="utf-8")) == [
            _default_index_entry()
        ]

    def test_render_scan_text_is_human_readable(self, tmp_path):
        base = _make_tree(tmp_path)
        result = scan_legacy(_source(base), _mappings(base))
        text = render_scan_text(result)
        assert "Status: partial" in text
        assert "Jobs: 1 normalized of 1 seen" in text
        assert "conflicting_transcript_authority" in text

    def test_inspect_legacy_returns_dry_run_import_report(self, tmp_path):
        base = _make_tree(tmp_path)
        report = inspect_legacy(_source(base), _mappings(base))
        assert report.dry_run is True
        assert report.schema_version == 1
        assert report.counts["jobs_normalized"] == 1
        assert report.records_status["fixture-job-01"] == "conflict"
        assert report.sources == (_source(base),)


# ---------------------------------------------------------------------------
# CLI


class TestCli:
    def test_main_complete_tree_exits_zero(self, tmp_path, capsys):
        base = tmp_path / "legacy"
        _write_job_dir(
            base,
            txt=None,
            files={"json": "words only", "audio": "audio only"},
        )
        # single machine transcript source and every referenced file exists
        job_dir = base / "outputs" / "Research Demo" / "fixture-job-01"
        payload = json.loads((job_dir / "job.json").read_text(encoding="utf-8"))
        payload["files"]["json"] = "outputs/Research Demo/fixture-job-01/synthetic_thai_words.json"
        payload["files"]["audio"] = "uploads/fixture-job-01_synthetic_thai.wav"
        (job_dir / "job.json").write_text(
            json.dumps(payload, ensure_ascii=False), encoding="utf-8"
        )
        assert main([str(base)]) == 0
        out = capsys.readouterr().out
        payload = json.loads(out)
        assert payload["status"] == "complete"

    def test_main_conflicts_exit_one(self, tmp_path):
        base = _make_tree(tmp_path)  # txt + words -> Q1 conflict
        assert main([str(base), "--text"]) == 1

    def test_main_missing_source_exits_two(self, tmp_path):
        assert main([str(tmp_path / "nope")]) == 2

    def test_main_writes_report_outside_source(self, tmp_path, capsys):
        base = tmp_path / "legacy"
        _write_job_dir(
            base, txt=None, files={"json": "outputs/Research Demo/fixture-job-01/synthetic_thai_words.json", "audio": "uploads/fixture-job-01_synthetic_thai.wav"}
        )
        report_path = tmp_path / "report.json"
        assert main([str(base), "--report", str(report_path)]) == 0
        assert report_path.is_file()
        assert not (base / "report.json").exists()

    def test_main_rejects_report_inside_source(self, tmp_path, capsys):
        base = tmp_path / "legacy"
        _write_job_dir(
            base, txt=None, files={"json": "outputs/Research Demo/fixture-job-01/synthetic_thai_words.json", "audio": "uploads/fixture-job-01_synthetic_thai.wav"}
        )
        assert main([str(base), "--report", str(base / "out.json")]) == 2
        assert not (base / "out.json").exists()
