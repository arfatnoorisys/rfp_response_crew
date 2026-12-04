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
    assert "require_role_auth(" in bm_src
    assert inspect.isfunction(ui_context.require_production_auth)
    assert inspect.isfunction(ui_context.require_role_auth)


def test_rbac_role_enforcement_and_fail_closed_production(isolated_env: None) -> None:
    """Admin, evaluator, user, and anonymous actors are enforced at service layer."""
    from datetime import date
    from decimal import Decimal
    from uuid import uuid4

    from src.schemas.knowledge import (
        EstimationTemplateCreate,
        EstimationTemplateItem,
        ProposalTemplateCreate,
        RateCardCreate,
        RateCardEntry,
    )
    from src.services.auth_service import (
        ADMIN_ROLES,
        AuthorizationError,
        require_role,
    )
    from src.services.benchmark_service import get_answer_key_for_tender
    from src.services.business_config import (
        create_estimation_template,
        create_proposal_template,
        create_rate_card,
    )

    prod_no_roles = Settings(_env_file=None, app_env="production")
    with pytest.raises(AuthorizationError, match="Authentication is required"):
        require_role(None, allowed_roles=ADMIN_ROLES, settings=prod_no_roles)
    with pytest.raises(AuthorizationError, match="Role configuration is missing"):
        require_role("user@noorisys.com", allowed_roles=ADMIN_ROLES, settings=prod_no_roles)

    prod_cfg = Settings(
        _env_file=None,
        app_env="production",
        admin_users="admin@noorisys.com",
        evaluator_users="eval@noorisys.com",
    )
    session = MagicMock()
    session.scalar.return_value = 0

    rc_payload = RateCardCreate(
        effective_date=date(2026, 1, 1),
        entries=[RateCardEntry(role="Developer", hourly_rate_usd=Decimal("50"))],
    )
    est_payload = EstimationTemplateCreate(
        name="Standard",
        contingency_pct=Decimal("10"),
        items=[
            EstimationTemplateItem(module="Core", role="Developer", estimated_hours=Decimal("10"))
        ],
    )
    prop_payload = ProposalTemplateCreate(name="Standard Proposal", sections=["executive_summary"])

    # Ordinary user & evaluator cannot manage rate cards or templates
    for bad_actor in ("user@noorisys.com", "eval@noorisys.com"):
        with pytest.raises(AuthorizationError):
            create_rate_card(session, rc_payload, actor=bad_actor, settings=prod_cfg)
        with pytest.raises(AuthorizationError):
            create_estimation_template(session, est_payload, actor=bad_actor, settings=prod_cfg)
        with pytest.raises(AuthorizationError):
            create_proposal_template(session, prop_payload, actor=bad_actor, settings=prod_cfg)

    # Ordinary user cannot access benchmarks; evaluator can
    with pytest.raises(AuthorizationError):
        get_answer_key_for_tender(session, uuid4(), actor="user@noorisys.com", settings=prod_cfg)
    get_answer_key_for_tender(session, uuid4(), actor="eval@noorisys.com", settings=prod_cfg)

    # Admin can manage rate cards and templates
    create_rate_card(session, rc_payload, actor="admin@noorisys.com", settings=prod_cfg)
    create_estimation_template(session, est_payload, actor="admin@noorisys.com", settings=prod_cfg)
    create_proposal_template(session, prop_payload, actor="admin@noorisys.com", settings=prod_cfg)


def test_ownership_tenant_isolation_and_unowned_export_rejection() -> None:
    """Users cannot access other users' private docs, unowned exports, or unowned prod runs."""
    from uuid import uuid4

    from src.database.models.library_document import LibraryDocument
    from src.database.models.run import Run
    from src.services.auth_service import AuthorizationError
    from src.services.library_queries import get_authorized_document
    from src.services.proposal_export_service import get_authorized_export_bytes
    from src.services.requirement_service import get_run_for_user
    from src.storage.s3 import S3Storage

    prod_cfg = Settings(
        _env_file=None,
        app_env="production",
        admin_users="admin@noorisys.com",
    )
    doc_id = uuid4()
    private_doc = LibraryDocument(
        id=doc_id,
        title="Bob Tender",
        created_by="bob@noorisys.com",
        tenant_id="tenant-b",
        visibility="private",
        document_type="tender",
        data_classification="production",
        approval_status="approved",
        language="en",
        original_filename="bob.pdf",
        storage_key="tenders/1/bob.pdf",
        content_hash="a" * 64,
        file_format="pdf",
    )
    shared_doc = LibraryDocument(
        id=uuid4(),
        title="Shared Case Study",
        created_by="bob@noorisys.com",
        tenant_id="tenant-a",
        visibility="tenant_shared",
        document_type="case_study",
        data_classification="production",
        approval_status="approved",
        language="en",
        original_filename="cs.pdf",
        storage_key="case-studies/1/cs.pdf",
        content_hash="b" * 64,
        file_format="pdf",
    )

    session = MagicMock()
    session.get.return_value = private_doc

    # User A cannot read Bob's private tender
    with pytest.raises(AuthorizationError):
        get_authorized_document(
            session, doc_id, actor="alice@noorisys.com", tenant_id="tenant-a", settings=prod_cfg
        )
    # Bob can read Bob's private tender
    assert (
        get_authorized_document(
            session, doc_id, actor="bob@noorisys.com", tenant_id="tenant-b", settings=prod_cfg
        )
        is private_doc
    )
    # Shared approved company knowledge is accessible within tenant
    session.get.return_value = shared_doc
    assert (
        get_authorized_document(
            session,
            shared_doc.id,
            actor="alice@noorisys.com",
            tenant_id="tenant-a",
            settings=prod_cfg,
        )
        is shared_doc
    )

    # Unowned run export cannot be downloaded anonymously or by non-admin
    run_id = uuid4()
    unowned_run = Run(
        id=run_id,
        created_by=None,
        tender_filename="t.pdf",
        tender_storage_key="tenders/1/t.pdf",
    )
    session.get.return_value = unowned_run
    storage = S3Storage(client=MagicMock(), bucket_name="test-bucket")
    with pytest.raises(AuthorizationError):
        get_authorized_export_bytes(
            session,
            run_id=run_id,
            export_id=uuid4(),
            storage=storage,
            actor=None,
            settings=prod_cfg,
        )
    with pytest.raises(AuthorizationError):
        get_authorized_export_bytes(
            session,
            run_id=run_id,
            export_id=uuid4(),
            storage=storage,
            actor="alice@noorisys.com",
            settings=prod_cfg,
        )

    # Tenant isolation on get_run_for_user
    owned_run = Run(
        id=run_id,
        created_by="alice@noorisys.com",
        tenant_id="tenant-a",
        tender_filename="t.pdf",
        tender_storage_key="tenders/1/t.pdf",
    )
    session.get.return_value = owned_run
    assert (
        get_run_for_user(session, run_id, created_by="alice@noorisys.com", tenant_id="tenant-b")
        is None
    )
    assert (
        get_run_for_user(session, run_id, created_by="alice@noorisys.com", tenant_id="tenant-a")
        is owned_run
    )
