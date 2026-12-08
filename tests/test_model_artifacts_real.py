"""Optional real-library check for the cache-first load path.

This is the only test in the suite that touches the real ``faster_whisper`` /
``ctranslate2`` stack. It is skipped unless both are importable *and* an
existing local CTranslate2 model directory is supplied::

    WHISPER_TEST_MODEL_DIR=/path/to/converted-ct2-model python3 -m pytest \
        tests/test_model_artifacts_real.py -q

No weights are downloaded here: pointing the test at a repository id would
tempt a Hub fetch, which is exactly what these code paths exist to avoid.
Because it is normally skipped, it must never be counted as real-library
coverage in the PR description.
"""

import os
from pathlib import Path

import pytest

pytest.importorskip("faster_whisper", reason="real faster-whisper is not installed")
pytest.importorskip("ctranslate2", reason="real ctranslate2 is not installed")

from faster_whisper import WhisperModel  # noqa: E402

from model_artifacts import (  # noqa: E402
    TOKENIZER_FILE,
    construct_whisper_model,
    plan_model_load,
)

MODEL_DIR = os.environ.get("WHISPER_TEST_MODEL_DIR")

pytestmark = pytest.mark.skipif(
    not MODEL_DIR or not Path(MODEL_DIR).is_dir(),
    reason="set WHISPER_TEST_MODEL_DIR to an existing converted CTranslate2 model",
)


def test_real_local_directory_loads_through_the_shared_path(tmp_path):
    """A complete local artifact loads on CPU via construct_whisper_model."""
    snapshot = Path(MODEL_DIR)
    plan = plan_model_load(str(snapshot))
    assert plan.is_local
    # Report the tokenizer prerequisite honestly rather than asserting it.
    has_tokenizer = (snapshot / TOKENIZER_FILE).is_file()
    if not has_tokenizer:
        pytest.skip(
            f"{snapshot} has no {TOKENIZER_FILE}; this artifact needs an online "
            "tokenizer fetch and is not a network-free load"
        )
    assert plan.offline_guaranteed is True

    model = construct_whisper_model(WhisperModel, plan, device="cpu", compute_type="int8")
    assert model is not None
