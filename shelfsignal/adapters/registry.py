"""Fault-isolated Site Adapter Registry with match-score resolution, entry_points & declarative YAML discovery."""

from __future__ import annotations

from importlib import metadata
from pathlib import Path
from typing import Any, Dict, List, Optional, Tuple

from shelfsignal.adapters.base import BaseSiteAdapter
from shelfsignal.adapters.builtins import (
    GenericSchemaAdapter,
    ShopifySiteAdapter,
    WooCommerceSiteAdapter,
)
from shelfsignal.adapters.declarative import load_declarative_adapter_file
from shelfsignal.schema.models import ParserSelectorRule, ProductObservation


class AdapterRegistry:
    """Production plugin registry with scored resolution, fault isolation, entry_points & YAML loading."""

    ENTRY_POINT_GROUP = "shelfsignal.adapters"

    def __init__(
        self,
        load_entry_points: bool = True,
        declarative_dir: Optional[str | Path] = None,
    ) -> None:
        self._adapters: List[BaseSiteAdapter] = [
            ShopifySiteAdapter(),
            WooCommerceSiteAdapter(),
            GenericSchemaAdapter(),
        ]
        self.plugin_errors: List[Dict[str, str]] = []
        if load_entry_points:
            self.discover_plugins()
        if declarative_dir:
            self.load_declarative_dir(declarative_dir)
        self._sort()

    def _sort(self) -> None:
        self._adapters.sort(key=lambda a: a.priority)

    def register(self, adapter: BaseSiteAdapter) -> None:
        """Register or replace an adapter at runtime."""
        self._adapters = [a for a in self._adapters if a.name != adapter.name]
        self._adapters.append(adapter)
        self._sort()

    def load_declarative_dir(self, directory: str | Path) -> int:
        """Load all *.yaml, *.yml, and *.json declarative site adapters from a directory."""
        d = Path(directory)
        if not d.exists() or not d.is_dir():
            return 0
        loaded = 0
        for p in sorted(d.iterdir()):
            if p.suffix.lower() in {".yaml", ".yml", ".json"}:
                try:
                    self.register(load_declarative_adapter_file(p))
                    loaded += 1
                except Exception as exc:
                    self.plugin_errors.append({"adapter": p.name, "stage": "load_declarative", "error": str(exc)})
        return loaded

    def discover_plugins(self) -> int:
        """Auto-discover third-party adapters via `[project.entry-points."shelfsignal.adapters"]`."""
        loaded = 0
        try:
            eps = metadata.entry_points()
            group_eps = (
                eps.select(group=self.ENTRY_POINT_GROUP)
                if hasattr(eps, "select")
                else eps.get(self.ENTRY_POINT_GROUP, [])
            )
            for ep in group_eps:
                try:
                    cls = ep.load()
                    instance = cls() if isinstance(cls, type) else cls
                    if isinstance(instance, BaseSiteAdapter):
                        self.register(instance)
                        loaded += 1
                except Exception as exc:
                    self.plugin_errors.append({"adapter": ep.name, "stage": "entry_point", "error": str(exc)})
        except Exception:
            pass
        return loaded

    def list_adapters(self) -> List[str]:
        return [a.name for a in self._adapters]

    def list_adapter_metadata(self) -> List[Dict[str, Any]]:
        return [a.metadata() for a in self._adapters]

    def rank_candidates(self, url: str, html: str) -> List[Tuple[float, int, BaseSiteAdapter]]:
        """Score and rank matching adapters (fault-isolated against buggy match_score)."""
        ranked: List[Tuple[float, int, BaseSiteAdapter]] = []
        for adapter in self._adapters:
            try:
                score = float(adapter.match_score(url, html))
            except Exception as exc:
                self.plugin_errors.append({"adapter": adapter.name, "stage": "match_score", "error": str(exc)})
                continue
            if score > 0.0:
                ranked.append((score, -adapter.priority, adapter))
        ranked.sort(key=lambda t: (t[0], t[1]), reverse=True)
        return ranked

    def resolve(self, url: str, html: str) -> BaseSiteAdapter:
        ranked = self.rank_candidates(url, html)
        return ranked[0][2] if ranked else GenericSchemaAdapter()

    def parse(
        self,
        url: str,
        html: str,
        selector_rule: Optional[ParserSelectorRule] = None,
    ) -> ProductObservation:
        """Fault-isolated parse: tries top-ranked adapters in order, falling back cleanly on plugin crash."""
        ranked = self.rank_candidates(url, html)
        if not ranked:
            ranked = [(0.1, -999, GenericSchemaAdapter())]

        last_err: Optional[Exception] = None
        for _, _, adapter in ranked:
            try:
                obs = adapter.parse(url, html, selector_rule=selector_rule)
                obs = adapter.post_parse(obs, url, html)
                return obs
            except Exception as exc:
                last_err = exc
                self.plugin_errors.append({"adapter": adapter.name, "stage": "parse", "error": str(exc)})
                continue

        # Final safety net
        fallback = GenericSchemaAdapter()
        if last_err is not None:
            return fallback.parse(url, html, selector_rule=selector_rule)
        return fallback.parse(url, html, selector_rule=selector_rule)
