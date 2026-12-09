"""DECLARATION VALIDATION — distinct from ROUTE CHARACTERIZATION.

``docs/sqlite/records.md`` is not prose with illustrative snippets. Its ``python``
blocks are, in document order, the concatenation of one module, and its first
block is that module's header. This test materializes the whole file, resolves
every annotation, and constructs every record, so that

* a required field declared after a defaulted one (``FinalizeSuccess`` used to
  fail this way with ``TypeError: non-default argument follows default
  argument``),
* an annotation naming a type that the document never declares,
* a broken sentinel, or
* a domain error whose constructor does not initialize the attributes it
  declares (``records.md`` §6 used to declare annotation-only attributes, which
  makes ``DomainError(code=..., message=...)`` a ``TypeError``),

fails here instead of being discovered by task 02.

Scope and limits: stdlib only, no application import, no database, no filesystem
writes, no process or route behaviour. It proves the declarations are
*materializable* — nothing about a repository that does not exist yet. Route
characterization lives in ``tests/test_sqlite_contracts.py``; SQLite and
process-lifecycle behaviour is future implementation work (contracts.md §3.7,
§17.1).
"""

from __future__ import annotations

import dataclasses
import re
import sys
import types
import typing
from pathlib import Path

import pytest

RECORDS_MD = Path(__file__).resolve().parents[1] / "docs" / "sqlite" / "records.md"
MODULE_NAME = "records_declaration_validation"

_BLOCK = re.compile(r"^```python\n(.*?)^```", re.M | re.S)

# Declared in records.md §1 and augmented in later rounds; the set is asserted so
# a block cannot silently disappear from the document.
EXPECTED_DECLARATIONS = {
    # §1 enums
    "JobStatus", "RevisionOrigin",
    # §2 inputs and stored records
    "JobDraft", "RunDraft", "RunResult", "Job", "JobSummary",
    "JobEventDraft", "Run", "TranscriptRevision", "SegmentDraft", "Segment",
    "SpeakerDraft", "Speaker", "Group", "DictionaryScope",
    "DictionaryEntryDraft", "DictionaryEntry", "DeletionTicket",
    # §3 artifacts and the three commands
    "ArtifactKind", "ArtifactState", "ArtifactRole", "AttachmentRole",
    "PreparedArtifact", "PreparedExports", "FinalizeSuccess", "FinalizeOutcome",
    "RevisionDraft", "EditRevision", "SelectRevision", "ArtifactAttachment",
    "Artifact",
    # §4 legacy import
    "LegacySource", "RootMappings", "LegacyJobRecord", "LegacyRunRecord",
    "LegacyTranscriptCandidate", "LegacyDictionaryRecord",
    "LegacyArtifactRecord", "LegacyIssue", "ImportReport", "ImportCheckpoint",
    # §5 deletions/cleanup
    "CleanupFailure", "CleanupReport",
    # §6 paging, preconditions, sentinel, worker safety
    "Page", "Cursor", "JobQuery", "SegmentQuery", "RevisionPrecondition",
    "UnsetType", "UNSET", "VersionPrecondition", "WorkerProbe", "WorkerClaim",
    "RecoveryReport", "OperatorConfirmation",
    # §6 typed domain errors, one construction scheme
    "DomainError", "ValidationError", "NotFound", "Conflict", "StorageError",
    "StorageUnavailable",
}

# §6 declares one construction scheme for the whole taxonomy: ``code`` and
# ``message`` are required, every subtype detail is keyword-only with a default,
# and the constructor must set each declared attribute. The mapping is the
# attribute set each type adds beyond ``DomainError``; the test asserts both the
# defaults (constructed with code/message only) and populated details.
ERROR_DETAIL_ATTRIBUTES = {
    "DomainError": (),
    "ValidationError": ("field",),
    "NotFound": ("entity_kind", "entity_id"),
    "Conflict": ("current", "detail"),
    "StorageError": ("root_id", "relative_path"),
    "StorageUnavailable": ("retryable",),
}


def _python_blocks() -> list[str]:
    text = RECORDS_MD.read_text(encoding="utf-8")
    blocks = _BLOCK.findall(text)
    assert blocks, f"{RECORDS_MD} contains no python blocks to validate"
    return blocks


def _materialize() -> types.ModuleType:
    """Execute the document's blocks as one module.

    A real module object is registered in ``sys.modules`` because ``dataclasses``
    looks up ``sys.modules[cls.__module__]`` while processing a class; an ad-hoc
    dict would raise ``AttributeError`` for reasons unrelated to the document.
    """
    source = "\n\n".join(block.rstrip() + "\n" for block in _python_blocks())
    module = types.ModuleType(MODULE_NAME)
    # Register and keep it: ``typing.get_type_hints`` resolves a class's string
    # annotations through ``sys.modules[cls.__module__].__dict__``, so popping the
    # module here would turn every annotation into a spurious NameError.
    sys.modules[MODULE_NAME] = module
    exec(compile(source, f"{RECORDS_MD}#materialized", "exec"), module.__dict__)
    return module


@pytest.fixture(scope="module")
def records() -> types.ModuleType:
    return _materialize()


@pytest.fixture(scope="module")
def dataclasses_in(records) -> dict[str, type]:
    return {
        name: obj
        for name, obj in vars(records).items()
        if isinstance(obj, type) and dataclasses.is_dataclass(obj)
    }


def test_document_states_its_own_declaration_format(records) -> None:
    """The format is declared in-band: the first block is the module header."""
    first = _python_blocks()[0]
    assert "from __future__ import annotations" in first
    assert "from dataclasses import dataclass" in first


def test_all_declarations_are_present(records) -> None:
    missing = sorted(name for name in EXPECTED_DECLARATIONS if not hasattr(records, name))
    assert missing == [], f"declarations missing from records.md: {missing}"


def test_document_materializes_as_a_module(records, dataclasses_in) -> None:
    """Executing the blocks (above) is itself the ordering check: a required field
    after a defaulted one raises at class-creation time."""
    assert len(dataclasses_in) >= 40, sorted(dataclasses_in)


def test_every_declaration_annotation_resolves(records, dataclasses_in) -> None:
    """``from __future__ import annotations`` makes annotations lazy, so a missing
    shared type would otherwise go unnoticed. Force resolution on every record
    **and** on every domain error — the errors are annotated too, and this test
    used to cover only dataclasses while the document claimed "every annotation".
    """
    errored = {name: getattr(records, name) for name in ERROR_DETAIL_ATTRIBUTES}
    targets = dict(dataclasses_in)
    targets.update(errored)

    unresolved: list[str] = []
    for name, cls in sorted(targets.items()):
        try:
            typing.get_type_hints(cls)
        except Exception as exc:  # NameError, TypeError, ...
            unresolved.append(f"{name}: {type(exc).__name__}: {exc}")
    assert unresolved == [], "unresolved annotations:\n" + "\n".join(unresolved)


def test_every_domain_error_constructs_through_the_documented_scheme(records) -> None:
    """One scheme for the taxonomy: ``Type(code, message, **details)``.

    ``code``/``message`` are required (positional or keyword), details are
    keyword-only with the declared defaults, and every attribute the class
    declares is actually set on the instance. Annotation-only declarations —
    the pre-correction shape — fail this test with ``TypeError``.
    """
    problems: list[str] = []
    for name, detail_names in ERROR_DETAIL_ATTRIBUTES.items():
        cls = getattr(records, name)
        try:
            minimal = cls("some_code", "some message")
        except Exception as exc:
            problems.append(f"{name}(code, message): {type(exc).__name__}: {exc}")
            continue

        # Required inputs, in both accepted forms.
        if (minimal.code, minimal.message) != ("some_code", "some message"):
            problems.append(f"{name}: code/message not set from the constructor")
        if cls(code="kw_code", message="kw message").code != "kw_code":
            problems.append(f"{name}: keyword construction disagrees")
        if str(minimal) != "some_code: some message":
            problems.append(f"{name}: str() = {str(minimal)!r}")
        if minimal.args != ("some message",):
            problems.append(f"{name}: Exception.args = {minimal.args!r}")

        # Every declared attribute exists on the instance, including defaults.
        declared = set(typing.get_type_hints(cls))
        missing = sorted(n for n in declared if not hasattr(minimal, n))
        if missing:
            problems.append(f"{name}: declared but unset attributes {missing}")
        unset_by_constructor = sorted(n for n in detail_names if n not in vars(minimal))
        if unset_by_constructor:
            problems.append(
                f"{name}: defaulted details not initialized {unset_by_constructor}"
            )

    assert problems == [], "domain errors that violate the scheme:\n" + "\n".join(problems)


def test_domain_error_details_carry_their_documented_values(records) -> None:
    """The subtype details named in §6.2 are populated, not merely declared."""
    assert records.ValidationError(
        "invalid_field", "bad title", field="title"
    ).field == "title"
    assert records.ValidationError("c", "m").field is None

    missing = records.NotFound("not_found", "no such job", entity_kind="job", entity_id="job_1")
    assert (missing.entity_kind, missing.entity_id) == ("job", "job_1")
    assert records.NotFound("c", "m").entity_kind is None

    stale = records.Conflict("stale_revision", "stale", current="R2")
    assert stale.current == "R2"
    assert records.Conflict("c", "m").current is None
    # ``stale_job`` reports jobs.row_version, an int, not a revision id (§6.2).
    assert records.Conflict("stale_job", "stale", current=7).current == 7
    unconfirmed = records.Conflict("worker_unconfirmed", "unproven", detail=("run1",))
    assert unconfirmed.detail == ("run1",)
    assert records.Conflict("c", "m").detail == ()

    storage = records.StorageError(
        "path_missing", "gone", root_id="root_1", relative_path="jobs/job_1/rev_1/x.srt"
    )
    assert (storage.root_id, storage.relative_path) == (
        "root_1",
        "jobs/job_1/rev_1/x.srt",
    )
    assert records.StorageError("c", "m").relative_path is None

    assert records.StorageUnavailable("busy", "locked", retryable=True).retryable is True
    assert records.StorageUnavailable("c", "m").retryable is False

    # Every error is one taxonomy rooted at DomainError, so the HTTP mapping
    # (400/404/409/500/503 in §6) stays derivable from the type alone.
    for name in ERROR_DETAIL_ATTRIBUTES:
        assert issubclass(getattr(records, name), records.DomainError), name
        assert issubclass(getattr(records, name), Exception), name


def test_domain_error_code_and_message_cannot_be_omitted(records) -> None:
    """Both required inputs are genuinely required — no default `code`, no
    generic fallback error (§6, §6.2: a condition without a code is an incomplete
    contract). Annotation-only declarations fail this too, since they reject every
    argument."""
    problems: list[str] = []
    for name in ERROR_DETAIL_ATTRIBUTES:
        cls = getattr(records, name)
        for description, args, kwargs in (
            ("no arguments", (), {}),
            ("code only", ("only_code",), {}),
            ("message keyword only", (), {"message": "m"}),
            ("code keyword only", (), {"code": "c"}),
        ):
            try:
                cls(*args, **kwargs)
            except TypeError:
                continue
            except Exception as exc:  # wrong failure mode: not a signature error
                problems.append(f"{name} ({description}) raised {type(exc).__name__}: {exc}")
                continue
            problems.append(f"{name} ({description}) was accepted")
    assert problems == [], "domain errors accepting an incomplete construction:\n" + "\n".join(
        problems
    )


def test_domain_error_details_are_keyword_only(records) -> None:
    """Subtype details are declared keyword-only, so a positional detail cannot
    be silently mapped onto the first detail field. ``DomainError`` itself admits
    only ``code``/``message``, so a third positional argument must fail for every
    type in the taxonomy."""
    positional_details = {
        "DomainError": ("extra",),
        "ValidationError": ("title",),
        "NotFound": ("job",),
        "Conflict": ("R2",),
        "StorageError": ("root_1",),
        "StorageUnavailable": (True,),
    }
    assert set(positional_details) == set(ERROR_DETAIL_ATTRIBUTES)

    problems: list[str] = []
    for name, extra in positional_details.items():
        cls = getattr(records, name)
        try:
            cls("some_code", "some message", *extra)
        except TypeError:
            continue
        except Exception as exc:
            problems.append(f"{name}: raised {type(exc).__name__}: {exc}")
            continue
        problems.append(f"{name}: accepted a positional detail {extra!r}")

    # The same values *are* accepted as keywords, which is the documented form.
    assert records.ValidationError("c", "m", field="title").field == "title"
    assert records.Conflict("c", "m", current="R2").current == "R2"
    assert records.StorageUnavailable("c", "m", retryable=True).retryable is True

    assert problems == [], "\n".join(problems)


def test_every_record_is_constructible_from_its_required_fields(dataclasses_in) -> None:
    """Construct each record positionally-with-keywords, supplying only the fields
    that have no default. ``None`` is a placeholder for constructibility, not a
    type claim — type references are checked by the annotation test above."""
    problems: list[str] = []
    for name, cls in sorted(dataclasses_in.items()):
        kwargs = {
            f.name: None
            for f in dataclasses.fields(cls)
            if f.default is dataclasses.MISSING
            and f.default_factory is dataclasses.MISSING
        }
        try:
            cls(**kwargs)
        except Exception as exc:
            problems.append(f"{name}: {type(exc).__name__}: {exc}")
    assert problems == [], "records that cannot be constructed:\n" + "\n".join(problems)


def test_finalize_success_keeps_expected_version_required_and_last_required(
    records,
) -> None:
    """The round-4 finding: ``expected_version`` must be mandatory *and* declared
    before every defaulted field."""
    cls = records.FinalizeSuccess
    fields = dataclasses.fields(cls)
    names = [f.name for f in fields]
    ev = next(f for f in fields if f.name == "expected_version")
    assert ev.default is dataclasses.MISSING
    assert ev.default_factory is dataclasses.MISSING

    first_default = next(
        i
        for i, f in enumerate(fields)
        if f.default is not dataclasses.MISSING
        or f.default_factory is not dataclasses.MISSING
    )
    assert names.index("expected_version") < first_default, names

    # "last required" in the literal sense the name claims: ``expected_version``
    # is the final field that may not be omitted.
    required = [
        f.name
        for f in fields
        if f.default is dataclasses.MISSING and f.default_factory is dataclasses.MISSING
    ]
    assert required[-1] == "expected_version", required

    with pytest.raises(TypeError):
        cls(  # type: ignore[call-arg]
            run_id="r1",
            revision=None,
            prepared_artifacts=(),
            ended_at_us=1,
        )


def test_attachment_roles_are_restricted_to_pointer_owning_authorities(records) -> None:
    """Run audio has no revision pointer, so it must not be attachable."""
    attachment = set(typing.get_args(records.AttachmentRole))
    resolution = set(typing.get_args(records.ArtifactRole))
    assert attachment == {"current_text", "timed"}
    assert "run_audio" in resolution
    assert "run_audio" not in attachment

    hints = typing.get_type_hints(records.ArtifactAttachment)
    assert hints["role"] is records.AttachmentRole


def test_audio_prepared_artifact_uses_none_for_absence(records) -> None:
    prepared = records.PreparedArtifact(
        id="art_1",
        kind="audio_conversion",
        job_id="job_1",
        run_id="run_1",
        revision_id=None,
        root_id="root_1",
        relative_path="jobs/job_1/run_1/audio_conversion-art_1.wav",
        size_bytes=1,
        sha256="0" * 64,
    )
    assert prepared.revision_id is None


def test_document_has_no_empty_string_revision_sentinel() -> None:
    """``None`` expresses absence; an empty revision id would be a value that no
    pointer check could ever satisfy (§3.4c)."""
    text = RECORDS_MD.read_text(encoding="utf-8")
    assert 'revision_id=""' not in text
    assert "revision_id=''" not in text


def test_unset_sentinel_is_a_single_typed_instance(records) -> None:
    unset = records.UNSET
    assert isinstance(unset, records.UnsetType)
    assert unset is records.UNSET


def test_representative_commands_construct(records) -> None:
    """One representative instance per command record, built the way the document
    says they are built."""
    draft = records.RevisionDraft(
        id="rev_1",
        origin="machine",
        run_id="run_1",
        has_timing=True,
        segments=(),
        speakers=(),
    )
    prepared_srt = records.PreparedArtifact(
        id="art_2",
        kind="subtitle_srt",
        job_id="job_1",
        run_id="run_1",
        revision_id="rev_1",
        root_id="root_1",
        relative_path="jobs/job_1/rev_1/subtitle_srt-art_2.srt",
        size_bytes=2,
        sha256="1" * 64,
    )

    finalize = records.FinalizeSuccess(
        run_id="run_1",
        revision=draft,
        prepared_artifacts=(prepared_srt,),
        ended_at_us=20,
        expected_version=3,
        observed_compute_json=None,
    )
    assert finalize.expected_version == 3

    edit = records.EditRevision(
        draft=draft,
        expected_current_revision_id=records.UNSET,
        expected_version=4,
        prepared_artifacts=(),
        select=True,
    )
    assert edit.expected_current_revision_id is records.UNSET

    select = records.SelectRevision(
        revision_id="rev_1",
        expected_current_revision_id="rev_2",
        expected_version=5,
        prepared_artifacts=(prepared_srt,),
    )
    assert select.prepared_artifacts == (prepared_srt,)

    attach = records.ArtifactAttachment(
        revision_id="rev_1",
        role="timed",
        expected_revision_id="rev_1",
        expected_version=6,
        prepared_artifacts=(prepared_srt,),
    )
    assert attach.role == "timed"

    exports = records.PreparedExports(
        public_id="job_1",
        revision_id="rev_1",
        role="timed",
        prepared=(prepared_srt,),
        observed_pointer="rev_1",
        observed_version=6,
    )
    assert exports.observed_version == 6

    assert records.WorkerProbe(claimant_id="c", probe_at_us=1).live_pids == ()
    claim = records.WorkerClaim(
        run_id="run_1", job_id="job_1", worker_pid=4242, claimed_at_us=1
    )
    assert claim.worker_pid == 4242
    report = records.RecoveryReport(
        runs_examined=1,
        runs_interrupted=1,
        runs_queued_closed=0,
        workers_reaped=0,
        unresolved_run_ids=("run_1",),
    )
    assert report.errors == ()
    confirmation = records.OperatorConfirmation(
        run_id="run_1", confirmed_by="operator", confirmed_at_us=2, reason="reaped"
    )
    assert confirmation.run_id == "run_1"
