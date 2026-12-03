"""Unit tests for Phase 5 security remediation: auth, prompt injection, ownership, caps, S3/ZIP."""

from __future__ import annotations

from types import SimpleNamespace
from unittest.mock import MagicMock, patch

import pytest

from src.config import Settings
from src.ui import context as ui_context


class _StopCalled(RuntimeError):
    """Sentinel raised by mocked st.stop() to verify fail-closed execution."""


def test_require_production_auth_fails_closed_in_production() -> None:
    """Production and staging modes block unauthenticated or unverified users."""
    for env_name in ("production", "staging"):
        prod_settings = Settings(_env_file=None, app_env=env_name)

        # Case 1: st.user missing / is_logged_in None
        with (
            patch.object(ui_context.st, "user", SimpleNamespace(), create=True),
            patch.object(ui_context.st, "error") as err_mock,
            patch.object(ui_context.st, "stop", side_effect=_StopCalled),
        ):
            with pytest.raises(_StopCalled):
                ui_context.require_production_auth(prod_settings, resource_label="Tender Analysis")
            err_mock.assert_called_once()

        # Case 2: is_logged_in is False
        with (
            patch.object(ui_context.st, "user", SimpleNamespace(is_logged_in=False), create=True),
            patch.object(ui_context.st, "info") as info_mock,
            patch.object(ui_context.st, "stop", side_effect=_StopCalled),
        ):
            with pytest.raises(_StopCalled):
                ui_context.require_production_auth(prod_settings, resource_label="Tender Analysis")
            info_mock.assert_called_once()

        # Case 3: is_logged_in is True -> allowed
        with patch.object(
            ui_context.st,
            "user",
            SimpleNamespace(is_logged_in=True, email="analyst@noorisys.com"),
            create=True,
        ):
            identity = ui_context.require_production_auth(
                prod_settings, resource_label="Tender Analysis"
            )
            assert identity == "analyst@noorisys.com"


def test_require_production_auth_preserves_development_mode() -> None:
    """Development mode allows access when OIDC is not configured (is_logged_in is None)."""
    dev_settings = Settings(_env_file=None, app_env="development")
    with (
        patch.object(ui_context.st, "user", SimpleNamespace(), create=True),
        patch.object(ui_context.st, "stop", side_effect=_StopCalled) as stop_mock,
    ):
        result = ui_context.require_production_auth(dev_settings, resource_label="Tender Analysis")
        assert result is None
        stop_mock.assert_not_called()


def test_zip_bomb_and_s3_size_guards() -> None:
    """ZIP validation rejects oversized/high-ratio archives and S3 enforces size caps."""
    import io
    import zipfile

    from src.services.file_validation import FileValidationError, validate_zip_archive
    from src.storage.models import StorageOperationError
    from src.storage.s3 import S3Storage

    # 1. Excessive entry count (> 2048)
    buf = io.BytesIO()
    with zipfile.ZipFile(buf, "w") as zf:
        for i in range(2050):
            zf.writestr(f"f{i}.txt", "a")
    with pytest.raises(FileValidationError, match="maximum entry count"):
        validate_zip_archive(buf.getvalue(), fmt="xlsx", max_size_mb=50)

    # 2. Suspicious compression ratio (> 100x on >= 1 MB)
    bomb_buf = io.BytesIO()
    with zipfile.ZipFile(bomb_buf, "w", compression=zipfile.ZIP_DEFLATED) as zf:
        zf.writestr("[Content_Types].xml", "<Types/>")
        zf.writestr("xl/big.xml", b"A" * (2 * 1024 * 1024))
    with pytest.raises(FileValidationError, match="compression ratio"):
        validate_zip_archive(bomb_buf.getvalue(), fmt="xlsx", max_size_mb=50)

    # 3. S3 ContentLength pre-check rejects before get_object
    client = MagicMock()
    client.head_object.return_value = {"ContentLength": 100 * 1024 * 1024}
    storage = S3Storage(client=client, bucket_name="test-bucket")
    with pytest.raises(StorageOperationError, match="exceeds maximum allowed size"):
        storage.download_bytes("tenders/1/big.pdf", max_bytes=50 * 1024 * 1024)
    client.get_object.assert_not_called()

    # 4. S3 stream cap rejects even if ContentLength is missing/smaller
    client2 = MagicMock()
    client2.head_object.return_value = {}
    body = MagicMock()
    body.read.return_value = b"x" * 1025
    client2.get_object.return_value = {"Body": body}
    storage2 = S3Storage(client=client2, bucket_name="test-bucket")
    with pytest.raises(StorageOperationError, match="exceeded maximum allowed size"):
        storage2.download_bytes("tenders/1/stream.pdf", max_bytes=1024)


def test_tender_analysis_and_benchmarks_both_enforce_require_production_auth() -> None:
    """Both tender_analysis and benchmarks pages call require_production_auth."""
    import inspect
    from pathlib import Path

    ta_src = Path("src/ui/pages/tender_analysis.py").read_text(encoding="utf-8")
    bm_src = Path("src/ui/pages/benchmarks.py").read_text(encoding="utf-8")
    assert "require_production_auth(" in ta_src
    assert "require_production_auth(" in bm_src
    assert inspect.isfunction(ui_context.require_production_auth)
