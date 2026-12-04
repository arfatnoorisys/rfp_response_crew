"""Offline end-to-end verification tests for all 6 benchmark tender scenarios (Phases 9-11)."""

from __future__ import annotations

from scripts.evaluate_e2e_phases_9_11 import run_offline_six_tenders


def test_offline_six_tender_e2e_scenarios_pass() -> None:
    """All 6 benchmark scenarios execute Writer -> Reviewer -> DOCX export cleanly offline."""
    results = run_offline_six_tenders()
    assert len(results) == 6
    for res in results:
        assert res.docx_valid is True, f"{res.scenario_id} DOCX invalid: {res.warnings}"
        assert res.trap_passed is True, f"{res.scenario_id} trap failed: {res.warnings}"
        assert res.docx_size_bytes > 0
        assert res.unsupported_claims_count == 0
        assert res.agent_steps <= 40
