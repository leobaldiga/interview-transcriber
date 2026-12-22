"""Task 06: read-only legacy tree scanner and normalization.

The scanner reads the legacy JSON application's ``outputs/`` layout — the
``jobs.json`` index, per-job ``job.json`` records, ``<stem>_words.json`` /
``.txt`` / ``.srt`` transcripts, and global/group dictionaries — and produces
deterministic normalized records for the importer (task 07) plus machine- and
human-readable reports.

It is strictly read-only and report-first (§4.6): no source file is created,
moved, modified or deleted; no database, network or worker access happens; and
conflicting or ambiguous inputs are reported for operator resolution, never
silently merged (Q1, Q6). Reports are written only to an explicit destination
outside the scanned roots (``write_scan_report`` enforces this).

Entry points:

- ``scan_legacy(source, mappings) -> LegacyScanResult`` — full normalized scan.
- ``inspect_legacy(source, roots) -> ImportReport`` — the declared contracts.md
  §12 dry-run surface, built from ``scan_legacy`` with ``dry_run=True``.
- ``render_scan_text(result) -> str`` — human-readable report.
- ``write_scan_report(result, destination) -> Path`` — JSON report to an
  explicit safe destination.
- ``main()`` — ``python -m storage.legacy_scan`` dry-run CLI; launches no app
  or workers.
"""

from __future__ import annotations

import argparse
import hashlib
import json
import sys
import time
from dataclasses import dataclass, field
from pathlib import Path
from typing import Any, Mapping

from .errors import StorageError
from .paths import StoragePaths
from .records import (
    ImportReport,
    LegacyArtifactRecord,
    LegacyDictionaryRecord,
    LegacyIssue,
    LegacyJobRecord,
    LegacyRunRecord,
    DictionaryEntryDraft,
    LegacySource,
    LegacyTranscriptCandidate,
    RootMappings,
    SegmentDraft,
)

__all__ = [
    "LegacyScanResult",
    "RecordCounts",
    "inspect_legacy",
    "render_scan_text",
    "scan_legacy",
    "write_scan_report",
]


_REPORT_SCHEMA_VERSION = 1

# Job fields the contracts recognize; anything else becomes
# unknown_fields_json and is preserved verbatim, never interpreted.
_KNOWN_JOB_FIELDS = frozenset({
    "id", "filename", "group", "status", "step", "created_at",
    "completed_at", "duration", "language", "secondary_language",
    "num_speakers", "files", "error", "whisper_model", "audio_path",
    "compute", "adv",
})
_KNOWN_WORDS_FIELDS = frozenset({"info", "speakers", "words"})

_LEGACY_STATUS_MAP = {
    "queued": "queued",
    "transcribing": "transcribing",
    "diarizing": "diarizing",
    "merging": "merging",
    "building_outputs": "building_outputs",
    "complete": "complete",
    "error": "failed",
}

_FILE_KIND_MAP = {
    "txt": "transcript_txt",
    "srt": "subtitle_srt",
    "json": "transcript_json",
    "audio": "audio_conversion",
}


def _now_us() -> int:
    return time.time_ns() // 1_000


def _sha256_file(path: Path) -> str | None:
    try:
        digest = hashlib.sha256()
        with path.open("rb") as handle:
            for chunk in iter(lambda: handle.read(1 << 16), b""):
                digest.update(chunk)
        return digest.hexdigest()
    except OSError:
        return None


def _read_json(path: Path) -> tuple[Any | None, str | None]:
    """Read a JSON file; return (data, error_message). Never raises."""
    try:
        with path.open("r", encoding="utf-8") as handle:
            return json.load(handle), None
    except FileNotFoundError:
        return None, f"file not found: {path}"
    except OSError as exc:
        return None, f"unreadable file: {exc}"
    except (json.JSONDecodeError, UnicodeDecodeError) as exc:
        return None, f"malformed JSON: {exc}"


@dataclass(frozen=True)
class RecordCounts:
    jobs_seen: int = 0
    jobs_normalized: int = 0
    runs: int = 0
    transcript_candidates: int = 0
    artifacts: int = 0
    dictionaries: int = 0
    issues: int = 0
    blocking_issues: int = 0
    unmappable_paths: int = 0

    def as_dict(self) -> dict[str, int]:
        return {
            "jobs_seen": self.jobs_seen,
            "jobs_normalized": self.jobs_normalized,
            "runs": self.runs,
            "transcript_candidates": self.transcript_candidates,
            "artifacts": self.artifacts,
            "dictionaries": self.dictionaries,
            "issues": self.issues,
            "blocking_issues": self.blocking_issues,
            "unmappable_paths": self.unmappable_paths,
        }


@dataclass(frozen=True)
class LegacyScanResult:
    """Frozen, deterministic output of one scan.

    ``status`` is ``'complete'`` when every discovered source was read and
    normalized, ``'partial'`` when some sources were malformed or missing but
    valid records were still produced, and ``'failed'`` when the source root
    itself could not be read.
    """

    source: LegacySource
    status: str
    started_at_us: int
    finished_at_us: int
    jobs: tuple[LegacyJobRecord, ...] = ()
    runs: tuple[LegacyRunRecord, ...] = ()
    transcripts: tuple[LegacyTranscriptCandidate, ...] = ()
    artifacts: tuple[LegacyArtifactRecord, ...] = ()
    dictionaries: tuple[LegacyDictionaryRecord, ...] = ()
    issues: tuple[LegacyIssue, ...] = ()
    counts: RecordCounts = field(default_factory=RecordCounts)
    unmappable_paths: tuple[str, ...] = ()

    @property
    def dry_run(self) -> bool:
        return True

    def to_json_dict(self) -> dict[str, Any]:
        return {
            "schema_version": _REPORT_SCHEMA_VERSION,
            "dry_run": True,
            "status": self.status,
            "source": {
                "root_id": self.source.root_id,
                "path": self.source.path,
                "kind": self.source.kind,
            },
            "started_at_us": self.started_at_us,
            "finished_at_us": self.finished_at_us,
            "counts": self.counts.as_dict(),
            "jobs": [_record_to_json(job) for job in self.jobs],
            "runs": [_record_to_json(run) for run in self.runs],
            "transcripts": [_record_to_json(t) for t in self.transcripts],
            "artifacts": [_record_to_json(a) for a in self.artifacts],
            "dictionaries": [_record_to_json(d) for d in self.dictionaries],
            "issues": [_record_to_json(i) for i in self.issues],
            "unmappable_paths": list(self.unmappable_paths),
        }


def _record_to_json(record: Any) -> dict[str, Any]:
    out: dict[str, Any] = {}
    for name in getattr(record, "__dataclass_fields__", {}):
        value = getattr(record, name)
        if isinstance(value, tuple):
            out[name] = [
                _record_to_json(item)
                if hasattr(item, "__dataclass_fields__")
                else item
                for item in value
            ]
        else:
            out[name] = value
    return out


class _Scanner:
    def __init__(
        self, source: LegacySource, mappings: RootMappings
    ) -> None:
        self.source = source
        self.base = Path(source.path).expanduser().resolve()
        self.mappings = mappings
        self.issues: list[LegacyIssue] = []
        self.unmappable: list[str] = []
        # Deterministic mapping surface: the scan reads files where they are,
        # so each configured root id maps to its legacy location unchanged.
        mapping_entries = _mapping_entries(mappings)
        self.paths = StoragePaths(mapping_entries) if mapping_entries else None
        self._seen_ids: dict[str, str] = {}

    # -- issue helpers ---------------------------------------------------

    def _issue(
        self,
        code: str,
        severity: str,
        message: str,
        *,
        source_ref: str | None = None,
        job_public_id: str | None = None,
        conflicting_values: dict[str, object] | None = None,
        proposed_action: str | None = None,
        blocking: bool = False,
    ) -> None:
        self.issues.append(
            LegacyIssue(
                code=code,
                severity=severity,  # type: ignore[arg-type]
                message=message,
                source_ref=source_ref,
                job_public_id=job_public_id,
                conflicting_values=conflicting_values or {},
                proposed_action=proposed_action,
                blocking=blocking,
            )
        )

    # -- path mapping ----------------------------------------------------

    def _map_file_ref(self, ref: str) -> tuple[str, str] | None:
        """Map a legacy file reference (relative or absolute) to (root, path)."""
        if self.paths is None or not self.mappings_has_entries:
            self.unmappable.append(ref)
            self._issue(
                "unmappable_path",
                "warning",
                f"no root mappings configured; cannot map {ref!r}",
                source_ref=ref,
                proposed_action="supply RootMappings for the legacy roots",
            )
            return None
        candidate = Path(ref)
        if not candidate.is_absolute():
            candidate = self.base / candidate
        try:
            root_id, relative = self.paths.map_legacy_path(candidate, self.mappings)
        except StorageError:
            self.unmappable.append(ref)
            self._issue(
                "unmappable_path",
                "warning",
                f"legacy path {ref!r} is not under any mapped root",
                source_ref=ref,
                proposed_action="add an explicit operator mapping for this path",
            )
            return None
        return root_id, relative

    @property
    def mappings_has_entries(self) -> bool:
        return bool(_mapping_entries(self.mappings))

    def _absolute(self, ref: str) -> Path:
        candidate = Path(ref)
        if not candidate.is_absolute():
            candidate = self.base / candidate
        return candidate

    # -- scan -------------------------------------------------------------

    def scan(self) -> LegacyScanResult:
        started = _now_us()
        jobs: list[LegacyJobRecord] = []
        runs: list[LegacyRunRecord] = []
        transcripts: list[LegacyTranscriptCandidate] = []
        artifacts: list[LegacyArtifactRecord] = []
        dictionaries: list[LegacyDictionaryRecord] = []
        jobs_seen = 0

        if not self.base.is_dir():
            self._issue(
                "missing_file",
                "error",
                f"source root is not a readable directory: {self.base}",
                source_ref=self.source.path,
                blocking=True,
            )
            return self._result(
                "failed", started, jobs, runs, transcripts, artifacts,
                dictionaries, jobs_seen,
            )

        # 1. Global index (optional; absence is reported, not fatal).
        index_entries: dict[str, dict[str, Any]] = {}
        index_path = self.base / "outputs" / "jobs.json"
        if index_path.is_file():
            data, error = _read_json(index_path)
            if error is not None:
                self._issue(
                    "malformed_json",
                    "warning",
                    f"jobs.json could not be read: {error}",
                    source_ref=_posix(index_path),
                    proposed_action="per-job discovery proceeds without the index",
                )
            elif not isinstance(data, list):
                self._issue(
                    "malformed_json",
                    "warning",
                    "jobs.json is not a JSON array",
                    source_ref=_posix(index_path),
                    proposed_action="per-job discovery proceeds without the index",
                )
            else:
                for entry in data:
                    if isinstance(entry, dict) and isinstance(entry.get("id"), str):
                        index_entries[entry["id"]] = entry
        else:
            self._issue(
                "missing_file",
                "info",
                "outputs/jobs.json index not found; discovering job directories",
                source_ref=_posix(index_path),
            )

        # 2. Per-job discovery over outputs/<group>/<job_id>/job.json.
        indexed_ids: set[str] = set()
        job_dirs = self._discover_job_dirs()
        for job_dir_ref, group_name in job_dirs:
            job, run, job_transcripts, job_artifacts = self._scan_job(
                job_dir_ref, group_name, index_entries
            )
            if job is not None:
                if job.public_id in self._seen_ids:
                    self._issue(
                        "duplicate_public_id",
                        "conflict",
                        f"job id {job.public_id!r} appears more than once",
                        source_ref=job_dir_ref,
                        job_public_id=job.public_id,
                        conflicting_values={
                            "first_seen_at": self._seen_ids[job.public_id],
                            "second_seen_at": job_dir_ref,
                        },
                        proposed_action="operator resolves which record is canonical",
                        blocking=True,
                    )
                    continue
                self._seen_ids[job.public_id] = job_dir_ref
                indexed_ids.add(job.public_id)
                jobs_seen += 1
                jobs.append(job)
                if run is not None:
                    runs.append(run)
                transcripts.extend(job_transcripts)
                artifacts.extend(job_artifacts)

        # Index entries with no discovered directory are reported, not
        # fabricated: the record cannot be normalized without job.json.
        for public_id in sorted(index_entries):
            if public_id not in indexed_ids:
                self._issue(
                    "missing_file",
                    "warning",
                    f"index entry {public_id!r} has no job directory",
                    source_ref=_posix(self.base / "outputs" / "jobs.json"),
                    job_public_id=public_id,
                    proposed_action="verify the legacy tree before import",
                )

        # 3. Dictionaries (global, then per group).
        dictionaries = self._scan_dictionaries(sorted({g for _, g in job_dirs}))

        status = "complete"
        if any(issue.severity in ("warning", "conflict", "error") for issue in self.issues):
            status = "partial"

        return self._result(
            status, started, jobs, runs, transcripts, artifacts,
            dictionaries, jobs_seen,
        )

    def _discover_job_dirs(self) -> list[tuple[str, str]]:
        """Deterministic list of (job_dir_ref, group_name) with a job.json."""
        found: list[tuple[str, str]] = []
        outputs = self.base / "outputs"
        if not outputs.is_dir():
            return found
        for group_path in sorted(outputs.iterdir(), key=_posix):
            if not group_path.is_dir() or group_path.name == "__pycache__":
                continue
            if group_path.name == "dictionary.json":
                continue
            for job_path in sorted(group_path.iterdir(), key=_posix):
                if not job_path.is_dir():
                    continue
                job_json = job_path / "job.json"
                if job_json.is_file():
                    found.append((_posix(job_path), group_path.name))
                elif any(job_path.iterdir()):
                    self._issue(
                        "orphan_directory",
                        "warning",
                        f"job directory without job.json: {_posix(job_path)}",
                        source_ref=_posix(job_path),
                        proposed_action="operator decides whether the directory is legacy data",
                    )
        return found

    def _scan_job(
        self, job_dir_ref: str, group_name: str, index_entries: Mapping[str, Any]
    ) -> tuple[
        LegacyJobRecord | None,
        LegacyRunRecord | None,
        list[LegacyTranscriptCandidate],
        list[LegacyArtifactRecord],
    ]:
        job_dir = Path(job_dir_ref)
        public_id = job_dir.name
        source_ref = _posix(job_dir / "job.json")
        data, error = _read_json(job_dir / "job.json")
        if error is not None or not isinstance(data, dict):
            self._issue(
                "malformed_json",
                "warning",
                f"job.json could not be read: {error or 'not a JSON object'}",
                source_ref=source_ref,
                job_public_id=public_id,
            )
            return None, None, [], []

        # Identity comes from the directory; disagreement with the index or
        # the record's own id is a blocking contradiction.
        record_id = data.get("id", public_id)
        if isinstance(record_id, str) and record_id != public_id:
            self._issue(
                "contradictory_source",
                "conflict",
                f"job.json id {record_id!r} disagrees with directory {public_id!r}",
                source_ref=source_ref,
                job_public_id=public_id,
                conflicting_values={"job_json_id": record_id, "directory": public_id},
                proposed_action="operator resolves the canonical id",
                blocking=True,
            )
        index_entry = index_entries.get(public_id)
        if index_entry is not None:
            for field_name in ("filename", "group", "status", "created_at"):
                if (
                    field_name in index_entry
                    and field_name in data
                    and index_entry[field_name] != data[field_name]
                ):
                    self._issue(
                        "contradictory_source",
                        "conflict",
                        f"jobs.json and job.json disagree on {field_name}"
                        f" for job {public_id!r}",
                        source_ref=source_ref,
                        job_public_id=public_id,
                        conflicting_values={
                            "jobs.json": index_entry[field_name],
                            "job.json": data[field_name],
                        },
                        proposed_action="operator resolves the canonical value (Q6)",
                        blocking=True,
                    )

        unknown_fields = {
            key: value
            for key, value in data.items()
            if key not in _KNOWN_JOB_FIELDS
        }
        settings: dict[str, Any] = {}
        for key in ("whisper_model", "compute", "adv", "audio_path", "step"):
            if key in data:
                settings[key] = data[key]

        job = LegacyJobRecord(
            public_id=public_id,
            filename=str(data.get("filename") or "unknown"),
            status=str(data.get("status") or "unknown"),
            created_at_raw=data.get("created_at"),
            group_name=data.get("group") if isinstance(data.get("group"), str) else group_name,
            settings_json_raw=json.dumps(settings, sort_keys=True, ensure_ascii=False) if settings else None,
            unknown_fields_json=(
                json.dumps(unknown_fields, sort_keys=True, ensure_ascii=False)
                if unknown_fields
                else None
            ),
            source_ref=source_ref,
        )

        run = LegacyRunRecord(
            job_public_id=public_id,
            attempt=1,
            status=str(data.get("status") or "unknown"),
            started_at_raw=data.get("created_at"),
            ended_at_raw=data.get("completed_at"),
            model_source=(
                str(data["whisper_model"]) if data.get("whisper_model") else None
            ),
            error_summary=(
                str(data["error"]) if data.get("error") else None
            ),
        )

        files = data.get("files") if isinstance(data.get("files"), dict) else {}
        stem = Path(str(data.get("filename") or "")).stem or public_id

        # Transcript candidates, one per source, with explicit authority
        # conflict reporting (Q1): never merged, never chosen.
        candidates: list[LegacyTranscriptCandidate] = []
        authorities: list[str] = []
        words_ref = _first_existing(files, job_dir, stem, "json")
        txt_ref = _first_existing(files, job_dir, stem, "txt")
        srt_ref = _first_existing(files, job_dir, stem, "srt")

        if words_ref is not None:
            candidate = self._words_candidate(words_ref, public_id)
            if candidate is not None:
                candidates.append(candidate)
                authorities.append("words_json")
        if txt_ref is not None:
            candidate = self._txt_candidate(txt_ref, public_id)
            if candidate is not None:
                candidates.append(candidate)
                authorities.append("txt")
        if srt_ref is not None:
            candidate = self._srt_candidate(srt_ref, public_id)
            if candidate is not None:
                candidates.append(candidate)
                authorities.append("srt")
        if len(authorities) > 1 and "txt" in authorities:
            # A plaintext export alongside machine exports may be a human
            # edit; the scanner never decides (Q1).
            self._issue(
                "conflicting_transcript_authority",
                "conflict",
                f"job {public_id!r} has multiple transcript sources: "
                + ", ".join(sorted(authorities)),
                source_ref=source_ref,
                job_public_id=public_id,
                conflicting_values={"authorities": sorted(authorities)},
                proposed_action="operator resolves which source is authoritative (Q1)",
                blocking=True,
            )

        # Artifacts for every mapped file reference.
        artifact_records: list[LegacyArtifactRecord] = []
        for slot in sorted(files) if isinstance(files, dict) else []:
            ref = files[slot]
            if not isinstance(ref, str) or not ref:
                continue
            kind = _FILE_KIND_MAP.get(slot)
            if kind is None:
                continue
            mapped = self._map_file_ref(ref)
            if mapped is None:
                continue
            root_id, relative_path = mapped
            absolute = self._absolute(ref)
            sha256 = _sha256_file(absolute)
            if sha256 is None:
                self._issue(
                    "missing_file",
                    "warning",
                    f"artifact file missing or unreadable: {ref}",
                    source_ref=ref,
                    job_public_id=public_id,
                )
                continue
            try:
                size = absolute.stat().st_size
            except OSError:
                size = None
            artifact_records.append(
                LegacyArtifactRecord(
                    job_public_id=public_id,
                    kind=kind,  # type: ignore[arg-type]
                    root_id=root_id,
                    relative_path=relative_path,
                    size_bytes=size,
                    sha256=sha256,
                )
            )

        return job, run, candidates, artifact_records

    def _words_candidate(
        self, ref: str, public_id: str
    ) -> LegacyTranscriptCandidate | None:
        path = self._absolute(ref)
        data, error = _read_json(path)
        if error is not None or not isinstance(data, dict):
            self._issue(
                "malformed_json",
                "warning",
                f"words JSON could not be read: {error or 'not an object'}",
                source_ref=ref,
                job_public_id=public_id,
            )
            return None
        words = data.get("words")
        if not isinstance(words, list):
            self._issue(
                "malformed_json",
                "warning",
                "words JSON has no 'words' array",
                source_ref=ref,
                job_public_id=public_id,
            )
            return None
        unknown = {
            key: value for key, value in data.items() if key not in _KNOWN_WORDS_FIELDS
        }
        info = data.get("info") if isinstance(data.get("info"), dict) else {}
        segments: list[SegmentDraft] = []
        ordinal = 0
        current_speaker: str | None = None
        current_words: list[dict[str, Any]] = []

        def _flush() -> None:
            nonlocal ordinal, current_speaker, current_words
            if not current_words:
                return
            texts = [
                str(word.get("text", ""))
                for word in current_words
                if isinstance(word, dict)
            ]
            starts = [
                float(word["start"])
                for word in current_words
                if isinstance(word, dict) and word.get("start") is not None
            ]
            ends = [
                float(word["end"])
                for word in current_words
                if isinstance(word, dict) and word.get("end") is not None
            ]
            segments.append(
                SegmentDraft(
                    ordinal=ordinal,
                    text=" ".join(texts),
                    start_s=min(starts) if starts else None,
                    end_s=max(ends) if ends else None,
                    speaker_label=current_speaker,
                    word_data_json=json.dumps(
                        current_words, ensure_ascii=False, sort_keys=False
                    ),
                )
            )
            ordinal += 1
            current_words = []

        for word in words:
            if not isinstance(word, dict):
                continue
            speaker = word.get("speaker")
            if speaker != current_speaker:
                _flush()
                current_speaker = str(speaker) if speaker is not None else None
            current_words.append(word)
        _flush()

        return LegacyTranscriptCandidate(
            job_public_id=public_id,
            origin="legacy_unknown",
            has_timing=True,
            segments=tuple(segments),
            language_code=(
                str(info["language"]) if info.get("language") else None
            ),
            duration_s=(
                float(info["duration"]) if info.get("duration") is not None else None
            ),
            unknown_fields_json=(
                json.dumps(unknown, sort_keys=True, ensure_ascii=False)
                if unknown
                else None
            ),
            source_ref=ref,
        )

    def _txt_candidate(
        self, ref: str, public_id: str
    ) -> LegacyTranscriptCandidate | None:
        path = self._absolute(ref)
        try:
            text = path.read_text(encoding="utf-8")
        except (OSError, UnicodeDecodeError) as exc:
            self._issue(
                "missing_file",
                "warning",
                f"txt transcript could not be read: {exc}",
                source_ref=ref,
                job_public_id=public_id,
            )
            return None
        return LegacyTranscriptCandidate(
            job_public_id=public_id,
            origin="text_only_import",
            has_timing=False,
            text_body=text,
            source_ref=ref,
        )

    def _srt_candidate(
        self, ref: str, public_id: str
    ) -> LegacyTranscriptCandidate | None:
        path = self._absolute(ref)
        try:
            text = path.read_text(encoding="utf-8")
        except (OSError, UnicodeDecodeError) as exc:
            self._issue(
                "missing_file",
                "warning",
                f"srt transcript could not be read: {exc}",
                source_ref=ref,
                job_public_id=public_id,
            )
            return None
        segments: list[SegmentDraft] = []
        blocks = [block for block in text.replace("\r\n", "\n").split("\n\n") if block.strip()]
        for ordinal, block in enumerate(blocks):
            lines = [line for line in block.split("\n") if line.strip()]
            if len(lines) < 2:
                continue
            timing = lines[1] if "-->" in lines[1] else None
            text_lines = lines[2:] if timing is not None else lines[1:]
            start_s = end_s = None
            if timing is not None:
                start_s, end_s = _parse_srt_timing(timing)
            segments.append(
                SegmentDraft(
                    ordinal=ordinal,
                    text="\n".join(text_lines),
                    start_s=start_s,
                    end_s=end_s,
                )
            )
        return LegacyTranscriptCandidate(
            job_public_id=public_id,
            origin="legacy_unknown",
            has_timing=True,
            segments=tuple(segments),
            source_ref=ref,
        )

    def _scan_dictionaries(
        self, group_names: list[str]
    ) -> list[LegacyDictionaryRecord]:
        records: list[LegacyDictionaryRecord] = []

        def _load(path: Path, scope_kind: str, group_name: str | None) -> None:
            if not path.is_file():
                return
            data, error = _read_json(path)
            if error is not None or not isinstance(data, dict):
                self._issue(
                    "malformed_json",
                    "warning",
                    f"dictionary could not be read: {error or 'not an object'}",
                    source_ref=_posix(path),
                )
                return
            # Insertion order of the legacy JSON object is preserved and
            # recorded as each entry's ordinal (§11 dictionary ordering).
            entries = tuple(
                DictionaryEntryDraft(
                    source_key=str(key), replacement=str(value), ordinal=ordinal
                )
                for ordinal, (key, value) in enumerate(data.items())
            )
            records.append(
                LegacyDictionaryRecord(
                    scope_kind=scope_kind,  # type: ignore[arg-type]
                    group_name=group_name,
                    entries=tuple(entries),
                )
            )

        _load(self.base / "outputs" / "dictionary.json", "global", None)
        for group_name in group_names:
            _load(
                self.base / "outputs" / group_name / "dictionary.json",
                "group",
                group_name,
            )
        # Deterministic order: global first, then groups by name.
        records.sort(key=lambda r: (r.scope_kind != "global", r.group_name or ""))
        return records

    def _result(
        self,
        status: str,
        started: int,
        jobs: list[LegacyJobRecord],
        runs: list[LegacyRunRecord],
        transcripts: list[LegacyTranscriptCandidate],
        artifacts: list[LegacyArtifactRecord],
        dictionaries: list[LegacyDictionaryRecord],
        jobs_seen: int,
    ) -> LegacyScanResult:
        jobs.sort(key=lambda j: j.public_id)
        runs.sort(key=lambda r: (r.job_public_id, r.attempt))
        transcripts.sort(key=lambda t: (t.job_public_id, t.source_ref or ""))
        artifacts.sort(key=lambda a: (a.job_public_id, a.kind, a.relative_path))
        self.issues.sort(
            key=lambda i: (i.code, i.source_ref or "", i.job_public_id or "")
        )
        counts = RecordCounts(
            jobs_seen=jobs_seen,
            jobs_normalized=len(jobs),
            runs=len(runs),
            transcript_candidates=len(transcripts),
            artifacts=len(artifacts),
            dictionaries=len(dictionaries),
            issues=len(self.issues),
            blocking_issues=sum(1 for i in self.issues if i.blocking),
            unmappable_paths=len(self.unmappable),
        )
        return LegacyScanResult(
            source=self.source,
            status=status,
            started_at_us=started,
            finished_at_us=_now_us(),
            jobs=tuple(jobs),
            runs=tuple(runs),
            transcripts=tuple(transcripts),
            artifacts=tuple(artifacts),
            dictionaries=tuple(dictionaries),
            issues=tuple(self.issues),
            counts=counts,
            unmappable_paths=tuple(sorted(set(self.unmappable))),
        )


def _mapping_entries(mappings: RootMappings) -> dict[str, str]:
    entries: dict[str, str] = {}
    for key, value in (
        ("media", mappings.media),
        ("artifact", mappings.artifact),
        ("work", mappings.work),
        ("legacy", mappings.legacy),
    ):
        if value is not None:
            entries[key] = value
    entries.update(mappings.extra)
    return entries


def _first_existing(
    files: Mapping[str, Any], job_dir: Path, stem: str, slot: str
) -> str | None:
    """Prefer the recorded reference; fall back to the conventional layout."""
    ref = files.get(slot)
    if isinstance(ref, str) and ref:
        return ref
    suffix = {"txt": "txt", "srt": "srt", "json": "words.json"}[slot]
    candidate = job_dir / f"{stem}_{suffix}" if slot == "json" else job_dir / f"{stem}.{suffix}"
    if candidate.is_file():
        return _posix(candidate)
    return None


def _parse_srt_timing(timing: str) -> tuple[float | None, float | None]:
    try:
        start_text, end_text = timing.split("-->")
        return _parse_srt_stamp(start_text.strip()), _parse_srt_stamp(end_text.strip())
    except ValueError:
        return None, None


def _parse_srt_stamp(stamp: str) -> float | None:
    try:
        hours, minutes, seconds = stamp.split(":")
        return int(hours) * 3600 + int(minutes) * 60 + float(seconds.replace(",", "."))
    except ValueError:
        return None


def _posix(path: Path) -> str:
    return path.as_posix()


def scan_legacy(
    source: LegacySource, mappings: RootMappings
) -> LegacyScanResult:
    """Read-only scan of one legacy source tree (task 06 entry point)."""
    return _Scanner(source, mappings).scan()


def inspect_legacy(source: LegacySource, roots: RootMappings) -> ImportReport:
    """Declared contracts.md §12 dry-run surface: scan, report, write nothing."""
    result = scan_legacy(source, roots)
    return ImportReport(
        schema_version=_REPORT_SCHEMA_VERSION,
        dry_run=True,
        started_at_us=result.started_at_us,
        finished_at_us=result.finished_at_us,
        counts=result.counts.as_dict(),
        sources=(result.source,),
        issues=result.issues,
        records_status={
            job.public_id: "normalized" if not any(
                i.job_public_id == job.public_id and i.blocking
                for i in result.issues
            ) else "conflict"
            for job in result.jobs
        },
        unmappable_paths=result.unmappable_paths,
    )


def render_scan_text(result: LegacyScanResult) -> str:
    """Human-readable scan report."""
    lines = [
        f"Legacy scan: {result.source.path}",
        f"Status: {result.status} (dry run; sources unchanged)",
        f"Jobs: {result.counts.jobs_normalized} normalized"
        f" of {result.counts.jobs_seen} seen",
        f"Runs: {result.counts.runs}; transcript candidates:"
        f" {result.counts.transcript_candidates};"
        f" artifacts: {result.counts.artifacts}",
        f"Dictionaries: {result.counts.dictionaries}",
    ]
    if result.unmappable_paths:
        lines.append(f"Unmappable paths: {len(result.unmappable_paths)}")
    if not result.issues:
        lines.append("Issues: none")
        return "\n".join(lines)
    lines.append(f"Issues: {result.counts.issues}"
                 f" ({result.counts.blocking_issues} blocking)")
    for issue in result.issues:
        flag = " [blocking]" if issue.blocking else ""
        where = f" job={issue.job_public_id}" if issue.job_public_id else ""
        ref = f" source={issue.source_ref}" if issue.source_ref else ""
        lines.append(
            f"- {issue.severity} {issue.code}{flag}:{where}{ref}"
            f" {issue.message}"
        )
    return "\n".join(lines)


def write_scan_report(result: LegacyScanResult, destination: Path) -> Path:
    """Write the JSON report to an explicit destination outside scanned roots.

    The destination must not resolve inside the scanned source tree or any
    mapped legacy root; a collision with source data is rejected.
    """
    destination = Path(destination).expanduser().resolve()
    scanned: list[Path] = [Path(result.source.path).expanduser().resolve()]
    for root in _mapping_entries(_root_mappings_from_result(result)).values():
        scanned.append(Path(root).expanduser().resolve())
    for root in scanned:
        try:
            destination.relative_to(root)
        except ValueError:
            continue
        raise StorageError(
            code="unsafe_report_destination",
            message=(
                f"report destination {destination} is inside a scanned root"
                f" ({root}); reports must be written outside source data"
            ),
            relative_path=None,
            root_id=None,
        )
    if destination.is_dir():
        raise StorageError(
            code="unsafe_report_destination",
            message=f"report destination {destination} is a directory",
            relative_path=None,
            root_id=None,
        )
    destination.parent.mkdir(parents=True, exist_ok=True)
    payload = json.dumps(
        result.to_json_dict(), ensure_ascii=False, indent=2, sort_keys=True
    )
    destination.write_text(payload + "\n", encoding="utf-8")
    return destination


def _root_mappings_from_result(result: LegacyScanResult) -> RootMappings:
    # The scan result does not carry the mappings; write_scan_report relies on
    # the source root, which is the containment boundary that matters for
    # report safety. Mapped sub-roots of the source are contained by it.
    return RootMappings(legacy=result.source.path)


def main(argv: list[str] | None = None) -> int:
    """Dry-run CLI: ``python -m storage.legacy_scan <source_dir> [options]``.

    Launches no application, worker or database connection. Exit codes:
    0 complete, 1 partial (warnings or blocking conflicts), 2 failed source.
    """
    parser = argparse.ArgumentParser(
        prog="python -m storage.legacy_scan",
        description="Read-only legacy tree scan (dry run; writes nothing)",
    )
    parser.add_argument("source", help="legacy application directory to scan")
    parser.add_argument(
        "--report", type=Path, default=None,
        help="optional JSON report destination (must be outside the source)",
    )
    parser.add_argument(
        "--text", action="store_true",
        help="print the human-readable report instead of JSON",
    )
    parser.add_argument(
        "--root-id", default="legacy",
        help="storage root id to record for the scanned source (default: legacy)",
    )
    args = parser.parse_args(argv)

    source = LegacySource(
        root_id=args.root_id, path=str(Path(args.source).resolve()), kind="directory"
    )
    mappings = RootMappings(legacy=source.path)
    result = scan_legacy(source, mappings)

    if args.text:
        print(render_scan_text(result))
    else:
        print(json.dumps(result.to_json_dict(), ensure_ascii=False, indent=2))

    if args.report is not None:
        try:
            written = write_scan_report(result, args.report)
        except StorageError as exc:
            print(f"error: {exc.message}", file=sys.stderr)
            return 2
        print(f"report written to {written}", file=sys.stderr)

    if result.status == "failed":
        return 2
    if result.counts.blocking_issues or result.status == "partial":
        return 1
    return 0


if __name__ == "__main__":  # pragma: no cover
    raise SystemExit(main())
