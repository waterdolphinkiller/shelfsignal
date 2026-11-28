"""Verifiable AI layer: pluggable LLM adapter, page structure analysis, parser repair, change summaries & NL query."""

from __future__ import annotations

import os
import json
import re
import httpx
from dataclasses import dataclass, field
from datetime import datetime, timedelta, timezone
from typing import Any, Dict, List, Optional, Tuple

from bs4 import BeautifulSoup

from shelfsignal.parser.validator import ParserTestSummary, run_parser_test_suite
from shelfsignal.schema.models import ParserSelectorRule, new_id
from shelfsignal.storage.database import ShelfSignalDB


class LLMProviderAdapter:
    """Provider-agnostic LLM adapter with real OpenAI-compatible HTTP calls, token budget cap & offline fallback."""

    def __init__(
        self,
        provider: Optional[str] = None,
        api_key: Optional[str] = None,
        model: Optional[str] = None,
        base_url: Optional[str] = None,
        max_tokens_budget: int = 50000,
        timeout_sec: float = 15.0,
    ) -> None:
        self.provider = provider or os.getenv("SHELFSIGNAL_LLM_PROVIDER", "deterministic")
        self.api_key = api_key or os.getenv("SHELFSIGNAL_LLM_API_KEY")
        self.model = model or os.getenv("SHELFSIGNAL_LLM_MODEL", "gpt-4o-mini")
        self.base_url = (base_url or os.getenv("SHELFSIGNAL_LLM_BASE_URL", "https://api.openai.com/v1")).rstrip("/")
        self.max_tokens_budget = max_tokens_budget
        self.tokens_used: int = 0
        self.timeout_sec = timeout_sec

    @property
    def is_remote_enabled(self) -> bool:
        return self.provider != "deterministic" and bool(self.api_key) and self.tokens_used < self.max_tokens_budget

    def complete_json(self, system_prompt: str, user_prompt: str) -> Optional[Dict[str, Any]]:
        """Execute a schema-safe OpenAI-compatible JSON completion with automatic budget & error fallback."""
        if not self.is_remote_enabled:
            return None
        try:
            resp = httpx.post(
                f"{self.base_url}/chat/completions",
                headers={"Authorization": f"Bearer {self.api_key}", "Content-Type": "application/json"},
                json={
                    "model": self.model,
                    "response_format": {"type": "json_object"},
                    "messages": [
                        {"role": "system", "content": system_prompt},
                        {"role": "user", "content": user_prompt},
                    ],
                },
                timeout=self.timeout_sec,
            )
            if resp.status_code >= 300:
                return None
            body = resp.json()
            usage = body.get("usage") or {}
            self.tokens_used += int(usage.get("total_tokens", 0))
            content = body["choices"][0]["message"]["content"]
            parsed = json.loads(content)
            return parsed if isinstance(parsed, dict) else None
        except Exception:
            return None


def _find_best_selector(soup: BeautifulSoup, candidates: List[str]) -> Optional[str]:
    for css in candidates:
        el = soup.select_one(css)
        if el and el.get_text(" ", strip=True):
            return css
    return None


def propose_page_selectors(html: str, site_domain: str, version_tag: str = "ai-v1") -> ParserSelectorRule:
    """Section 5.1: Analyze DOM structure and propose candidate CSS selectors (must pass test runner before publish)."""
    soup = BeautifulSoup(html, "lxml")

    # Identify irrelevant boilerplate areas to exclude mentally when choosing main selectors
    selectors: Dict[str, str] = {}

    title_sel = _find_best_selector(
        soup,
        [
            "main h1",
            "article h1",
            ".product-title",
            "[data-product-title]",
            "h1",
        ],
    )
    if title_sel:
        selectors["title"] = title_sel

    price_sel = _find_best_selector(
        soup,
        [
            "[data-price]",
            ".price-current",
            ".sale-price",
            ".product-price",
            ".price",
            "#product-price",
            "[itemprop='price']",
        ],
    )
    if price_sel:
        selectors["price"] = price_sel

    orig_sel = _find_best_selector(
        soup,
        [".original-price", ".compare-price", ".was-price", "del", "s"],
    )
    if orig_sel:
        selectors["original_price"] = orig_sel

    avail_sel = _find_best_selector(
        soup,
        ["[data-availability]", ".stock-status", ".availability", ".inventory-badge"],
    )
    if avail_sel:
        selectors["availability"] = avail_sel

    promo_sel = _find_best_selector(soup, [".promo-badge", ".promotion", ".discount-badge"])
    if promo_sel:
        selectors["promotion_text"] = promo_sel

    ship_sel = _find_best_selector(soup, [".shipping-info", ".delivery-info"])
    if ship_sel:
        selectors["shipping_text"] = ship_sel

    # Detect dynamic/non-standard class names containing price/title keywords if standard ones missed
    if "price" not in selectors:
        for tag in soup.find_all(["span", "div", "p", "strong"]):
            cls = " ".join(tag.get("class") or [])
            if any(k in cls.lower() for k in ("price", "amount", "harga", "cost")) and re.search(r"\d", tag.get_text()):
                first_cls = (tag.get("class") or [""])[0]
                if first_cls:
                    selectors["price"] = f".{first_cls}"
                    break

    if "title" not in selectors:
        for tag in soup.find_all(["h1", "h2", "div"]):
            cls = " ".join(tag.get("class") or [])
            if any(k in cls.lower() for k in ("title", "name", "heading")) and len(tag.get_text(strip=True)) >= 4:
                first_cls = (tag.get("class") or [""])[0]
                if first_cls:
                    selectors["title"] = f".{first_cls}"
                    break

    return ParserSelectorRule(
        version_id=new_id("prv"),
        site_domain=site_domain,
        version_tag=version_tag,
        selectors=selectors,
        is_active=False,
        created_by="ai_structure_analyzer",
        notes="Candidate selector rule generated by DOM structure analysis; requires test validation.",
    )


@dataclass
class RepairOutcome:
    proposed_rule: ParserSelectorRule
    test_summary: ParserTestSummary
    published: bool
    rolled_back: bool
    message: str


def repair_parser_with_gate(
    db: ShelfSignalDB,
    site_domain: str,
    failed_url: str,
    failed_html: str,
    test_pages: Optional[List[Tuple[str, str]]] = None,
) -> RepairOutcome:
    """Section 5.2: Propose repaired selectors, verify on test pages, publish only on pass else rollback."""
    previous_active = db.get_active_parser(site_domain)
    next_tag = f"repair-{new_id('v')[-4:]}"
    candidate = propose_page_selectors(failed_html, site_domain=site_domain, version_tag=next_tag)
    db.save_parser_version(candidate)

    pages = test_pages or [(failed_url, failed_html)]
    summary = run_parser_test_suite(candidate, pages, min_pass_rate=0.85)
    db.save_parser_test_run(
        parser_version_id=candidate.version_id,
        site_domain=site_domain,
        total_cases=summary.total_cases,
        passed_cases=summary.passed_cases,
        pass_rate=summary.pass_rate,
        can_publish=summary.can_publish,
        details=summary.case_results,
    )

    if summary.can_publish:
        db.activate_parser_version(candidate.version_id)
        candidate.is_active = True
        return RepairOutcome(
            proposed_rule=candidate,
            test_summary=summary,
            published=True,
            rolled_back=False,
            message=f"Parser repair {candidate.version_tag} passed {summary.passed_cases}/{summary.total_cases} tests and was published.",
        )

    # Failed test gate -> keep or roll back to previous healthy version
    if previous_active:
        db.activate_parser_version(previous_active.version_id)
    return RepairOutcome(
        proposed_rule=candidate,
        test_summary=summary,
        published=False,
        rolled_back=True,
        message=f"Parser repair {candidate.version_tag} failed validation ({summary.passed_cases}/{summary.total_cases}); rolled back and flagged for manual review.",
    )


def summarize_changes_with_evidence(
    events: List[Dict[str, Any]],
    period_label: str = "recent period",
) -> Dict[str, Any]:
    """Section 5.3: Summarize events into business language with mandatory evidence links (zero hallucination)."""
    drops = [e for e in events if e.get("event_type") == "price_drop"]
    big_drops = [e for e in drops if e.get("delta_percent") is not None and abs(float(e["delta_percent"])) >= 10.0]
    increases = [e for e in events if e.get("event_type") == "price_increase"]
    oos = [e for e in events if e.get("event_type") == "stock_out"]
    restocks = [e for e in events if e.get("event_type") == "restocked"]
    variants = [e for e in events if e.get("event_type") == "variant_change"]
    new_skus = [e for e in events if e.get("event_type") == "product_added"]
    layout_issues = [e for e in events if e.get("event_type") in {"layout_changed", "extraction_failed"}]

    bullets: List[Dict[str, Any]] = []

    if drops:
        bullets.append(
            {
                "statement": f"Competitors reduced prices on {len(drops)} SKU(s) during {period_label} ({len(big_drops)} dropped by 10% or more).",
                "evidence_event_ids": [e["id"] for e in drops[:10]],
                "evidence_urls": list(dict.fromkeys(e["source_url"] for e in drops[:10])),
            }
        )
    if increases:
        bullets.append(
            {
                "statement": f"Competitors raised prices on {len(increases)} SKU(s) during {period_label}.",
                "evidence_event_ids": [e["id"] for e in increases[:10]],
                "evidence_urls": list(dict.fromkeys(e["source_url"] for e in increases[:10])),
            }
        )
    if oos:
        bullets.append(
            {
                "statement": f"{len(oos)} monitored SKU(s) went out of stock.",
                "evidence_event_ids": [e["id"] for e in oos[:10]],
                "evidence_urls": list(dict.fromkeys(e["source_url"] for e in oos[:10])),
            }
        )
    if restocks:
        bullets.append(
            {
                "statement": f"{len(restocks)} previously out-of-stock SKU(s) returned to stock.",
                "evidence_event_ids": [e["id"] for e in restocks[:10]],
                "evidence_urls": list(dict.fromkeys(e["source_url"] for e in restocks[:10])),
            }
        )
    if variants:
        bullets.append(
            {
                "statement": f"{len(variants)} product(s) had variant or bundle option updates.",
                "evidence_event_ids": [e["id"] for e in variants[:10]],
                "evidence_urls": list(dict.fromkeys(e["source_url"] for e in variants[:10])),
            }
        )
    if new_skus:
        bullets.append(
            {
                "statement": f"{len(new_skus)} new product(s) entered monitoring during {period_label}.",
                "evidence_event_ids": [e["id"] for e in new_skus[:10]],
                "evidence_urls": list(dict.fromkeys(e["source_url"] for e in new_skus[:10])),
            }
        )
    if layout_issues:
        bullets.append(
            {
                "statement": f"{len(layout_issues)} extraction or layout anomaly event(s) require parser review.",
                "evidence_event_ids": [e["id"] for e in layout_issues[:10]],
                "evidence_urls": list(dict.fromkeys(e["source_url"] for e in layout_issues[:10])),
            }
        )
    if not bullets:
        bullets.append(
            {
                "statement": f"No verified product changes were recorded during {period_label}.",
                "evidence_event_ids": [],
                "evidence_urls": [],
            }
        )

    return {
        "period": period_label,
        "total_events": len(events),
        "bullets": bullets,
        "grounding_policy": "All statements are derived strictly from verified change_events with source URLs; no uncollected causes are inferred.",
    }


def natural_language_query(db: ShelfSignalDB, workspace_id: str, question: str) -> Dict[str, Any]:
    """Section 5.4: Translate EN/ZH natural language questions into structured DB queries with filters & sources."""
    q = question.strip()
    ql = q.lower()

    # Extract lookback days (default 7 days)
    days_match = re.search(r"(\d+)\s*(?:天|日|days?|d\b)", ql)
    days = int(days_match.group(1)) if days_match else 7
    since_iso = (datetime.now(timezone.utc) - timedelta(days=days)).replace(microsecond=0).isoformat().replace("+00:00", "Z")

    # Extract percentage threshold (default 5%)
    pct_match = re.search(r"(\d+(?:\.\d+)?)\s*%", ql)
    pct_threshold = float(pct_match.group(1)) if pct_match else 5.0

    # Intent 1: Price drops over X%
    if any(k in ql for k in ("降价", "price drop", "dropped", "cheaper", "discount")):
        events = db.list_change_events(workspace_id, event_type="price_drop", since_iso=since_iso, limit=200)
        matched = [
            e
            for e in events
            if e.get("delta_percent") is not None and abs(float(e["delta_percent"])) >= pct_threshold
        ]
        return {
            "question": q,
            "intent": "price_drops_above_threshold",
            "applied_filters": {
                "workspace_id": workspace_id,
                "event_type": "price_drop",
                "min_drop_percent": pct_threshold,
                "since": since_iso,
            },
            "count": len(matched),
            "results": matched,
            "sources": list(dict.fromkeys(e["source_url"] for e in matched)),
        }

    # Intent 2: Out of stock products
    if any(k in ql for k in ("缺货", "out of stock", "stock out", "sold out", "oos")):
        events = db.list_change_events(workspace_id, event_type="stock_out", since_iso=since_iso, limit=200)
        obs = [o for o in db.list_observations(workspace_id, limit=500) if o.get("availability") == "out_of_stock"]
        return {
            "question": q,
            "intent": "out_of_stock_items",
            "applied_filters": {
                "workspace_id": workspace_id,
                "availability": "out_of_stock",
                "since": since_iso,
            },
            "count": len(events) or len(obs),
            "results": events if events else obs,
            "sources": list(dict.fromkeys(x["source_url"] for x in (events if events else obs))),
        }

    # Intent 3: Own products priced higher than matched competitors
    if any(k in ql for k in ("高于", "higher than", "more expensive", "overpriced")):
        monitors = db.list_monitors(workspace_id)
        own_prices: Dict[str, Dict[str, Any]] = {}
        comp_prices: List[Dict[str, Any]] = []
        for m in monitors:
            latest = db.list_observations(workspace_id, monitor_id=m["id"], limit=1)
            if not latest or latest[0]["price"] is None:
                continue
            item = latest[0]
            if m["is_own_store"]:
                own_prices[item["product_id"] or m["id"]] = item
            else:
                comp_prices.append(item)
        higher: List[Dict[str, Any]] = []
        for own in own_prices.values():
            same_cur = [c for c in comp_prices if c["currency"] == own["currency"] and c["price"] is not None]
            if same_cur and all(own["price"] > c["price"] for c in same_cur):
                higher.append(
                    {
                        "own_title": own["title"],
                        "own_price": own["price"],
                        "currency": own["currency"],
                        "highest_competitor_price": max(c["price"] for c in same_cur),
                        "source_url": own["source_url"],
                    }
                )
        return {
            "question": q,
            "intent": "own_priced_above_competitors",
            "applied_filters": {"workspace_id": workspace_id, "comparison": "own_price > all_competitors"},
            "count": len(higher),
            "results": higher,
            "sources": [h["source_url"] for h in higher],
        }

    # Intent 4: Newly added SKUs
    if any(k in ql for k in ("新增", "上新", "new sku", "new product", "added")):
        events = db.list_change_events(workspace_id, event_type="product_added", since_iso=since_iso, limit=200)
        return {
            "question": q,
            "intent": "new_products_added",
            "applied_filters": {"workspace_id": workspace_id, "event_type": "product_added", "since": since_iso},
            "count": len(events),
            "results": events,
            "sources": list(dict.fromkeys(e["source_url"] for e in events)),
        }

    # Fallback: return recent verified change events
    events = db.list_change_events(workspace_id, since_iso=since_iso, limit=50)
    return {
        "question": q,
        "intent": "recent_change_events",
        "applied_filters": {"workspace_id": workspace_id, "since": since_iso},
        "count": len(events),
        "results": events,
        "sources": list(dict.fromkeys(e["source_url"] for e in events)),
    }
