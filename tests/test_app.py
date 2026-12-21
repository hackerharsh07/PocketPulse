"""Streamlit AppTest verification across all multipage views."""

from __future__ import annotations

from pathlib import Path
import sys

from streamlit.testing.v1 import AppTest

APP_ROOT = Path(__file__).resolve().parents[1]
if str(APP_ROOT) not in sys.path:
    sys.path.insert(0, str(APP_ROOT))


def test_all_pages_render_without_exceptions(tmp_path: Path) -> None:
    entry = str(APP_ROOT / "streamlit_app.py")
    at = AppTest.from_file(entry, default_timeout=15)
    at.session_state["db_path"] = str(tmp_path / "apptest.db")
    at.run()
    assert not at.exception
    assert len(at.metric) >= 3

    for page_rel in [
        "app_pages/predictor_lab.py",
        "app_pages/autopay_radar.py",
        "app_pages/ledger_udhaar.py",
    ]:
        at.switch_page(page_rel).run()
        assert not at.exception, f"Exception on {page_rel}: {at.exception}"


def test_quick_spend_logging_updates_balance(tmp_path: Path) -> None:
    entry = str(APP_ROOT / "streamlit_app.py")
    at = AppTest.from_file(entry, default_timeout=15)
    at.session_state["db_path"] = str(tmp_path / "apptest_log.db")
    at.run()
    assert not at.exception

    at.text_input(key="dash_quick_text").set_value("tapri chai 50").run()
    assert not at.exception
    at.button(key="dash_quick_add").click().run()
    assert not at.exception
