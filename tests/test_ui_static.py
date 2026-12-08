"""Static UI consistency: every element id app.js looks up exists in index.html.

Catches the classic break where a template rename or refactor orphans a
getElementById call. No browser, no GPU — pure string checks.
"""

import re
from pathlib import Path

BASE = Path(__file__).resolve().parent.parent
APP_JS = (BASE / "static" / "js" / "app.js").read_text(encoding="utf-8")
INDEX_HTML = (BASE / "templates" / "index.html").read_text(encoding="utf-8")


def test_all_getelementby_id_targets_exist_in_index_html():
    ids = set(re.findall(r"getElementById\(\s*['\"]([\w-]+)['\"]\s*\)", APP_JS))
    assert ids, "no getElementById calls found — regex drift?"
    missing = sorted(i for i in ids if f'id="{i}"' not in INDEX_HTML)
    assert not missing, f"app.js references element ids missing from index.html: {missing}"


def test_compute_panel_elements_wired():
    for element_id in (
        "computeTranscriptionDevice",
        "computeDiarizationDevice",
        "computeWhisperPrecision",
        "computeSaveBtn",
        "computeTestBtn",
        "computeTestResult",
        "advTranscriptionDevice",
        "advDiarizationDevice",
    ):
        assert f'id="{element_id}"' in INDEX_HTML, element_id


def test_compute_endpoints_referenced_by_js_exist_in_app():
    for endpoint in (
        "/api/compute/devices",
        "/api/compute/settings",
        "/api/compute/tests",
        "/api/vram",
        "/api/models",
    ):
        assert endpoint in APP_JS, f"app.js no longer references {endpoint}"


def test_model_selector_has_no_hard_coded_options():
    """The catalogue is the only source of model ids.

    A hard-coded <option value="..."> in the model select would silently drift
    from config/models.json and reintroduce the duplicate source of truth.
    """
    select = re.search(
        r'<select[^>]*id="whisperModel".*?</select>', INDEX_HTML, re.S
    )
    assert select, "whisperModel select not found in index.html"
    options = re.findall(r'<option[^>]*value="([^"]*)"', select.group(0))
    assert options in ([], [""]), f"hard-coded model options: {options}"


def test_browser_does_not_guess_the_language_from_the_model_id():
    """The Thai fallback lives in the backend catalogue, not in the browser."""
    assert "/whisper-th" not in APP_JS
    assert "'-th-'" not in APP_JS
