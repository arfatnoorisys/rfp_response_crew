"""Unit tests for package imports and application bootstrap."""

from pathlib import Path

from streamlit.testing.v1 import AppTest

import src
from src.config import Settings
from src.main import get_app_status


def test_package_import_and_version() -> None:
    """Canonical src package imports and exposes a version string."""
    assert src.__version__ == "0.1.0"


def test_app_status_bootstrap_without_credentials(default_settings: Settings) -> None:
    """Bootstrap status builds cleanly without external credentials."""
    status = get_app_status(default_settings)

    assert status.app_name == "RFP Response Crew"
    assert status.environment == "development"
    assert status.foundation_ready is True
    assert status.external_credentials_required is False


def test_streamlit_app_renders_without_errors() -> None:
    """Thin Streamlit launcher runs cleanly and displays foundation status."""
    app_path = Path(__file__).resolve().parents[2] / "app.py"
    at = AppTest.from_file(app_path).run()
    assert not at.exception
