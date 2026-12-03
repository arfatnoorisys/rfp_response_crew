"""Minimal Phase 5 orchestration wrapper: PDF extraction -> Requirements Analyst."""

from __future__ import annotations

from collections.abc import Callable
from typing import Any, TypedDict

from src.schemas.analysis_result import TenderAnalysisResult
from src.services.pdf_service import TenderPDFExtraction


class Phase5GraphState(TypedDict, total=False):
    """State passed between the two deterministic Phase 5 workflow steps."""

    tender_document_id: str
    storage_key: str
    filename: str
    extraction: TenderPDFExtraction
    analysis_result: TenderAnalysisResult


class _MinimalPhase5Runner:
    """Deterministic 2-step state runner stopping after compliance matrix persistence."""

    def __init__(
        self,
        *,
        extract_node: Callable[[Phase5GraphState], dict[str, Any]],
        analyze_node: Callable[[Phase5GraphState], dict[str, Any]],
    ) -> None:
        self._extract_node = extract_node
        self._analyze_node = analyze_node

    def invoke(self, initial_state: Phase5GraphState) -> Phase5GraphState:
        """Execute extract_pdf followed by analyze_requirements."""
        state: Phase5GraphState = dict(initial_state)
        state.update(self._extract_node(state))
        state.update(self._analyze_node(state))
        return state


def build_phase5_graph(
    *,
    extract_node: Callable[[Phase5GraphState], dict[str, Any]],
    analyze_node: Callable[[Phase5GraphState], dict[str, Any]],
) -> _MinimalPhase5Runner:
    """Build the minimal 2-step Phase 5 workflow stopping after compliance matrix save."""
    return _MinimalPhase5Runner(extract_node=extract_node, analyze_node=analyze_node)
