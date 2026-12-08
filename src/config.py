"""Typed application configuration using Pydantic Settings and python-dotenv."""

from decimal import Decimal
from typing import Literal

from dotenv import load_dotenv
from pydantic import Field, SecretStr
from pydantic_settings import BaseSettings, SettingsConfigDict


class Settings(BaseSettings):
    """Application settings loaded from environment variables and optional .env file."""

    model_config = SettingsConfigDict(
        env_file=".env",
        env_file_encoding="utf-8",
        extra="ignore",
    )

    # Application
    app_name: str = Field(default="RFP Response Crew")
    app_env: Literal["development", "staging", "production"] = Field(default="development")
    app_debug: bool = Field(default=True)
    app_log_level: Literal["DEBUG", "INFO", "WARNING", "ERROR", "CRITICAL"] = Field(default="INFO")

    # Future-phase integrations (optional at import time; validated when used)
    google_api_key: SecretStr | None = Field(default=None)
    cloudflare_api_token: SecretStr | None = Field(default=None)
    cloudflare_account_id: str | None = Field(default=None)
    enable_cloudflare_fallback: bool = Field(default=False)

    # Database
    database_url: SecretStr | None = Field(default=None)

    # S3-compatible storage
    s3_endpoint_url: str | None = Field(default=None)
    s3_access_key_id: SecretStr | None = Field(default=None)
    s3_secret_access_key: SecretStr | None = Field(default=None)
    s3_bucket_name: str | None = Field(default=None)
    s3_region: str | None = Field(default=None)
    langfuse_public_key: str | None = Field(default=None)
    langfuse_secret_key: SecretStr | None = Field(default=None)
    langfuse_base_url: str | None = Field(default=None)
    langfuse_host: str | None = Field(default=None)
    # Application Security & RBAC
    secret_key: SecretStr | None = Field(default=None)
    admin_users: str = Field(default="")
    evaluator_users: str = Field(default="")
    oidc_role_claim: str = Field(default="roles")
    dev_auth_email: str | None = Field(default=None)
    dev_auth_password: SecretStr | None = Field(default=None)

    # Phase 4: Document processing, chunking, and multilingual embeddings
    embedding_model: str = Field(default="gemini-embedding-001")
    embedding_dimensions: int = Field(default=768, ge=128, le=3072)
    chunk_size_chars: int = Field(default=1200, ge=200, le=8000)
    chunk_overlap_chars: int = Field(default=200, ge=0, le=2000)
    max_upload_size_mb: int = Field(default=50, ge=1, le=250)
    max_run_budget_usd: Decimal = Field(default=Decimal("3.00"), ge=Decimal("0.01"))
    max_run_steps: int = Field(default=40, ge=1, le=200)

    @property
    def is_production(self) -> bool:
        """Return True when running in the production environment."""
        return self.app_env == "production"

    @property
    def effective_langfuse_base_url(self) -> str | None:
        """Return configured Langfuse base URL (LANGFUSE_BASE_URL or LANGFUSE_HOST)."""
        for candidate in (self.langfuse_base_url, self.langfuse_host):
            if candidate and candidate.strip():
                return candidate.strip().rstrip("/")
        return None


def get_settings(*, load_dotenv_file: bool = True) -> Settings:
    """Load and return validated application settings."""
    if load_dotenv_file:
        load_dotenv(override=False)
    return Settings()
