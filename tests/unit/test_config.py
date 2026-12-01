"""Unit tests for typed configuration and environment overrides."""

import pytest

from src.config import Settings, get_settings


def test_default_settings_load_without_credentials(default_settings: Settings) -> None:
    """Application starts with valid defaults and no external API credentials."""
    assert default_settings.app_name == "RFP Response Crew"
    assert default_settings.app_env == "development"
    assert default_settings.app_debug is True
    assert default_settings.app_log_level == "INFO"
    assert default_settings.is_production is False
    assert default_settings.google_api_key is None
    assert default_settings.database_url is None


def test_phase2_database_and_storage_env_overrides(
    isolated_env: None,
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    """Phase 2 database and storage settings parse cleanly."""
    monkeypatch.setenv("DATABASE_URL", "postgresql://user:pass@host/db")
    monkeypatch.setenv("S3_BUCKET_NAME", "rfp-bucket")

    settings = Settings(_env_file=None)

    assert settings.database_url is not None
    assert settings.s3_bucket_name == "rfp-bucket"


def test_environment_overrides_work(
    isolated_env: None,
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    """Environment variables override default settings cleanly."""
    monkeypatch.setenv("APP_NAME", "RFP Crew Staging")
    monkeypatch.setenv("APP_ENV", "production")
    monkeypatch.setenv("APP_DEBUG", "false")
    monkeypatch.setenv("APP_LOG_LEVEL", "WARNING")

    settings = Settings(_env_file=None)

    assert settings.app_name == "RFP Crew Staging"
    assert settings.app_env == "production"
    assert settings.app_debug is False
    assert settings.app_log_level == "WARNING"
    assert settings.is_production is True


def test_get_settings_with_dotenv_disabled(isolated_env: None) -> None:
    """get_settings succeeds when dotenv loading is skipped and no credentials exist."""
    settings = get_settings(load_dotenv_file=False)
    assert settings.app_name == "RFP Response Crew"
