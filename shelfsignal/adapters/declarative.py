"""Declarative YAML/JSON site adapter loader (add new SEA stores without writing Python)."""

from __future__ import annotations

import json
from pathlib import Path
from typing import Any, Dict, List, Optional, Tuple
from urllib.parse import urlparse

import yaml

from shelfsignal.adapters.base import BaseSiteAdapter
from shelfsignal.parser.extractor import extract_product
from shelfsignal.parser.normalizer import normalize_availability
from shelfsignal.schema.models import ParserSelectorRule, ProductObservation


class DeclarativeSiteAdapter(BaseSiteAdapter):
    """Runtime adapter instantiated from a YAML or JSON configuration file."""

    def __init__(self, config: Dict[str, Any]) -> None:
        self.name = str(config["name"])
        self.version = str(config.get("version", "1.0.0"))
        self.priority = int(config.get("priority", 15))
        self.supported_domains = tuple(d.lower().removeprefix("www.") for d in config.get("domains", []))
        self.selectors: Dict[str, str] = dict(config.get("selectors", {}))
        self.currency_hint: Optional[str] = config.get("currency_hint")
        self.brand_hint: Optional[str] = config.get("brand_hint")
        self.availability_map: Dict[str, str] = dict(config.get("availability_map", {}))
        self.capabilities = set(config.get("capabilities", ["product_detail"]))

    def can_handle(self, url: str, html: str) -> bool:
        host = (urlparse(url).hostname or "").lower().removeprefix("www.")
        return any(host == d or host.endswith("." + d) for d in self.supported_domains)

    def match_score(self, url: str, html: str) -> float:
        return 0.95 if self.can_handle(url, html) else 0.0

    def parse(
        self,
        url: str,
        html: str,
        selector_rule: Optional[ParserSelectorRule] = None,
    ) -> ProductObservation:
        rule = selector_rule or ParserSelectorRule(
            site_domain=self.supported_domains[0] if self.supported_domains else self.name,
            version_tag=f"declarative:{self.name}-{self.version}",
            selectors=self.selectors,
        )
        obs = extract_product(html, url, selector_rule=rule, parser_version=rule.version_tag)
        if not obs.currency and self.currency_hint:
            obs.currency = self.currency_hint
        if not obs.brand and self.brand_hint:
            obs.brand = self.brand_hint
        if self.availability_map:
            low_html = html.lower()
            for phrase, mapped in self.availability_map.items():
                if phrase.lower() in low_html:
                    obs.availability = normalize_availability(mapped)
                    break
        if f"declarative:{self.name}" not in obs.extractor_sources:
            obs.extractor_sources.insert(0, f"declarative:{self.name}")
        return obs


def load_declarative_adapter_file(path: str | Path) -> DeclarativeSiteAdapter:
    """Load a single YAML or JSON declarative adapter definition."""
    p = Path(path)
    raw = p.read_text(encoding="utf-8")
    data = json.loads(raw) if p.suffix.lower() == ".json" else yaml.safe_load(raw)
    if not isinstance(data, dict) or "name" not in data:
        raise ValueError(f"Invalid declarative adapter config: {p}")
    return DeclarativeSiteAdapter(data)
