"""Unit tests for package imports and application bootstrap."""

from pathlib import Path
from unittest.mock import patch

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


def test_streamlit_app_renders_without_errors(isolated_env: None) -> None:
    """Thin Streamlit launcher runs cleanly without external credentials."""
    app_path = Path(__file__).resolve().parents[2] / "app.py"
    with patch("src.ui.context.is_database_configured", return_value=False):
        at = AppTest.from_file(app_path, default_timeout=10).run()
    assert not at.exception
