"""Deterministic DOCX export service using the approved Noorisys proposal template."""

from __future__ import annotations

import re
import zipfile
from copy import deepcopy
from datetime import UTC, datetime
from hashlib import sha256
from io import BytesIO
from typing import Any, Literal
from uuid import UUID

from docx import Document
from docx.document import Document as DocxDocument
from docx.shared import Pt
from sqlalchemy import select
from sqlalchemy.orm import Session

from src.config import Settings
from src.database.models.business_config import ProposalTemplate
from src.database.models.proposal_export import ProposalExportORM
from src.database.models.run import Run
from src.observability.langfuse_client import record_checkpoint_event
from src.schemas.estimate import EstimateResult
from src.schemas.proposal import PROPOSAL_SECTION_KEYS, ProposalDraft, format_money
from src.schemas.proposal_approval import ProposalApprovalRecord, ProposalExportRecord
from src.services.approval_service import authorize_run_actor
from src.services.auth_service import ADMIN_ROLES, require_role
from src.services.proposal_approval_service import load_verified_checkpoint_2_context
from src.services.proposal_service import resolve_tender_title
from src.storage.s3 import S3Storage, generated_proposal_key, sanitize_filename

_DOCX_LABELS: dict[Literal["en", "fr"], dict[str, str]] = {
    "en": {
        "subtitle": "RFP Proposal Draft — Approved for Submission",
        "version_line": "Proposal Version",
        "review_line": "Compliance Review Version",
        "req_col": "Req ID",
        "text_col": "Requirement",
        "priority_col": "Priority",
        "page_col": "Page",
        "status_col": "Status",
        "resp_col": "Proposed Response",
        "ev_col": "Evidence",
        "mod_col": "Module",
        "hours_col": "Hours",
        "sub_col": "Subtotal",
        "role_col": "Role",
        "rate_col": "Hourly Rate",
        "total_col": "Total Cost",
        "total_hours": "Total Hours",
        "base_amount": "Base Amount",
        "contingency": "Contingency",
        "final_total": "Final Total",
    },
    "fr": {
        "subtitle": "Proposition technique et financière — Approuvée pour soumission",
        "version_line": "Version de la proposition",
        "review_line": "Version de revue de conformité",
        "req_col": "ID Exig.",
        "text_col": "Exigence",
        "priority_col": "Priorité",
        "page_col": "Page",
        "status_col": "Statut",
        "resp_col": "Réponse proposée",
        "ev_col": "Preuves",
        "mod_col": "Module",
        "hours_col": "Heures",
        "sub_col": "Sous-total",
        "role_col": "Rôle",
        "rate_col": "Taux horaire",
        "total_col": "Coût total",
        "total_hours": "Total des heures",
        "base_amount": "Montant de base",
        "contingency": "Provision pour aléas",
        "final_total": "Total général",
    },
}


class ProposalExportError(RuntimeError):
    """Base error for Phase 11 DOCX export operations."""


class ExportValidationError(ProposalExportError):
    """Raised when one of the 12 export validation checks fails."""


def _to_export_record(row: ProposalExportORM) -> ProposalExportRecord:
    return ProposalExportRecord(
        export_id=row.id,
        run_id=row.run_id,
        approval_id=row.approval_id,
        proposal_version=row.proposal_version,
        review_version=row.review_version,
        template_version=row.template_version,
        template_name=row.template_name,
        language=row.language,  # type: ignore[arg-type]
        filename=row.filename,
        storage_key=row.storage_key,
        checksum_sha256=row.checksum_sha256,
        file_size_bytes=row.file_size_bytes,
        idempotency_key=row.idempotency_key,
        export_status=row.export_status,  # type: ignore[arg-type]
        error_message=row.error_message,
        exported_by=row.exported_by,
        exported_at=row.exported_at,
    )


def compute_export_idempotency_key(
    *,
    run_id: UUID,
    proposal_version: int,
    review_version: int,
    approval_id: UUID,
    template_version: int,
) -> str:
    """Build a stable idempotency key bound to approval, draft, review, and template versions."""
    raw = (
        f"{run_id}:p{proposal_version}:r{review_version}:a{approval_id}:t{template_version}"
    ).encode()
    digest = sha256(raw).hexdigest()[:24]
    return f"export:p{proposal_version}:r{review_version}:t{template_version}:{digest}"


def _get_active_proposal_template(session: Session) -> ProposalTemplate:
    tmpl = session.scalar(
        select(ProposalTemplate)
        .where(ProposalTemplate.is_active.is_(True))
        .order_by(ProposalTemplate.version.desc())
        .limit(1)
    )
    if tmpl is None:
        raise ExportValidationError(
            "No active Proposal Template found. Activate 'Noorisys Standard RFP Proposal Template' "
            "in Proposal templates before exporting."
        )
    return tmpl


MAX_TEMPLATE_BYTES = 20 * 1024 * 1024
MAX_TEMPLATE_UNCOMPRESSED_BYTES = 50 * 1024 * 1024

_ROLE_PLACEHOLDER_MAP: dict[str, tuple[str, str]] = {
    "tech lead": ("{{TECH_LEAD_RESPONSIBILITIES}}", "{{TECH_LEAD_ALLOCATION}}"),
    "senior developer": (
        "{{SENIOR_DEVELOPER_RESPONSIBILITIES}}",
        "{{SENIOR_DEVELOPER_ALLOCATION}}",
    ),
    "developer": ("{{DEVELOPER_RESPONSIBILITIES}}", "{{DEVELOPER_ALLOCATION}}"),
    "qa engineer": ("{{QA_RESPONSIBILITIES}}", "{{QA_ALLOCATION}}"),
    "ui/ux designer": ("{{DESIGNER_RESPONSIBILITIES}}", "{{DESIGNER_ALLOCATION}}"),
    "project manager": ("{{PM_RESPONSIBILITIES}}", "{{PM_ALLOCATION}}"),
}


def _validate_template_docx_bytes(template_bytes: bytes) -> None:
    """Validate template DOCX size and ZIP decompression bounds before parsing XML."""
    if len(template_bytes) > MAX_TEMPLATE_BYTES:
        raise ExportValidationError("Proposal template exceeds maximum allowed 20 MB size.")
    try:
        with zipfile.ZipFile(BytesIO(template_bytes), "r") as zf:
            total_uncompressed = sum(info.file_size for info in zf.infolist())
            if total_uncompressed > MAX_TEMPLATE_UNCOMPRESSED_BYTES:
                raise ExportValidationError(
                    "Proposal template uncompressed XML exceeds 50 MB safety limit."
                )
    except zipfile.BadZipFile as exc:
        raise ExportValidationError("Proposal template is not a valid DOCX archive.") from exc


_SCHEDULE_HEADING_RE = re.compile(
    r"^\s*#{1,6}\s*(?:Authoritative Financial Schedule|Détail financier autorisé).*$",
    re.IGNORECASE | re.MULTILINE,
)


def _extract_prose(content: str) -> str:
    """Return clean prose from section content, stripping deterministic MD schedules/tables."""
    # Remove the deterministic markdown financial schedule appended by Writer for UI preview,
    # because DOCX export renders structured Word tables directly from EstimateResult.
    match = _SCHEDULE_HEADING_RE.search(content)
    trimmed = content[: match.start()] if match else content

    kept_lines: list[str] = []
    for line in trimmed.splitlines():
        s = line.strip()
        if s.startswith("|"):
            continue
        cleaned = re.sub(r"^#{1,6}\s+", "", line)
        cleaned = re.sub(r"\*\*([^*]+)\*\*", r"\1", cleaned)
        kept_lines.append(cleaned)
    return "\n".join(kept_lines).strip()


def _run_has_word_field(run: Any) -> bool:
    """Return True when an XML run contains Word field elements (e.g. PAGE, NUMPAGES)."""
    el = run._r
    return any(
        child.tag.endswith("}fldChar") or child.tag.endswith("}instrText") for child in el.iter()
    )


def _replace_placeholders_in_paragraph(paragraph: Any, replacements: dict[str, str]) -> bool:
    """Replace {{KEY}} tokens while preserving Word fields and return True if cleared empty."""
    text = paragraph.text
    if "{{" not in text:
        return False

    cleared_to_empty = False
    # Pass 1: replace intact {{TOKEN}} occurrences inside individual runs so tabs and
    # adjacent Word field runs (PAGE / NUMPAGES) remain completely untouched.
    for run in paragraph.runs:
        if _run_has_word_field(run) or "{{" not in run.text:
            continue
        r_updated = run.text
        for token, value in replacements.items():
            if token in r_updated:
                r_updated = r_updated.replace(token, value)
                if not value.strip():
                    cleared_to_empty = True
        if r_updated != run.text:
            run.text = r_updated

    if "{{" not in paragraph.text:
        return cleared_to_empty

    # Pass 2: fallback when Word split a {{TOKEN}} across multiple text runs.
    non_field_runs = [r for r in paragraph.runs if not _run_has_word_field(r)]
    if non_field_runs:
        combined = "".join(r.text for r in non_field_runs)
        updated = combined
        for token, value in replacements.items():
            if token in updated:
                updated = updated.replace(token, value)
                if not value.strip():
                    cleared_to_empty = True
        if updated != combined:
            non_field_runs[0].text = updated
            for extra in non_field_runs[1:]:
                extra.text = ""
    return cleared_to_empty


def _remove_paragraph(paragraph: Any) -> None:
    p_el = paragraph._element
    parent = p_el.getparent()
    if parent is not None:
        parent.remove(p_el)


def _remove_table(table: Any) -> None:
    tbl_el = table._tbl
    parent = tbl_el.getparent()
    if parent is not None:
        parent.remove(tbl_el)


def _cleanup_template_artifacts(doc: DocxDocument) -> None:
    """Remove leftover template instruction boxes, diagram placeholders, and empty sub-headings."""
    for table in list(doc.tables):
        if len(table.rows) == 1 and len(table.columns) == 1:
            cell_text = table.rows[0].cells[0].text.strip()
            lower = cell_text.lower()
            if (
                ("placeholder" in lower and cell_text.startswith("["))
                or lower.startswith("section purpose:")
                or lower.startswith("objectif de la section")
            ):
                _remove_table(table)

    for p in list(doc.paragraphs):
        stripped = p.text.strip()
        if stripped.lower().startswith("required coverage:"):
            _remove_paragraph(p)

    # Remove empty Heading 2 / Heading 3 sub-sections that have no body content or table before
    # the next heading or end of document.
    body = doc.element.body
    children = list(body)
    p_by_el = {p._element: p for p in doc.paragraphs}

    def _is_heading_style(p_obj: Any, level_prefix: str = "Heading ") -> bool:
        name = getattr(getattr(p_obj, "style", None), "name", "") or ""
        return name.startswith(level_prefix)

    to_remove: list[Any] = []
    for idx, child in enumerate(children):
        p_obj = p_by_el.get(child)
        if p_obj is None:
            continue
        style_name = getattr(getattr(p_obj, "style", None), "name", "") or ""
        if style_name not in {"Heading 2", "Heading 3"}:
            continue
        has_content = False
        for nxt in children[idx + 1 :]:
            if nxt.tag.endswith("}tbl"):
                has_content = True
                break
            nxt_p = p_by_el.get(nxt)
            if nxt_p is None:
                continue
            if _is_heading_style(nxt_p):
                break
            if nxt_p.text.strip():
                has_content = True
                break
        if not has_content:
            to_remove.append(p_obj)

    for p_obj in to_remove:
        _remove_paragraph(p_obj)


def _populate_template_table_rows(
    table: Any,
    row_data: list[list[str]],
    placeholder_marker: str,
) -> bool:
    """Find the template row containing placeholder_marker and populate one row per item."""
    template_row_idx: int | None = None
    for idx, row in enumerate(table.rows):
        if any(placeholder_marker in cell.text for cell in row.cells):
            template_row_idx = idx
            break
    if template_row_idx is None:
        return False

    template_tr = table.rows[template_row_idx]._tr
    tbl_el = table._tbl
    for values in row_data:
        new_tr = deepcopy(template_tr)
        tbl_el.insert(tbl_el.index(template_tr), new_tr)
        new_row = next(r for r in table.rows if r._tr is new_tr)
        for c_idx, val in enumerate(values):
            if c_idx < len(new_row.cells):
                cell = new_row.cells[c_idx]
                if cell.paragraphs and cell.paragraphs[0].runs:
                    cell.paragraphs[0].runs[0].text = val
                    for extra in cell.paragraphs[0].runs[1:]:
                        extra.text = ""
                else:
                    cell.text = val

    tbl_el.remove(template_tr)
    return True


def _doc_has_placeholders(doc: DocxDocument) -> bool:
    for p in doc.paragraphs:
        if "{{" in p.text:
            return True
    for t in doc.tables:
        for row in t.rows:
            for cell in row.cells:
                if "{{" in cell.text:
                    return True
    return False


def _populate_placeholder_template(
    doc: DocxDocument,
    *,
    draft: ProposalDraft,
    tender_title: str,
    estimate: EstimateResult | None,
    approval: ProposalApprovalRecord,
) -> None:
    """Populate {{PLACEHOLDER}} tokens and tables inside an uploaded Noorisys DOCX template."""
    sec_prose = {s.section_key: _extract_prose(s.content) for s in draft.sections}
    lang = draft.language
    doc_status = "Approved for Submission" if lang == "en" else "Approuvée pour soumission"
    today_str = datetime.now(UTC).strftime("%d/%m/%Y")

    replacements: dict[str, str] = {
        "{{PROJECT_NAME}}": tender_title,
        "{{CLIENT_NAME}}": tender_title,
        "{{TENDER_REFERENCE}}": tender_title,
        "{{PROPOSAL_DATE}}": today_str,
        "{{PROPOSAL_VERSION}}": f"v{draft.version}",
        "{{DOCUMENT_STATUS}}": doc_status,
        "{{EXECUTIVE_SUMMARY}}": sec_prose.get("executive_summary", ""),
        "{{BUSINESS_CONTEXT}}": sec_prose.get("understanding_of_needs", ""),
        "{{CLIENT_OBJECTIVES}}": "",
        "{{KEY_CHALLENGES}}": "",
        "{{REQUIREMENTS_SUMMARY}}": "",
        "{{CONSTRAINTS_AND_DEPENDENCIES}}": "",
        "{{SOLUTION_OVERVIEW}}": sec_prose.get("solution", ""),
        "{{SOLUTION_MODULES}}": "",
        "{{FUNCTIONAL_APPROACH}}": "",
        "{{USER_ROLES_AND_WORKFLOWS}}": "",
        "{{INTEGRATIONS}}": "",
        "{{SECURITY_APPROACH}}": "",
        "{{ARCHITECTURE_OVERVIEW}}": sec_prose.get("architecture", ""),
        "{{ARCHITECTURE_DIAGRAM}}": "",
        "{{TECHNOLOGY_STACK}}": "",
        "{{DATABASE_AND_STORAGE}}": "",
        "{{API_AND_INTEGRATIONS}}": "",
        "{{INFRASTRUCTURE}}": "",
        "{{SECURITY_AND_SCALABILITY}}": "",
        "{{TEAM_STRUCTURE}}": sec_prose.get("team", ""),
        "{{GOVERNANCE_APPROACH}}": "",
        "{{PROJECT_METHODOLOGY}}": sec_prose.get("plan", ""),
        "{{PROJECT_PHASES}}": "",
        "{{MILESTONES}}": "",
        "{{DEPENDENCIES}}": "",
        "{{TESTING_APPROACH}}": "",
        "{{DEPLOYMENT_AND_HANDOVER}}": "",
        "{{COMPLIANCE_SUMMARY}}": sec_prose.get("compliance_matrix", ""),
        "{{COMPLIANCE_MATRIX}}": "",
        "{{ESTIMATION_SUMMARY}}": sec_prose.get("commercials", ""),
        "{{MODULE_ESTIMATION}}": "",
        "{{ROLE_COST_BREAKDOWN}}": "",
        "{{COMMERCIAL_SUMMARY}}": "",
        "{{TECHNICAL_ASSUMPTIONS}}": sec_prose.get("assumptions", ""),
        "{{CLIENT_RESPONSIBILITIES}}": "",
        "{{THIRD_PARTY_DEPENDENCIES}}": "",
        "{{OPEN_CLARIFICATIONS}}": "",
        "{{SCOPE_EXCLUSIONS}}": (
            "\n".join(f"• {e}" for e in estimate.exclusions)
            if estimate is not None and estimate.exclusions
            else ""
        ),
    }

    if estimate is not None:
        cur = estimate.currency
        replacements["{{DEVELOPMENT_COST}}"] = f"{format_money(estimate.base_cost_usd)} {cur}"
        replacements["{{CONTINGENCY_AMOUNT}}"] = f"{format_money(estimate.contingency_usd)} {cur}"
        replacements["{{TOTAL_ESTIMATED_COST}}"] = f"{format_money(estimate.total_cost_usd)} {cur}"
        replacements["{{PRICING_NOTES}}"] = (
            f"Currency: {cur} | Total Hours: {format_money(estimate.total_hours)} h | "
            f"Contingency: {format_money(estimate.contingency_pct)}%"
        )
        role_hours = {r.role.lower(): r for r in estimate.role_summary}
        for role_key, (resp_tok, alloc_tok) in _ROLE_PLACEHOLDER_MAP.items():
            matched = role_hours.get(role_key)
            if matched is not None:
                replacements[resp_tok] = f"Project delivery ({matched.role})"
                replacements[alloc_tok] = f"{format_money(matched.total_hours)} h"
            else:
                replacements[resp_tok] = "As required"
                replacements[alloc_tok] = "0.00 h"
    else:
        replacements["{{DEVELOPMENT_COST}}"] = "—"
        replacements["{{CONTINGENCY_AMOUNT}}"] = "—"
        replacements["{{TOTAL_ESTIMATED_COST}}"] = "—"
        replacements["{{PRICING_NOTES}}"] = ""

    # 1. Populate dynamic tables first (Compliance Matrix, Modules, Roles, Plan phases)
    for table in doc.tables:
        if draft.compliance_rows:
            comp_rows = [
                [
                    r.requirement_id,
                    r.text,
                    r.priority,
                    r.status,
                    r.proposed_response,
                    ", ".join(r.evidence_references),
                ]
                for r in draft.compliance_rows
            ]
            if _populate_template_table_rows(table, comp_rows, "{{REQ_ID}}"):
                continue

        if estimate is not None and estimate.modules:
            mod_rows = [
                [
                    m.module_name,
                    m.scope_description,
                    f"{format_money(m.module_hours)} h",
                ]
                for m in estimate.modules
            ]
            if _populate_template_table_rows(table, mod_rows, "{{MODULE_NAME}}"):
                continue

            phase_rows = [
                [
                    m.module_name,
                    m.scope_description,
                    f"{m.module_name} deliverable",
                    f"{format_money(m.module_hours)} h",
                ]
                for m in estimate.modules
            ]
            if _populate_template_table_rows(table, phase_rows, "{{PHASE_NAME}}"):
                continue

        if estimate is not None and estimate.role_summary:
            role_rows = [
                [
                    r.role,
                    f"{format_money(r.total_hours)} h",
                    f"{format_money(r.hourly_rate_usd)}",
                    f"{format_money(r.total_cost_usd)}",
                ]
                for r in estimate.role_summary
            ]
            if _populate_template_table_rows(table, role_rows, "{{COST_ROLE_NAME}}"):
                continue

    # 2. Replace scalar placeholders in body paragraphs, removing cleared/orphaned lines
    for p in list(doc.paragraphs):
        raw = p.text
        if "{{" not in raw:
            continue
        had_empty_replacement = _replace_placeholders_in_paragraph(p, replacements)
        stripped = p.text.strip()
        if not stripped or (had_empty_replacement and stripped.endswith(":")):
            _remove_paragraph(p)

    # 3. Replace scalar placeholders in all remaining table cells & headers/footers
    for table in doc.tables:
        for row in table.rows:
            for cell in row.cells:
                for p in cell.paragraphs:
                    _replace_placeholders_in_paragraph(p, replacements)

    for section in doc.sections:
        for hf in (
            section.header,
            section.footer,
            section.first_page_header,
            section.first_page_footer,
        ):
            if hf is not None:
                for p in hf.paragraphs:
                    _replace_placeholders_in_paragraph(p, replacements)
                for table in hf.tables:
                    for row in table.rows:
                        for cell in row.cells:
                            for p in cell.paragraphs:
                                _replace_placeholders_in_paragraph(p, replacements)

    _cleanup_template_artifacts(doc)


def _add_table(doc: DocxDocument, headers: list[str], rows: list[list[str]]) -> None:
    table = doc.add_table(rows=1 + len(rows), cols=len(headers))
    table.style = "Table Grid" if "Table Grid" in doc.styles else table.style
    hdr_cells = table.rows[0].cells
    for idx, h in enumerate(headers):
        hdr_cells[idx].text = h
        for p in hdr_cells[idx].paragraphs:
            for r in p.runs:
                r.bold = True
    for r_idx, row_vals in enumerate(rows, start=1):
        cells = table.rows[r_idx].cells
        for c_idx, val in enumerate(row_vals):
            cells[c_idx].text = val


def render_proposal_docx(
    *,
    draft: ProposalDraft,
    tender_title: str,
    estimate: EstimateResult | None,
    template: ProposalTemplate,
    approval: ProposalApprovalRecord,
    template_bytes: bytes | None = None,
) -> bytes:
    """Deterministically populate the approved Noorisys proposal template with draft content."""
    if template_bytes is not None:
        _validate_template_docx_bytes(template_bytes)
        doc = Document(BytesIO(template_bytes))
        if _doc_has_placeholders(doc):
            _populate_placeholder_template(
                doc,
                draft=draft,
                tender_title=tender_title,
                estimate=estimate,
                approval=approval,
            )
            buf = BytesIO()
            doc.save(buf)
            return buf.getvalue()
    else:
        doc = Document()
        section = doc.sections[0]
        section.header.paragraphs[0].text = f"{template.name} (v{template.version}) — Noorisys"
        section.footer.paragraphs[0].text = (
            f"Run {str(draft.run_id)[:8]} · Proposal v{draft.version} · "
            f"Approved by {approval.actor}"
        )

    lang = draft.language
    lbl = _DOCX_LABELS[lang]

    title_p = doc.add_heading(tender_title, level=0)
    if title_p.runs:
        title_p.runs[0].font.size = Pt(20)
    doc.add_paragraph(lbl["subtitle"])
    doc.add_paragraph(
        f"{lbl['version_line']}: v{draft.version} | "
        f"{lbl['review_line']}: v{approval.review_version}"
    )

    for sec in draft.sections:
        doc.add_heading(f"{sec.section_order}. {sec.title}", level=1)
        clean_prose = _extract_prose(sec.content)
        for block in clean_prose.split("\n\n"):
            cleaned = block.strip()
            if not cleaned:
                continue
            doc.add_paragraph(cleaned)

        if sec.section_key == "compliance_matrix" and draft.compliance_rows:
            headers = [
                lbl["req_col"],
                lbl["text_col"],
                lbl["priority_col"],
                lbl["page_col"],
                lbl["status_col"],
                lbl["resp_col"],
                lbl["ev_col"],
            ]
            rows = [
                [
                    r.requirement_id,
                    r.text,
                    r.priority,
                    str(r.source_page or "—"),
                    r.status,
                    r.proposed_response,
                    ", ".join(r.evidence_references),
                ]
                for r in draft.compliance_rows
            ]
            _add_table(doc, headers, rows)

        if sec.section_key == "commercials" and estimate is not None:
            cur = estimate.currency
            mod_headers = [lbl["mod_col"], lbl["hours_col"], lbl["sub_col"]]
            mod_rows = [
                [
                    m.module_name,
                    f"{format_money(m.module_hours)} h",
                    f"{format_money(m.module_subtotal_usd)} {cur}",
                ]
                for m in estimate.modules
            ]
            if mod_rows:
                _add_table(doc, mod_headers, mod_rows)
                doc.add_paragraph("")

            role_headers = [lbl["role_col"], lbl["hours_col"], lbl["rate_col"], lbl["total_col"]]
            role_rows = [
                [
                    r.role,
                    f"{format_money(r.total_hours)} h",
                    f"{format_money(r.hourly_rate_usd)} {cur}/h",
                    f"{format_money(r.total_cost_usd)} {cur}",
                ]
                for r in estimate.role_summary
            ]
            if role_rows:
                _add_table(doc, role_headers, role_rows)

            doc.add_paragraph(
                f"{lbl['total_hours']}: {format_money(estimate.total_hours)} h\n"
                f"{lbl['base_amount']}: {format_money(estimate.base_cost_usd)} {cur}\n"
                f"{lbl['contingency']} ({format_money(estimate.contingency_pct)}%): "
                f"{format_money(estimate.contingency_usd)} {cur}\n"
                f"{lbl['final_total']}: {format_money(estimate.total_cost_usd)} {cur}"
            )

    buf = BytesIO()
    doc.save(buf)
    return buf.getvalue()


def validate_export_prerequisites(
    session: Session,
    *,
    run_id: UUID,
    actor: str | None = None,
) -> tuple[Run, ProposalDraft, ProposalApprovalRecord, ProposalTemplate, EstimateResult | None]:
    """Enforce all 12 export preconditions before generating a final DOCX."""
    ctx = load_verified_checkpoint_2_context(session, run_id=run_id, actor=actor)
    if ctx.draft.language not in ("en", "fr"):
        raise ExportValidationError(f"Unsupported proposal language '{ctx.draft.language}'.")
    if len(ctx.draft.sections) != len(PROPOSAL_SECTION_KEYS):
        raise ExportValidationError("All 9 proposal sections must exist before export.")
    template = _get_active_proposal_template(session)
    return ctx.run, ctx.draft, ctx.approval, template, ctx.estimate


def list_proposal_exports(session: Session, run_id: UUID) -> list[ProposalExportRecord]:
    """List persisted DOCX export records for a run, newest first."""
    rows = list(
        session.scalars(
            select(ProposalExportORM)
            .where(ProposalExportORM.run_id == run_id)
            .order_by(ProposalExportORM.created_at.desc())
        ).all()
    )
    return [_to_export_record(r) for r in rows if isinstance(r, ProposalExportORM)]


def export_approved_proposal(
    session: Session,
    *,
    run_id: UUID,
    storage: S3Storage,
    actor: str | None = None,
    langfuse_client: Any = None,
) -> tuple[ProposalExportRecord, bool]:
    """Validate approval, render DOCX deterministically, upload to S3, and persist metadata."""
    session.execute(select(Run.id).where(Run.id == run_id).with_for_update()).scalar_one_or_none()
    run, draft, approval, template, estimate = validate_export_prerequisites(
        session, run_id=run_id, actor=actor
    )
    idemp_key = compute_export_idempotency_key(
        run_id=run_id,
        proposal_version=draft.version,
        review_version=approval.review_version,
        approval_id=approval.approval_id,
        template_version=template.version,
    )

    existing = session.scalar(
        select(ProposalExportORM).where(
            ProposalExportORM.run_id == run_id,
            ProposalExportORM.idempotency_key == idemp_key,
        )
    )
    if existing is not None and existing.export_status == "completed":
        return _to_export_record(existing), True

    template_bytes: bytes | None = None
    if template.storage_key and template.storage_key.lower().endswith(".docx"):
        template_bytes = storage.download_bytes(template.storage_key)

    tender_title = resolve_tender_title(session, run)

    docx_bytes = render_proposal_docx(
        draft=draft,
        tender_title=tender_title,
        estimate=estimate,
        template=template,
        approval=approval,
        template_bytes=template_bytes,
    )
    checksum = sha256(docx_bytes).hexdigest()
    safe_base = sanitize_filename(tender_title.rsplit(".", 1)[0] or "proposal")
    filename = f"{safe_base}_v{draft.version}_{draft.language}.docx"
    s3_key = generated_proposal_key(run_id, draft.version, filename)

    storage.upload_bytes(
        s3_key,
        docx_bytes,
        content_type="application/vnd.openxmlformats-officedocument.wordprocessingml.document",
        metadata={
            "run_id": str(run_id),
            "proposal_version": str(draft.version),
            "review_version": str(approval.review_version),
            "approval_id": str(approval.approval_id),
        },
    )

    now = datetime.now(UTC)
    if existing is None:
        row = ProposalExportORM(
            run_id=run_id,
            approval_id=approval.approval_id,
            proposal_version=draft.version,
            review_version=approval.review_version,
            template_version=template.version,
            template_name=template.name,
            language=draft.language,
            filename=filename,
            storage_key=s3_key,
            checksum_sha256=checksum,
            file_size_bytes=len(docx_bytes),
            idempotency_key=idemp_key,
            export_status="completed",
            exported_by=actor or approval.actor,
            exported_at=now,
        )
        session.add(row)
    else:
        row = existing
        row.filename = filename
        row.storage_key = s3_key
        row.checksum_sha256 = checksum
        row.file_size_bytes = len(docx_bytes)
        row.export_status = "completed"
        row.error_message = None
        row.exported_by = actor or approval.actor
        row.exported_at = now

    run.status = "completed"
    run.current_step = "proposal_exported"
    run.completed_at = now
    session.flush()

    record_checkpoint_event(
        langfuse_client,
        run_id=run_id,
        event_name="proposal_docx_exported",
        user_id=actor or approval.actor,
        metadata={
            "proposal_version": draft.version,
            "review_version": approval.review_version,
            "template_version": template.version,
            "tender_language": draft.language,
            "export_status": "completed",
            "file_size_bytes": len(docx_bytes),
            "reused_export": False,
        },
    )
    return _to_export_record(row), False


def get_authorized_export_bytes(
    session: Session,
    *,
    run_id: UUID,
    export_id: UUID,
    storage: S3Storage,
    actor: str | None = None,
    settings: Settings | None = None,
) -> tuple[ProposalExportRecord, bytes]:
    """Authorize actor and return persisted DOCX bytes for a completed export."""
    run = session.get(Run, run_id)
    if run is None:
        raise ProposalExportError(f"Run {run_id} was not found.")
    if run.created_by:
        authorize_run_actor(run, actor=actor, require_actor=True)
    else:
        # Unowned/legacy runs must never be downloaded anonymously; require admin role.
        require_role(
            actor,
            allowed_roles=ADMIN_ROLES,
            settings=settings,
            resource_name=f"unowned run export {run_id}",
        )

    row = session.get(ProposalExportORM, export_id)
    if row is None or row.run_id != run_id:
        raise ProposalExportError(f"Export {export_id} was not found for run {run_id}.")
    if row.export_status != "completed":
        raise ProposalExportError(f"Export {export_id} is not completed.")

    max_bytes = (settings.max_upload_size_mb if settings is not None else 50) * 1024 * 1024
    data = storage.download_bytes(row.storage_key, max_bytes=max_bytes)
    return _to_export_record(row), data
