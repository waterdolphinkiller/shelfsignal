"""ShelfSignal verifiable AI layer exports."""

from shelfsignal.ai.assistant import (
    LLMProviderAdapter,
    RepairOutcome,
    natural_language_query,
    propose_page_selectors,
    repair_parser_with_gate,
    summarize_changes_with_evidence,
)

__all__ = [
    "LLMProviderAdapter",
    "RepairOutcome",
    "natural_language_query",
    "propose_page_selectors",
    "repair_parser_with_gate",
    "summarize_changes_with_evidence",
]
