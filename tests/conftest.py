"""Shared pytest fixtures for RFP Response Crew."""

import pytest

from src.config import Settings


@pytest.fixture
def isolated_env(monkeypatch: pytest.MonkeyPatch) -> None:
    """Clear application and integration env vars for deterministic config tests."""
    for key in (
        "APP_NAME",
        "APP_ENV",
        "APP_DEBUG",
        "APP_LOG_LEVEL",
        "GOOGLE_API_KEY",
        "CLOUDFLARE_API_TOKEN",
        "CLOUDFLARE_ACCOUNT_ID",
        "DATABASE_URL",
        "S3_ENDPOINT_URL",
        "S3_ACCESS_KEY_ID",
        "S3_SECRET_ACCESS_KEY",
        "S3_BUCKET_NAME",
        "S3_REGION",
        "LANGFUSE_PUBLIC_KEY",
        "LANGFUSE_SECRET_KEY",
        "LANGFUSE_HOST",
        "SECRET_KEY",
        "ADMIN_USERS",
        "EVALUATOR_USERS",
        "OIDC_ROLE_CLAIM",
    ):
        monkeypatch.delenv(key, raising=False)


@pytest.fixture
def default_settings(isolated_env: None) -> Settings:
    """Return Settings with defaults and no .env file side effects."""
    return Settings(_env_file=None)
