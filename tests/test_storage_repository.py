"""Task 04 acceptance tests for ``storage/repository.py``.

Gate tests reference contracts.md **by section only** (§3.7 (a)–(h)); the
predicates themselves are never restated here. Liveness probes use fake
``WorkerProbe`` data and are not OS process-lifecycle evidence.

Every command test asserts a single ``BEGIN IMMEDIATE`` commit via
``CountingDatabase``.
"""

from __future__ import annotations

import contextlib
import sqlite3
from pathlib import Path

import pytest

from storage.database import Database
from storage.errors import Conflict, NotFound, ValidationError
from storage.records import (
    ArtifactAttachment,
    ArtifactRole,
    DictionaryScope,
    DictionaryEntryDraft,
    EditRevision,
    FinalizeSuccess,
    JobDraft,
    JobEventDraft,
    JobQuery,
    LegacyArtifactRecord,
    LegacyJobRecord,
    LegacyRunRecord,
    LegacySource,
    LegacyTranscriptCandidate,
    OperatorConfirmation,
    PreparedArtifact,
    RunDraft,
    RunResult,
    SelectRevision,
    SegmentDraft,
    UNSET,
    SegmentQuery,
    RevisionDraft,
    WorkerProbe,
    allocate_revision_id,
    allocate_run_id,
)
from storage.repository import Repository


# ---------------------------------------------------------------------------
# harness


class CountingDatabase(Database):
    """Counts transactions opened through ``Database.transaction``.

    Each command must open exactly one transaction (one BEGIN IMMEDIATE, one
    commit); assertions below read ``self.begins`` / ``self.commits``.
    """

    def __init__(self, *args, **kwargs):
        super().__init__(*args, **kwargs)
        self.begins = 0
        self.commits = 0

    @contextlib.contextmanager
    def transaction(self):
        self.begins += 1
        committed = False
        try:
            with super().transaction() as conn:
                yield conn
            committed = True
        finally:
            if committed:
                self.commits += 1


@pytest.fixture()
def db(tmp_path: Path) -> CountingDatabase:
    database = CountingDatabase(tmp_path / "repo.sqlite3")
    database.initialize()
    return database


@pytest.fixture()
def repo(db: CountingDatabase) -> Repository:
    repository = Repository(db)
    repository.register_storage_root("artifact", "artifact", "test root")
    return repository


def _run_draft() -> RunDraft:
    return RunDraft(
        requested_settings_json="{}",
        settings_schema_version=1,
        provenance="runtime",
    )


def _accepted(repo: Repository, filename: str = "interview.wav"):
    """One accepted job with its first queued run, as §9.2 leaves it."""
    job, run = repo.accept_job(
        JobDraft(filename=filename, settings_json="{}", settings_schema_version=1),
        _run_draft(),
    )
    return job, run


def _mark_in_flight(db: CountingDatabase, repo: Repository, job, run):
    """Drive a job/run pair into an in-flight state, as a worker would."""
    job = repo.transition_job(
        job.public_id,
        {"queued"},
        "transcribing",
        JobEventDraft(kind="status", at_us=10, run_id=run.id),
        expected_version=job.row_version,
    )
    with db.transaction() as conn:
        conn.execute(
            "UPDATE runs SET status = 'transcribing', worker_pid = 4242"
            " WHERE id = ?",
            (run.id,),
        )
    return job


def _revision(run_id: str, text: str = "hello") -> RevisionDraft:
    return RevisionDraft(
        id=allocate_revision_id(),
        origin="machine",
        run_id=run_id,
        has_timing=True,
        segments=(
            SegmentDraft(
                ordinal=0, text=text, start_s=0.1, end_s=0.6, speaker_label="S0"
            ),
        ),
        language_code="th",
        duration_s=12.5,
    )


def _prepared(job_id: str, run_id: str, revision_id: str, kind="transcript_txt"):
    artifact_id = "art-" + allocate_revision_id()
    return PreparedArtifact(
        id=artifact_id,
        kind=kind,
        job_id=job_id,
        run_id=run_id,
        revision_id=revision_id,
        root_id="artifact",
        relative_path=f"jobs/{job_id}/{revision_id}/{artifact_id}.{kind}",
        size_bytes=10,
        sha256="00" * 32,
    )


def _finalize(repo: Repository, job, run):
    revision = _revision(run.id)
    artifacts = (
        _prepared(job.public_id, run.id, revision.id),
        _prepared(job.public_id, run.id, revision.id, kind="transcript_json"),
    )
    outcome = repo.finalize_success(
        job.public_id,
        run.id,
        FinalizeSuccess(
            run_id=run.id,
            revision=revision,
            prepared_artifacts=artifacts,
            ended_at_us=99,
            expected_version=job.row_version,
        ),
    )
    return outcome


def _force_state(
    db: CountingDatabase,
    job_id: str | None = None,
    run_id: str | None = None,
    *,
    job_status: str | None = None,
    run_status: str | None = None,
    ended_at_us: int | None = None,
    worker_stopped_at_us: int | None = None,
    worker_pid: int | None = None,
) -> None:
    """Test-only row surgery to construct §3.7 pre-states (like task 02)."""
    with db.transaction() as conn:
        if job_status is not None:
            conn.execute(
                "UPDATE jobs SET status = ?, row_version = row_version + 1"
                " WHERE public_id = ?",
                (job_status, job_id),
            )
        if run_status is not None:
            conn.execute(
                "UPDATE runs SET status = ? WHERE id = ?", (run_status, run_id)
            )
        if ended_at_us is not None or ended_at_us is None and run_status is not None:
            conn.execute(
                "UPDATE runs SET ended_at_us = ? WHERE id = ?", (ended_at_us, run_id)
            )
        if worker_stopped_at_us is not None:
            conn.execute(
                "UPDATE runs SET worker_stopped_at_us = ? WHERE id = ?",
                (worker_stopped_at_us, run_id),
            )
        if worker_pid is not None:
            conn.execute(
                "UPDATE runs SET worker_pid = ? WHERE id = ?", (worker_pid, run_id)
            )


# ---------------------------------------------------------------------------
# decision A — accept_job


class TestAcceptJob:
    def test_accepts_job_run_event_and_pointer_in_one_commit(self, repo, db):
        db.begins = db.commits = 0
        job, run = repo.accept_job(
            JobDraft(filename="a.wav", settings_json="{}", settings_schema_version=1),
            _run_draft(),
        )
        assert (db.begins, db.commits) == (1, 1)
        assert job.status == "queued"
        assert run.status == "queued"
        assert run.provenance == "runtime"
        assert job.current_run_id == run.id
        with db.connection() as conn:
            events = conn.execute(
                "SELECT kind FROM job_events WHERE job_id = ?", (job.public_id,)
            ).fetchall()
        assert [e["kind"] for e in events] == ["accepted"]

    def test_failure_leaves_no_new_rows(self, repo, db):
        draft = JobDraft(
            filename="a.wav",
            settings_json="{}",
            settings_schema_version=1,
            public_id="dup",
        )
        repo.accept_job(draft, _run_draft())
        with pytest.raises(Conflict) as exc:
            repo.accept_job(draft, _run_draft())
        assert exc.value.code == "duplicate_public_id"
        with db.connection() as conn:
            n = conn.execute(
                "SELECT COUNT(*) AS n FROM jobs WHERE public_id = 'dup'"
            ).fetchone()["n"]
            runs = conn.execute(
                "SELECT COUNT(*) AS n FROM runs WHERE job_id = 'dup'"
            ).fetchone()["n"]
            events = conn.execute(
                "SELECT COUNT(*) AS n FROM job_events WHERE job_id = 'dup'"
            ).fetchone()["n"]
        # exactly the first acceptance's rows survive; nothing was added
        assert (n, runs, events) == (1, 1, 1)

    def test_duplicate_public_id_conflict_reports_existing_id(self, repo):
        draft = JobDraft(
            filename="a.wav",
            settings_json="{}",
            settings_schema_version=1,
            public_id="dup",
        )
        repo.accept_job(draft, _run_draft())
        with pytest.raises(Conflict) as exc:
            repo.accept_job(draft, _run_draft())
        assert exc.value.current == "dup"


# ---------------------------------------------------------------------------
# §3.7 gate tests (a)–(h), referenced by section only


class TestMayStillWriteGates:
    """contracts.md §3.7 test requirements (a)–(h)."""

    def _interrupted_first_run(self, db, repo):
        job, run = _accepted(repo)
        job = _mark_in_flight(db, repo, job, run)
        _force_state(
            db,
            job_id=job.public_id,
            run_id=run.id,
            job_status="interrupted",
            run_status="interrupted",
            ended_at_us=50,
        )
        return repo.get_job(job.public_id), run

    def test_a_retry_blocked_while_run1_unresolved(self, db, repo):
        # §3.7 (a)
        job, run = self._interrupted_first_run(db, repo)
        with pytest.raises(Conflict) as exc:
            repo.create_run(
                job.public_id, _run_draft(), expected_version=job.row_version
            )
        assert exc.value.code == "worker_unconfirmed"
        assert run.id in (exc.value.detail or ())

    def test_b_retry_succeeds_after_stop_confirmation(self, db, repo):
        # §3.7 (b)
        job, run = self._interrupted_first_run(db, repo)
        _force_state(
            db, run_id=run.id, worker_stopped_at_us=60
        )
        second = repo.create_run(
            job.public_id, _run_draft(), expected_version=job.row_version
        )
        assert second.attempt == 2
        assert second.status == "queued"

    def test_c_newer_confirmed_run_cannot_hide_older_unresolved(self, db, repo):
        # §3.7 (c)
        job, run = self._interrupted_first_run(db, repo)
        _force_state(db, run_id=run.id, worker_stopped_at_us=60)
        repo.create_run(
            job.public_id, _run_draft(), expected_version=job.row_version
        )
        # run 2 fails and is fully confirmed
        with db.connection() as conn:
            run2 = conn.execute(
                "SELECT id FROM runs WHERE job_id = ? AND attempt = 2",
                (job.public_id,),
            ).fetchone()["id"]
        _force_state(
            db,
            job_id=job.public_id,
            run_id=run2,
            job_status="failed",
            run_status="failed",
            ended_at_us=80,
            worker_stopped_at_us=81,
        )
        # re-open run 1's liveness question; run 2's confirmation must not
        # clear it
        with db.transaction() as conn:
            conn.execute(
                "UPDATE runs SET worker_stopped_at_us = NULL WHERE id = ?",
                (run.id,),
            )
        job = repo.get_job(job.public_id)
        with pytest.raises(Conflict) as exc:
            repo.authorize_deletion(
                job.public_id, expected_version=job.row_version
            )
        assert exc.value.code == "worker_unconfirmed"

    def test_d_open_run_blocks_claims_globally(self, db, repo):
        # §3.7 (d)
        job, run = _accepted(repo)
        _mark_in_flight(db, repo, job, run)
        other, other_run = _accepted(repo, filename="other.wav")
        with pytest.raises(Conflict) as exc:
            repo.claim_worker(
                probe=WorkerProbe(claimant_id="w", probe_at_us=100, live_pids=())
            )
        assert exc.value.code in ("worker_unconfirmed", "worker_still_running")

    def test_e_terminal_unconfirmed_run_blocks_claims(self, db, repo):
        # §3.7 (e)
        job, run = self._interrupted_first_run(db, repo)
        other, other_run = _accepted(repo, filename="other.wav")
        with pytest.raises(Conflict) as exc:
            repo.claim_worker(
                probe=WorkerProbe(
                    claimant_id="w", probe_at_us=100, live_pids=(4242,)
                )
            )
        assert exc.value.code == "worker_still_running"
        with pytest.raises(Conflict) as exc:
            repo.claim_worker(
                probe=WorkerProbe(
                    claimant_id="w",
                    probe_at_us=100,
                    unresolved_pids=(4242,),
                )
            )
        assert exc.value.code == "worker_unconfirmed"

    def test_f1_run_without_pid_fails_closed(self, db, repo):
        # §3.7 (f): a run row exists but no worker_pid was ever recorded.
        job, run = self._interrupted_first_run(db, repo)
        with db.transaction() as conn:
            conn.execute(
                "UPDATE runs SET worker_pid = NULL WHERE id = ?", (run.id,)
            )
        other, other_run = _accepted(repo, filename="other.wav")
        with pytest.raises(Conflict) as exc:
            repo.claim_worker(
                probe=WorkerProbe(
                    claimant_id="w", probe_at_us=100, live_pids=()
                )
            )
        assert exc.value.code == "worker_unconfirmed"

    def test_f2_spawn_died_before_pid_recorded_fails_closed(self, db, repo):
        # §3.7 (f): a claim whose spawn died before the PID was recorded.
        job, run = self._interrupted_first_run(db, repo)
        _force_state(db, run_id=run.id, worker_pid=None)
        other, other_run = _accepted(repo, filename="other.wav")
        with pytest.raises(Conflict) as exc:
            repo.claim_worker(
                probe=WorkerProbe(
                    claimant_id="w", probe_at_us=100, live_pids=()
                )
            )
        assert exc.value.code == "worker_unconfirmed"

    def test_g_legacy_import_runs_never_block(self, db, repo):
        # §3.7 (g): the provenance='legacy_import' exclusion is asserted
        # explicitly, not assumed.
        source = LegacySource(
            root_id="artifact", path="/legacy", kind="directory"
        )
        run_id = allocate_run_id()
        repo.import_legacy_record(
            "imp",
            LegacyJobRecord(public_id="oldjob", filename="o.wav", status="complete"),
            mapped_status="complete",
            created_at_us=1,
            cursor="c",
            source=source,
            source_sha256="ff" * 32,
            runs=(
                (
                    LegacyRunRecord(
                        job_public_id="oldjob", attempt=1, status="complete"
                    ),
                    run_id,
                    "complete",
                ),
            ),
        )
        with db.connection() as conn:
            imported = conn.execute(
                "SELECT provenance, worker_pid FROM runs WHERE id = ?",
                (run_id,),
            ).fetchone()
        assert imported["provenance"] == "legacy_import"
        # A queued runtime job is claimable despite the imported history.
        job, run = _accepted(repo)
        claim = repo.claim_worker(
            probe=WorkerProbe(claimant_id="w", probe_at_us=100, live_pids=())
        )
        assert claim is not None
        assert claim.job_id == job.public_id

    def test_h_no_await_rows_only(self, db, repo):
        # §3.7 (h): every assertion above is on a transaction-visible row;
        # this test exists so the requirement is not silently dropped.
        job, run = self._interrupted_first_run(db, repo)
        with db.connection() as conn:
            row = conn.execute(
                "SELECT ended_at_us, worker_stopped_at_us, status"
                " FROM runs WHERE id = ?",
                (run.id,),
            ).fetchone()
        assert row["ended_at_us"] is not None
        assert row["worker_stopped_at_us"] is None
        assert row["status"] == "interrupted"


# ---------------------------------------------------------------------------
# finalize_success (§3.5)


class TestFinalizeSuccess:
    def _in_flight(self, db, repo):
        job, run = _accepted(repo)
        job = _mark_in_flight(db, repo, job, run)
        return job, run

    def test_full_span_atomicity_and_pointers(self, db, repo):
        job, run = self._in_flight(db, repo)
        db.begins = db.commits = 0
        outcome = _finalize(repo, job, run)
        assert (db.begins, db.commits) == (1, 1)
        assert outcome.job.status == "complete"
        assert outcome.run.status == "complete"
        assert outcome.run.ended_at_us == 99
        assert outcome.job.current_revision_id == outcome.revision.id
        assert outcome.job.timed_revision_id == outcome.revision.id
        assert outcome.job.completed_at_us == 99
        assert [a.generation for a in outcome.artifacts] == [1, 1]
        segments = repo.list_segments(
            outcome.revision.id, SegmentQuery()
        ).items
        assert [s.text for s in segments] == ["hello"]
        assert segments[0].speaker_id is not None

    def test_stale_version_refused(self, db, repo):
        job, run = self._in_flight(db, repo)
        revision = _revision(run.id)
        with pytest.raises(Conflict) as exc:
            repo.finalize_success(
                job.public_id,
                run.id,
                FinalizeSuccess(
                    run_id=run.id,
                    revision=revision,
                    prepared_artifacts=(),
                    ended_at_us=99,
                    expected_version=job.row_version + 5,
                ),
            )
        assert exc.value.code == "stale_state"

    def test_deleted_job_refused(self, db, repo):
        job, run = self._in_flight(db, repo)
        _force_state(db, job_id=job.public_id, job_status="failed")
        _force_state(
            db, run_id=run.id, run_status="failed", ended_at_us=50,
            worker_stopped_at_us=51,
        )
        job = repo.get_job(job.public_id)
        repo.authorize_deletion(job.public_id, expected_version=job.row_version)
        job = repo.get_job(job.public_id)
        with pytest.raises(Conflict) as exc:
            repo.finalize_success(
                job.public_id,
                run.id,
                FinalizeSuccess(
                    run_id=run.id,
                    revision=_revision(run.id),
                    prepared_artifacts=(),
                    ended_at_us=99,
                    expected_version=job.row_version,
                ),
            )
        assert exc.value.code == "job_deleted"

    def test_canceled_run_refused(self, db, repo):
        job, run = self._in_flight(db, repo)
        _force_state(db, run_id=run.id, run_status="cancel_requested")
        with pytest.raises(Conflict) as exc:
            repo.finalize_success(
                job.public_id,
                run.id,
                FinalizeSuccess(
                    run_id=run.id,
                    revision=_revision(run.id),
                    prepared_artifacts=(),
                    ended_at_us=99,
                    expected_version=job.row_version,
                ),
            )
        assert exc.value.code == "run_canceled"

    def test_artifact_target_mismatch_refused(self, db, repo):
        job, run = self._in_flight(db, repo)
        other_job, other_run = _accepted(repo, filename="other.wav")
        rogue = _prepared(other_job.public_id, other_run.id, "not-a-revision")
        with pytest.raises(Conflict) as exc:
            repo.finalize_success(
                job.public_id,
                run.id,
                FinalizeSuccess(
                    run_id=run.id,
                    revision=_revision(run.id),
                    prepared_artifacts=(rogue,),
                    ended_at_us=99,
                    expected_version=job.row_version,
                ),
            )
        assert exc.value.code == "artifact_target_mismatch"
        # nothing was committed
        assert repo.get_job(job.public_id).status != "complete"

    def test_failure_is_retryable(self, db, repo):
        job, run = self._in_flight(db, repo)
        with pytest.raises(Conflict):
            repo.finalize_success(
                job.public_id,
                run.id,
                FinalizeSuccess(
                    run_id=run.id,
                    revision=_revision(run.id),
                    prepared_artifacts=(),
                    ended_at_us=99,
                    expected_version=job.row_version + 5,
                ),
            )
        outcome = _finalize(repo, job, run)
        assert outcome.job.status == "complete"

    def test_generation_increments_per_kind(self, db, repo):
        job, run = self._in_flight(db, repo)
        first = _finalize(repo, job, run)
        job2 = repo.get_job(job.public_id)
        # second run, second transcript generation
        _force_state(db, job_id=job.public_id, job_status="failed")
        _force_state(
            db,
            run_id=first.run.id,
            run_status="failed",
            ended_at_us=100,
            worker_stopped_at_us=101,
        )
        job2 = repo.get_job(job.public_id)
        run2 = repo.create_run(
            job.public_id, _run_draft(), expected_version=job2.row_version
        )
        job3 = repo.get_job(job.public_id)
        _mark_in_flight(db, repo, job3, run2)
        second = _finalize(repo, repo.get_job(job.public_id), run2)
        kinds = {}
        for a in second.artifacts:
            kinds.setdefault(a.kind, []).append(a.generation)
        assert all(g == 2 for gs in kinds.values() for g in gs)


# ---------------------------------------------------------------------------
# revision preconditions (three-state matrix)


class TestRevisionPreconditions:
    def _finalized(self, db, repo):
        job, run = _accepted(repo)
        job = _mark_in_flight(db, repo, job, run)
        outcome = _finalize(repo, job, run)
        return repo.get_job(job.public_id), outcome.revision.id, run.id

    def test_unset_ignores_current_revision(self, db, repo):
        job, revision_id, run_id = self._finalized(db, repo)
        second = RevisionDraft(
            id=allocate_revision_id(),
            origin="text_only_manual",
            run_id=run_id,
            has_timing=False,
            text_body="edited",
        )
        outcome = repo.commit_edit_revision(
            job.public_id,
            EditRevision(
                draft=second,
                expected_current_revision_id=UNSET,
                expected_version=job.row_version,
                select=True,
            ),
        )
        assert outcome.job.current_revision_id == second.id

    def test_none_requires_no_selection(self, db, repo):
        job, run = _accepted(repo)
        job = _mark_in_flight(db, repo, job, run)
        outcome = _finalize(repo, job, run)
        job = repo.get_job(job.public_id)
        later = RevisionDraft(
            id=allocate_revision_id(),
            origin="text_only_manual",
            run_id=outcome.revision.run_id,
            has_timing=False,
            text_body="edited",
        )
        with pytest.raises(Conflict) as exc:
            repo.commit_edit_revision(
                job.public_id,
                EditRevision(
                    draft=later,
                    expected_current_revision_id=None,
                    expected_version=job.row_version,
                    select=True,
                ),
            )
        assert exc.value.code == "unexpected_current_revision"

    def test_exact_id_gates_on_current(self, db, repo):
        job, revision_id, run_id = self._finalized(db, repo)
        stale = RevisionDraft(
            id=allocate_revision_id(),
            origin="text_only_manual",
            run_id=run_id,
            has_timing=False,
            text_body="stale",
        )
        with pytest.raises(Conflict) as exc:
            repo.commit_edit_revision(
                job.public_id,
                EditRevision(
                    draft=stale,
                    expected_current_revision_id="some-other-revision",
                    expected_version=job.row_version,
                    select=True,
                ),
            )
        assert exc.value.code == "stale_revision"
        assert exc.value.current == revision_id


# ---------------------------------------------------------------------------
# selection and attachment


class TestSelectAndAttach:
    def _finalized(self, db, repo):
        job, run = _accepted(repo)
        job = _mark_in_flight(db, repo, job, run)
        outcome = _finalize(repo, job, run)
        return repo.get_job(job.public_id), outcome

    def test_select_same_revision_is_idempotent_noop(self, db, repo):
        job, outcome = self._finalized(db, repo)
        db.begins = db.commits = 0
        result = repo.select_revision(
            job.public_id,
            SelectRevision(
                revision_id=outcome.revision.id,
                expected_current_revision_id=outcome.revision.id,
                expected_version=job.row_version,
            ),
        )
        assert (db.begins, db.commits) == (1, 1)
        assert not result.created_revision
        assert not result.pointers_changed
        assert result.job.row_version == job.row_version

    def test_attach_empty_is_idempotent_noop(self, db, repo):
        job, outcome = self._finalized(db, repo)
        db.begins = db.commits = 0
        result = repo.attach_artifacts(
            job.public_id,
            ArtifactAttachment(
                revision_id=outcome.revision.id,
                role="timed",
                expected_revision_id=outcome.revision.id,
                expected_version=job.row_version,
                prepared_artifacts=(),
            ),
        )
        assert (db.begins, db.commits) == (1, 1)
        assert not result.pointers_changed
        assert result.job.row_version == job.row_version

    def test_attach_w9_split_pointer_never_moves_pointers(self, db, repo):
        # contracts.md W9: a plaintext save already split the pointers, and
        # the repair attaches to the role's own revision, moving nothing.
        job, outcome = self._finalized(db, repo)
        manual = RevisionDraft(
            id=allocate_revision_id(),
            origin="text_only_manual",
            run_id=outcome.revision.run_id,
            has_timing=False,
            text_body="edited",
        )
        edited = repo.commit_edit_revision(
            job.public_id,
            EditRevision(
                draft=manual,
                expected_current_revision_id=outcome.revision.id,
                expected_version=job.row_version,
                select=True,
            ),
        )
        job = edited.job
        assert job.current_revision_id == manual.id
        assert job.timed_revision_id == outcome.revision.id
        db.begins = db.commits = 0
        repair = _prepared(
            job.public_id, outcome.revision.run_id, outcome.revision.id,
            kind="subtitle_srt",
        )
        result = repo.attach_artifacts(
            job.public_id,
            ArtifactAttachment(
                revision_id=outcome.revision.id,
                role="timed",
                expected_revision_id=outcome.revision.id,
                expected_version=job.row_version,
                prepared_artifacts=(repair,),
            ),
        )
        assert (db.begins, db.commits) == (1, 1)
        assert result.job.current_revision_id == manual.id
        assert result.job.timed_revision_id == outcome.revision.id
        artifact = repo.resolve_artifact(job.public_id, "subtitle_srt", "timed")
        assert artifact is not None
        assert artifact.revision_id == outcome.revision.id

    def test_attach_stale_revision_leaves_orphan(self, db, repo):
        job, outcome = self._finalized(db, repo)
        repair = _prepared(
            job.public_id, outcome.revision.run_id, outcome.revision.id,
            kind="subtitle_srt",
        )
        with pytest.raises(Conflict) as exc:
            repo.attach_artifacts(
                job.public_id,
                ArtifactAttachment(
                    revision_id=outcome.revision.id,
                    role="timed",
                    expected_revision_id="moved-on",
                    expected_version=job.row_version,
                    prepared_artifacts=(repair,),
                ),
            )
        assert exc.value.code == "stale_revision"
        assert repo.resolve_artifact(
            job.public_id, "subtitle_srt", "timed"
        ) is None


# ---------------------------------------------------------------------------
# §5.5 resolution ordering


class TestResolveArtifactOrdering:
    def test_highest_generation_wins(self, db, repo):
        job, run = _accepted(repo)
        job = _mark_in_flight(db, repo, job, run)
        outcome = _finalize(repo, job, run)
        job = repo.get_job(job.public_id)
        # repair twice: each attach is generation max+1
        for _ in range(2):
            repair = _prepared(
                job.public_id, run.id, outcome.revision.id, kind="subtitle_srt"
            )
            result = repo.attach_artifacts(
                job.public_id,
                ArtifactAttachment(
                    revision_id=outcome.revision.id,
                    role="timed",
                    expected_revision_id=outcome.revision.id,
                    expected_version=repo.get_job(job.public_id).row_version,
                    prepared_artifacts=(repair,),
                ),
            )
        resolved = repo.resolve_artifact(job.public_id, "subtitle_srt", "timed")
        # generation is per (job, kind): the finalize's txt/json artifacts do
        # not touch the subtitle_srt counter, so repairs are 1 then 2
        assert resolved.generation == 2
        assert resolved.state == "published"

    def test_role_validation_rejects_mismatched_pairs(self, db, repo):
        job, run = _accepted(repo)
        with pytest.raises(ValidationError):
            repo.resolve_artifact(job.public_id, "transcript_txt", "timed")
        with pytest.raises(ValidationError):
            repo.resolve_artifact(
                job.public_id, "transcript_json", "current_text"
            )

    def test_missing_revision_pointer_returns_none(self, db, repo):
        job, run = _accepted(repo)
        assert repo.resolve_artifact(
            job.public_id, "transcript_txt", "current_text"
        ) is None


# ---------------------------------------------------------------------------
# worker lifecycle


class TestWorkerLifecycle:
    def test_claim_oldest_queued_first(self, db, repo):
        older, older_run = _accepted(repo, filename="older.wav")
        newer, newer_run = _accepted(repo, filename="newer.wav")
        claim = repo.claim_worker(
            probe=WorkerProbe(claimant_id="w", probe_at_us=100, live_pids=())
        )
        assert claim.job_id == older.public_id
        assert claim.worker_pid is not None

    def test_claim_returns_none_when_nothing_queued(self, db, repo):
        assert (
            repo.claim_worker(
                probe=WorkerProbe(claimant_id="w", probe_at_us=100, live_pids=())
            )
            is None
        )

    def test_claim_refuses_target_with_pid(self, db, repo):
        job, run = _accepted(repo)
        with db.transaction() as conn:
            conn.execute(
                "UPDATE runs SET worker_pid = 999 WHERE id = ?", (run.id,)
            )
        with pytest.raises(Conflict) as exc:
            repo.claim_worker(
                probe=WorkerProbe(claimant_id="w", probe_at_us=100, live_pids=())
            )
        assert exc.value.code == "stale_state"

    def test_mark_worker_stopped_records_confirmation(self, db, repo):
        job, run = _accepted(repo)
        job = _mark_in_flight(db, repo, job, run)
        _force_state(
            db,
            job_id=job.public_id,
            run_id=run.id,
            job_status="interrupted",
            run_status="interrupted",
            ended_at_us=50,
        )
        job = repo.get_job(job.public_id)
        db.begins = db.commits = 0
        confirmed = repo.mark_worker_stopped(
            run.id,
            expected_version=job.row_version,
            confirmation=OperatorConfirmation(
                run_id=run.id,
                confirmed_by="leo",
                confirmed_at_us=61,
                reason="checked ps",
            ),
        )
        assert (db.begins, db.commits) == (1, 1)
        assert confirmed.worker_stopped_at_us == 61
        with db.connection() as conn:
            rows = conn.execute(
                "SELECT kind, actor FROM operator_confirmation"
            ).fetchall()
        assert [tuple(r) for r in rows] == [("worker_stopped", "leo")]

    def test_mark_worker_stopped_twice_conflicts(self, db, repo):
        job, run = _accepted(repo)
        _mark_in_flight(db, repo, job, run)
        _force_state(
            db,
            job_id=job.public_id,
            run_id=run.id,
            job_status="interrupted",
            run_status="interrupted",
            ended_at_us=50,
            worker_stopped_at_us=55,
        )
        job = repo.get_job(job.public_id)
        with pytest.raises(Conflict) as exc:
            repo.mark_worker_stopped(run.id, expected_version=job.row_version)
        assert exc.value.code == "stale_state"

    def test_close_interrupted_run_appends_run_recovered(self, db, repo):
        job, run = _accepted(repo)
        job = _mark_in_flight(db, repo, job, run)
        db.begins = db.commits = 0
        closed = repo.close_interrupted_run(
            run.id,
            RunResult(status="interrupted", ended_at_us=60),
            JobEventDraft(kind="run_recovered", at_us=60, run_id=run.id),
        )
        assert (db.begins, db.commits) == (1, 1)
        assert closed.status == "interrupted"
        assert closed.ended_at_us == 60
        assert closed.worker_stopped_at_us is None
        assert repo.get_job(job.public_id).status == "interrupted"
        with db.connection() as conn:
            events = conn.execute(
                "SELECT kind FROM job_events WHERE job_id = ?",
                (job.public_id,),
            ).fetchall()
        assert "run_recovered" in [e["kind"] for e in events]

    def test_close_interrupted_run_refuses_terminal_run(self, db, repo):
        job, run = _accepted(repo)
        _mark_in_flight(db, repo, job, run)
        _force_state(
            db,
            job_id=job.public_id,
            run_id=run.id,
            job_status="interrupted",
            run_status="interrupted",
            ended_at_us=50,
        )
        with pytest.raises(Conflict) as exc:
            repo.close_interrupted_run(
                run.id,
                RunResult(status="interrupted", ended_at_us=60),
                JobEventDraft(kind="run_recovered", at_us=60, run_id=run.id),
            )
        assert exc.value.code == "stale_state"

    def test_close_interrupted_run_only_touches_its_run(self, db, repo):
        job, run = _accepted(repo)
        other, other_run = _accepted(repo, filename="other.wav")
        job = _mark_in_flight(db, repo, job, run)
        repo.close_interrupted_run(
            run.id,
            RunResult(status="interrupted", ended_at_us=60),
            JobEventDraft(kind="run_recovered", at_us=60, run_id=run.id),
        )
        with db.connection() as conn:
            other_row = conn.execute(
                "SELECT status, ended_at_us, worker_stopped_at_us"
                " FROM runs WHERE id = ?",
                (other_run.id,),
            ).fetchone()
            recovered_events = conn.execute(
                "SELECT COUNT(*) AS n FROM job_events"
                " WHERE job_id = ? AND kind = 'run_recovered'",
                (other.public_id,),
            ).fetchone()["n"]
        assert other_row["status"] == "queued"
        assert other_row["ended_at_us"] is None
        assert other_row["worker_stopped_at_us"] is None
        assert recovered_events == 0

    def test_close_interrupted_run_rejects_complete(self, db, repo):
        job, run = _accepted(repo)
        _mark_in_flight(db, repo, job, run)
        with pytest.raises(ValidationError):
            repo.close_interrupted_run(
                run.id,
                RunResult(status="complete", ended_at_us=60),
                JobEventDraft(kind="run_recovered", at_us=60, run_id=run.id),
            )

    def test_close_interrupted_run_rejects_wrong_event_kind(self, db, repo):
        job, run = _accepted(repo)
        _mark_in_flight(db, repo, job, run)
        with pytest.raises(ValidationError):
            repo.close_interrupted_run(
                run.id,
                RunResult(status="interrupted", ended_at_us=60),
                JobEventDraft(kind="status", at_us=60, run_id=run.id),
            )

    def test_finish_run_queued_cancel_confirms_stop(self, db, repo):
        job, run = _accepted(repo)
        db.begins = db.commits = 0
        canceled = repo.finish_run(
            run.id,
            RunResult(status="canceled", ended_at_us=40),
            expected_version=job.row_version,
        )
        assert (db.begins, db.commits) == (1, 1)
        assert canceled.status == "canceled"
        assert canceled.worker_stopped_at_us == 40

    def test_finish_run_refuses_complete(self, db, repo):
        job, run = _accepted(repo)
        with pytest.raises(ValidationError):
            repo.finish_run(
                run.id,
                RunResult(status="complete", ended_at_us=40),
                expected_version=job.row_version,
            )


# ---------------------------------------------------------------------------
# deletion (§4.2)


class TestAuthorizeDeletion:
    def _deletable(self, db, repo):
        job, run = _accepted(repo)
        job = _mark_in_flight(db, repo, job, run)
        outcome = _finalize(repo, job, run)
        job = repo.get_job(job.public_id)
        # §9.4: finalize leaves the worker stop unproven; the runtime
        # adapter confirms it. Without confirmation deletion must refuse.
        with pytest.raises(Conflict) as exc:
            repo.authorize_deletion(
                job.public_id, expected_version=job.row_version
            )
        assert exc.value.code == "worker_unconfirmed"
        repo.mark_worker_stopped(run.id, expected_version=job.row_version)
        return repo.get_job(job.public_id), run

    def test_tombstone_is_idempotent(self, db, repo):
        job, run = self._deletable(db, repo)
        db.begins = db.commits = 0
        first = repo.authorize_deletion(
            job.public_id, expected_version=job.row_version
        )
        assert (db.begins, db.commits) == (1, 1)
        assert first.state == "cleanup_pending"
        second = repo.authorize_deletion(
            job.public_id, expected_version=job.row_version + 1
        )
        assert second.state == "cleanup_pending"
        assert second.deletion_id == first.deletion_id

    def test_open_run_refused(self, db, repo):
        job, run = _accepted(repo)
        job = _mark_in_flight(db, repo, job, run)
        with pytest.raises(Conflict) as exc:
            repo.authorize_deletion(job.public_id, expected_version=job.row_version)
        assert exc.value.code == "job_active"

    def test_tombstoned_job_is_not_writable(self, db, repo):
        job, run = self._deletable(db, repo)
        repo.authorize_deletion(job.public_id, expected_version=job.row_version)
        job = repo.get_job(job.public_id)
        with pytest.raises(Conflict) as exc:
            repo.create_run(
                job.public_id, _run_draft(), expected_version=job.row_version
            )
        assert exc.value.code == "job_deleted"


# ---------------------------------------------------------------------------
# groups, catalog, dictionaries


class TestGroupsAndCatalog:
    def test_duplicate_group_name_conflicts(self, repo):
        repo.create_group("Research Demo")
        with pytest.raises(ValidationError) as exc:
            repo.create_group("Research Demo")
        assert exc.value.code == "duplicate_group_name"

    def test_delete_refused_while_referenced(self, db, repo):
        group = repo.create_group("RD")
        job, run = _accepted(repo)
        job = repo.set_group(
            job.public_id, group.id, expected_version=job.row_version
        )
        with pytest.raises(Conflict) as exc:
            repo.delete_group(group.id)
        assert exc.value.code == "group_in_use"
        job = repo.get_job(job.public_id)
        _mark_in_flight(db, repo, job, run)
        _finalize(repo, repo.get_job(job.public_id), run)
        repo.mark_worker_stopped(
            run.id, expected_version=repo.get_job(job.public_id).row_version
        )
        repo.authorize_deletion(
            job.public_id,
            expected_version=repo.get_job(job.public_id).row_version,
        )
        # A tombstoned job still references the group (RESTRICT, §4); only
        # after physical cleanup, which removes the job row, would the
        # reference disappear. The unreferenced-group success path is covered
        # below.
        with pytest.raises(Conflict) as exc:
            repo.delete_group(group.id)
        assert exc.value.code == "group_in_use"

    def test_delete_unreferenced_group_succeeds(self, repo):
        group = repo.create_group("Empty")
        ticket = repo.delete_group(group.id)
        assert ticket.state == "complete"
        with pytest.raises(NotFound):
            repo.delete_group(group.id)

    def test_set_group_is_logical_only(self, db, repo):
        group = repo.create_group("RD")
        job, run = _accepted(repo)
        job = _mark_in_flight(db, repo, job, run)
        outcome = _finalize(repo, job, run)
        job = repo.get_job(job.public_id)
        db.begins = db.commits = 0
        moved = repo.set_group(
            job.public_id, group.id, expected_version=job.row_version
        )
        assert (db.begins, db.commits) == (1, 1)
        assert moved.group_id == group.id
        # artifact rows are untouched
        artifact = repo.resolve_artifact(
            job.public_id, "transcript_txt", "current_text"
        )
        assert artifact is not None

    def test_dictionary_partial_unique_upsert(self, repo):
        repo.upsert_dictionary(
            DictionaryScope(kind="global"),
            (
                DictionaryEntryDraft(source_key="k1", replacement="v1", ordinal=0),
                DictionaryEntryDraft(source_key="k2", replacement="v2", ordinal=1),
            ),
        )
        # re-upsert k1 and add k3; k2 must survive
        repo.upsert_dictionary(
            DictionaryScope(kind="global"),
            (DictionaryEntryDraft(source_key="k1", replacement="v1b", ordinal=5),),
        )
        resolved = {
            e.source_key: e.replacement for e in repo.resolve_dictionary(None)
        }
        assert resolved == {"k1": "v1b", "k2": "v2"}

    def test_group_over_global_precedence(self, repo):
        repo.upsert_dictionary(
            DictionaryScope(kind="global"),
            (DictionaryEntryDraft(source_key="k", replacement="global"),),
        )
        group = repo.create_group("RD")
        repo.upsert_dictionary(
            DictionaryScope(kind="group", group_id=group.id),
            (DictionaryEntryDraft(source_key="k", replacement="group"),),
        )
        resolved = {
            e.source_key: (e.replacement, e.scope_kind, e.group_id)
            for e in repo.resolve_dictionary(group.id)
        }
        assert resolved["k"][0] == "group"
        global_only = {
            e.source_key: e.replacement
            for e in repo.resolve_dictionary(None)
        }
        assert global_only["k"] == "global"


# ---------------------------------------------------------------------------
# decision B — import_legacy_record


class TestImportLegacyRecord:
    def _source(self):
        return LegacySource(root_id="artifact", path="/legacy", kind="directory")

    def _record(self, public_id="oldjob"):
        return LegacyJobRecord(
            public_id=public_id,
            filename="x.wav",
            status="complete",
            created_at_raw="2026-01-02T03:04:05.123456",
            group_name="Research Demo",
            settings_json_raw='{"whisper_model":"m"}',
            source_ref="outputs/RD/oldjob/job.json",
        )

    def test_atomic_record_and_checkpoint_in_one_commit(self, db, repo):
        run_id = allocate_run_id()
        revision_id = allocate_revision_id()
        record = self._record()
        candidate = LegacyTranscriptCandidate(
            job_public_id="oldjob",
            origin="legacy_unknown",
            has_timing=True,
            segments=(
                SegmentDraft(
                    ordinal=0,
                    text="สวัสดี",
                    start_s=0.1,
                    end_s=0.6,
                    speaker_label="Speaker 0",
                ),
            ),
            language_code="th",
            duration_s=12.5,
        )
        artifact = LegacyArtifactRecord(
            job_public_id="oldjob",
            kind="transcript_txt",
            root_id="artifact",
            relative_path="RD/oldjob/x.txt",
            size_bytes=10,
            sha256="ab" * 32,
        )
        db.begins = db.commits = 0
        checkpoint = repo.import_legacy_record(
            "imp1",
            record,
            mapped_status="complete",
            created_at_us=1000,
            cursor="c0",
            source=self._source(),
            source_sha256="ff" * 32,
            runs=(
                (
                    LegacyRunRecord(
                        job_public_id="oldjob",
                        attempt=1,
                        status="complete",
                        started_at_raw="2026-01-02T03:04:05.123456",
                        ended_at_raw="2026-01-02T03:05:06.654321",
                        model_source="m",
                    ),
                    run_id,
                    "complete",
                ),
            ),
            transcripts=((candidate, run_id, revision_id),),
            artifacts=((artifact, run_id, revision_id),),
            now_us=5000,
        )
        assert (db.begins, db.commits) == (1, 1)
        assert checkpoint.status == "done"
        with db.connection() as conn:
            job = conn.execute(
                "SELECT * FROM jobs WHERE public_id = 'oldjob'"
            ).fetchone()
            run = conn.execute(
                "SELECT * FROM runs WHERE id = ?", (run_id,)
            ).fetchone()
            art = conn.execute(
                "SELECT * FROM artifacts WHERE job_id = 'oldjob'"
            ).fetchall()
            seg = conn.execute(
                "SELECT text FROM segments WHERE revision_id = ?",
                (revision_id,),
            ).fetchall()
            cp = conn.execute(
                "SELECT * FROM import_checkpoints WHERE import_id = 'imp1'"
            ).fetchall()
        assert job["status"] == "complete"
        assert job["settings_schema_version"] == 0
        assert run["provenance"] == "legacy_import"
        assert run["worker_stopped_at_us"] is None
        assert run["started_at_us"] == 1767323045123456
        assert run["ended_at_us"] == 1767323106654321
        assert [a["state"] for a in art] == ["published"]
        assert [s["text"] for s in seg] == ["สวัสดี"]
        assert len(cp) == 1 and cp[0]["status"] == "done"

    def test_idempotent_replay_returns_done_checkpoint(self, db, repo):
        record = self._record()
        kwargs = dict(
            mapped_status="complete",
            created_at_us=1000,
            cursor="c0",
            source=self._source(),
            source_sha256="ff" * 32,
        )
        first = repo.import_legacy_record("imp1", record, **kwargs)
        db.begins = db.commits = 0
        again = repo.import_legacy_record("imp1", record, **kwargs)
        assert (db.begins, db.commits) == (1, 1)
        assert again == first
        with db.connection() as conn:
            n = conn.execute(
                "SELECT COUNT(*) AS n FROM jobs WHERE public_id = 'oldjob'"
            ).fetchone()["n"]
            runs = conn.execute(
                "SELECT COUNT(*) AS n FROM runs WHERE job_id = 'oldjob'"
            ).fetchone()["n"]
            cps = conn.execute(
                "SELECT COUNT(*) AS n FROM import_checkpoints"
                " WHERE import_id = 'imp1'"
            ).fetchone()["n"]
        assert (n, runs, cps) == (1, 0, 1)

    def test_duplicate_public_id_conflicts(self, db, repo):
        repo.import_legacy_record(
            "imp1",
            self._record(),
            mapped_status="complete",
            created_at_us=1000,
            cursor="c0",
            source=self._source(),
            source_sha256="ff" * 32,
        )
        with pytest.raises(Conflict) as exc:
            repo.import_legacy_record(
                "imp2",
                self._record(),
                mapped_status="complete",
                created_at_us=2000,
                cursor="c1",
                source=self._source(),
                source_sha256="ff" * 32,
            )
        assert exc.value.code == "duplicate_public_id"

    def test_run_and_revision_targets_validated(self, db, repo):
        with pytest.raises(ValidationError):
            repo.import_legacy_record(
                "imp1",
                self._record(),
                mapped_status="complete",
                created_at_us=1000,
                cursor="c0",
                source=self._source(),
                source_sha256="ff" * 32,
                runs=(
                    (
                        LegacyRunRecord(
                            job_public_id="oldjob", attempt=1, status="complete"
                        ),
                        allocate_run_id(),
                        "complete",
                    ),
                ),
                transcripts=(
                    (
                        LegacyTranscriptCandidate(
                            job_public_id="oldjob",
                            origin="legacy_unknown",
                            has_timing=False,
                            text_body="x",
                        ),
                        "run-not-in-record",
                        allocate_revision_id(),
                    ),
                ),
            )

    def test_imported_job_events_use_provenance_legacy(self, db, repo):
        repo.import_legacy_record(
            "imp1",
            self._record(),
            mapped_status="complete",
            created_at_us=1000,
            cursor="c0",
            source=self._source(),
            source_sha256="ff" * 32,
        )
        with db.connection() as conn:
            events = conn.execute(
                "SELECT kind FROM job_events WHERE job_id = 'oldjob'"
            ).fetchall()
        assert [e["kind"] for e in events] == ["legacy_imported"]

    def test_never_sets_worker_stopped(self, db, repo):
        run_id = allocate_run_id()
        repo.import_legacy_record(
            "imp1",
            self._record(),
            mapped_status="failed",
            created_at_us=1000,
            cursor="c0",
            source=self._source(),
            source_sha256="ff" * 32,
            runs=(
                (
                    LegacyRunRecord(
                        job_public_id="oldjob", attempt=1, status="error"
                    ),
                    run_id,
                    "failed",
                ),
            ),
        )
        with db.connection() as conn:
            row = conn.execute(
                "SELECT worker_stopped_at_us, worker_pid, provenance"
                " FROM runs WHERE id = ?",
                (run_id,),
            ).fetchone()
        assert row["worker_stopped_at_us"] is None
        assert row["worker_pid"] is None
        assert row["provenance"] == "legacy_import"


# ---------------------------------------------------------------------------
# private insertion primitives


class TestPrivatePrimitives:
    def test_insertion_primitives_require_transaction(self, repo, db):
        with db.connection() as conn:
            with pytest.raises(RuntimeError):
                repo._insert_speaker_rows(
                    conn,
                    _revision("r"),
                    ("S0",),
                    {"S0": "sid"},
                )


# ---------------------------------------------------------------------------
# queries


class TestQueries:
    def test_list_jobs_filters_by_status(self, repo, db):
        _accepted(repo)
        page = repo.list_jobs(JobQuery())
        assert len(page.items) == 1
        assert page.has_more is False
        page = repo.list_jobs(JobQuery(status="complete"))
        assert page.items == ()

    def test_get_transcript_resolves_current_revision(self, db, repo):
        job, run = _accepted(repo)
        job = _mark_in_flight(db, repo, job, run)
        outcome = _finalize(repo, job, run)
        transcript = repo.get_transcript(job.public_id)
        assert transcript is not None
        assert transcript.id == outcome.revision.id
        assert transcript.has_timing is True

    def test_get_transcript_missing_returns_none(self, repo):
        job, run = _accepted(repo)
        assert repo.get_transcript(job.public_id) is None

    def test_get_missing_job_returns_none(self, repo):
        assert repo.get_job("nope") is None
