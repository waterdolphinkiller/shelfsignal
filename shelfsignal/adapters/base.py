"""Upgraded BaseSiteAdapter v0.3.0 with match scoring, capabilities, and full lifecycle hooks."""

from __future__ import annotations

from abc import ABC, abstractmethod
from typing import Dict, List, Optional, Set, Tuple

from shelfsignal.schema.models import ListPageItem, ParserSelectorRule, ProductObservation


class BaseSiteAdapter(ABC):
    """Plugin interface for platform-specific, domain-specific, or declarative site adapters."""

    name: str = "base"
    version: str = "1.0.0"
    priority: int = 100  # Lower priority breaks ties when match scores are equal
    supported_domains: Tuple[str, ...] = ()
    capabilities: Set[str] = {"product_detail"}

    @abstractmethod
    def can_handle(self, url: str, html: str) -> bool:
        """Return True if this adapter can handle the given URL/HTML."""

    def match_score(self, url: str, html: str) -> float:
        """Return a 0.0–1.0 confidence score for adapter selection (higher wins)."""
        return 0.5 if self.can_handle(url, html) else 0.0

    def pre_fetch(self, url: str, headers: Dict[str, str]) -> Dict[str, str]:
        """Optional hook to customize compliant request headers before fetching."""
        return headers

    @abstractmethod
    def parse(
        self,
        url: str,
        html: str,
        selector_rule: Optional[ParserSelectorRule] = None,
    ) -> ProductObservation:
        """Extract a standardized ProductObservation from the page."""

    def post_parse(self, obs: ProductObservation, url: str, html: str) -> ProductObservation:
        """Optional post-processing hook (e.g., store-specific currency/SKU cleanup)."""
        return obs

    def extract_listing(self, url: str, html: str) -> Tuple[List[ListPageItem], Optional[str]]:
        """Optional category/listing page extractor hook."""
        from shelfsignal.parser.extractor import extract_listing_items

        return extract_listing_items(html, url)

    def metadata(self) -> Dict[str, object]:
        return {
            "name": self.name,
            "version": self.version,
            "priority": self.priority,
            "supported_domains": list(self.supported_domains),
            "capabilities": sorted(self.capabilities),
        }
