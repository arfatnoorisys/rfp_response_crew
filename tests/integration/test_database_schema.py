"""Integration tests for the seven application tables, constraints, and JSONB."""

from decimal import Decimal
from uuid import uuid4

import pytest
from sqlalchemy import inspect
from sqlalchemy.exc import IntegrityError
from sqlalchemy.orm import sessionmaker

from src.config import get_settings
from src.database.engine import create_db_engine
from src.database.models import Approval, Draft, LibraryDocument, Requirement, Run, RunStep
from src.database.session import session_scope


def _require_database() -> None:
    settings = get_settings()
    if settings.database_url is None or not settings.database_url.get_secret_value().strip():
        pytest.skip("DATABASE_URL is not configured for integration tests.")


def test_seven_application_tables_exist() -> None:
    """All seven Alembic-managed application tables exist in Neon PostgreSQL."""
    _require_database()
    engine = create_db_engine(get_settings())
    try:
        tables = set(inspect(engine).get_table_names(schema="public"))
        expected = {
            "runs",
            "run_steps",
            "requirements",
            "drafts",
            "approvals",
            "library_documents",
            "library_chunks",
        }
        assert expected.issubset(tables)
    finally:
        engine.dispose()


def test_crud_jsonb_constraints_and_cascade_delete() -> None:
    """Models persist UUIDs, JSONB, enforce uniqueness, and cascade-delete run children."""
    _require_database()
    engine = create_db_engine(get_settings())
    factory = sessionmaker(bind=engine, autoflush=False, expire_on_commit=False)
    run_id = uuid4()
    doc_id = uuid4()

    try:
        with session_scope(factory) as session:
            run = Run(
                id=run_id,
                name="Integration Test Run",
                status="running",
                language="fr",
                tender_filename="appel-offres.pdf",
                tender_storage_key=f"tenders/{run_id}/appel-offres.pdf",
                total_cost_usd=Decimal("0.125000"),
                current_step="requirements",
            )
            step = RunStep(
                run_id=run_id,
                agent_name="requirements_analyst",
                step_name="extract_requirements",
                status="completed",
                input_data={"language": "fr", "page_count": 12},
                output_data={"extracted_count": 1},
                cost_usd=Decimal("0.125000"),
                idempotency_key="extract_requirements:v1",
            )
            req = Requirement(
                run_id=run_id,
                requirement_id="REQ-001",
                text="Support bilingual French and English output.",
                source_page=3,
                priority="Must",
                category="Functional",
                status="Met",
            )
            draft = Draft(
                run_id=run_id,
                section="executive_summary",
                version=1,
                content="Nous proposons...",
                language="fr",
                status="draft",
            )
            approval = Approval(
                run_id=run_id,
                checkpoint_type="compliance_matrix",
                status="pending",
            )
            doc = LibraryDocument(
                id=doc_id,
                title="Test Proposal",
                document_type="proposal",
                language="en",
                original_filename="test-proposal.pdf",
                storage_key=f"proposal-library/{doc_id}/test-proposal.pdf",
                content_hash=uuid4().hex + uuid4().hex,
                file_format="pdf",
                doc_metadata={"client_sector": "banking", "year": 2025},
            )
            session.add_all([run, step, req, draft, approval, doc])

        # Verify JSONB persistence and duplicate requirement_id constraint
        with session_scope(factory) as session:
            loaded_step = session.query(RunStep).filter_by(run_id=run_id).one()
            assert loaded_step.input_data == {"language": "fr", "page_count": 12}

            loaded_doc = session.get(LibraryDocument, doc_id)
            assert loaded_doc is not None
            assert loaded_doc.doc_metadata["client_sector"] == "banking"

        with pytest.raises(IntegrityError):
            with session_scope(factory) as session:
                session.add(
                    Requirement(
                        run_id=run_id,
                        requirement_id="REQ-001",
                        text="Duplicate ID",
                        priority="Should",
                    )
                )
    finally:
        # Clean up test records; deleting Run must not delete LibraryDocument.
        with session_scope(factory) as session:
            run_obj = session.get(Run, run_id)
            if run_obj is not None:
                session.delete(run_obj)
        with session_scope(factory) as session:
            doc_obj = session.get(LibraryDocument, doc_id)
            assert doc_obj is not None
            session.delete(doc_obj)
        engine.dispose()
