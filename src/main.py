"""Canonical application bootstrap and health status."""

from pydantic import BaseModel

from src import __version__
from src.config import Settings, get_settings


class AppStatus(BaseModel):
    """Minimal operational status for the Phase 1 foundation."""

    app_name: str
    version: str
    environment: str
    debug: bool
    log_level: str
    foundation_ready: bool = True
    external_credentials_required: bool = False


def get_app_status(settings: Settings | None = None) -> AppStatus:
    """Build the current application status from validated settings."""
    active_settings = settings or get_settings()
    return AppStatus(
        app_name=active_settings.app_name,
        version=__version__,
        environment=active_settings.app_env,
        debug=active_settings.app_debug,
        log_level=active_settings.app_log_level,
    )
