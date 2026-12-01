"""MAP (Minimum Advertised Price) compliance monitoring for brands.

A brand lists its MAP prices per product and its authorised sellers. Every price ShelfSignal
observes on a reseller page is checked against that policy:

- advertised violation: the advertised price is below MAP (minus an optional tolerance);
- promotion violation: the advertised price respects MAP, but a coupon / "extra % off" / BOGO
  shown on the page brings the effective unit price below MAP. Many policies count this too;
  it is reported separately so the brand can decide;
- unauthorised seller: any listing of a MAP product on a domain not in the authorised list.

Violations carry the evidence an enforcement email needs (URL, time, price seen, snapshot id),
sellers are ranked by how many distinct days they violated in the window, and notice letters
escalate from first notice to final notice.
"""
from __future__ import annotations

import json
from collections import defaultdict
from dataclasses import asdict, dataclass, field
from datetime import datetime, timedelta, timezone
from pathlib import Path
from typing import Any, Dict, Iterable, List, Optional

from shelfsignal.parser.landed_price import compute_landed_price
from shelfsignal.schema.models import ChangeEvent, ChangeEventType, Severity


@dataclass
class MapItem:
    map_price: float
    sku: Optional[str] = None
    gtin: Optional[str] = None
    title_contains: Optional[str] = None
    currency: str = "USD"
    name: Optional[str] = None

    def label(self) -> str:
        return self.name or self.sku or self.gtin or self.title_contains or "product"


@dataclass
class MapPolicy:
    brand: str
    items: List[MapItem]
    authorized_sellers: List[str] = field(default_factory=list)
    tolerance_pct: float = 0.0
    check_promotions: bool = True
    contact: str = ""

    @classmethod
    def from_dict(cls, data: Dict[str, Any]) -> "MapPolicy":
        items = []
        for raw in data.get("items", []):
            if "map_price" not in raw:
                raise ValueError(f"MAP item {raw!r} needs a map_price")
            if not any(raw.get(k) for k in ("sku", "gtin", "title_contains")):
                raise ValueError(f"MAP item {raw!r} needs sku, gtin or title_contains to match listings")
            items.append(MapItem(**{k: raw[k] for k in ("map_price", "sku", "gtin", "title_contains", "currency", "name") if k in raw}))
        if not items:
            raise ValueError("MAP policy has no items")
        return cls(
            brand=str(data.get("brand", "")),
            items=items,
            authorized_sellers=[_domain(d) for d in data.get("authorized_sellers", [])],
            tolerance_pct=float(data.get("tolerance_pct", 0.0)),
            check_promotions=bool(data.get("check_promotions", True)),
            contact=str(data.get("contact", "")),
        )

    @classmethod
    def from_file(cls, path: str | Path) -> "MapPolicy":
        text = Path(path).read_text(encoding="utf-8")
        if str(path).lower().endswith((".yaml", ".yml")):
            import yaml

            data = yaml.safe_load(text)
        else:
            data = json.loads(text)
        return cls.from_dict(data or {})

    def match(self, obs: Dict[str, Any]) -> Optional[MapItem]:
        gtin = str(obs.get("gtin") or "").strip()
        sku = str(obs.get("sku") or "").strip().casefold()
        title = str(obs.get("title") or "").casefold()
        for item in self.items:
            if item.gtin and gtin and item.gtin.strip() == gtin:
                return item
        for item in self.items:
            if item.sku and sku and item.sku.strip().casefold() == sku:
                return item
        for item in self.items:
            if item.title_contains and item.title_contains.casefold() in title:
                return item
        return None

    def is_authorized(self, domain: str) -> bool:
        d = _domain(domain)
        return any(d == a or d.endswith("." + a) for a in self.authorized_sellers)


def _domain(value: str) -> str:
    v = str(value or "").strip().lower()
    if "://" in v:
        v = v.split("://", 1)[1]
    v = v.split("/", 1)[0]
    return v[4:] if v.startswith("www.") else v


@dataclass
class MapViolation:
    seller: str
    url: str
    product: str
    map_price: float
    advertised_price: float
    effective_price: float
    gap_amount: float
    gap_pct: float
    kind: str  # "advertised" | "promotion"
    authorized: bool
    currency: str
    observed_at: str
    snapshot_id: Optional[str] = None
    promotion_text: Optional[str] = None
    monitor_id: Optional[str] = None
    product_id: Optional[str] = None

    def to_dict(self) -> Dict[str, Any]:
        return asdict(self)


def evaluate_observation(obs: Dict[str, Any], policy: MapPolicy) -> Optional[MapViolation]:
    """Return a violation for one observation row (product_observations), or None."""
    item = policy.match(obs)
    price = obs.get("price")
    if item is None or price is None:
        return None
    currency = (obs.get("currency") or item.currency or "USD").upper()
    if item.currency and currency != item.currency.upper():
        return None  # different market; compare like with like
    price = float(price)
    floor = item.map_price * (1 - policy.tolerance_pct / 100.0)
    kind = None
    effective = price
    if price < floor - 1e-9:
        kind = "advertised"
    elif policy.check_promotions and obs.get("promotion_text"):
        lp = compute_landed_price(price, currency, obs.get("promotion_text"), None)
        if lp is not None and lp.effective_unit_price < floor - 1e-9:
            kind = "promotion"
            effective = lp.effective_unit_price
    if kind is None:
        return None
    compared = price if kind == "advertised" else effective
    gap = round(item.map_price - compared, 2)
    return MapViolation(
        seller=_domain(obs.get("site_domain") or obs.get("source_url") or ""),
        url=str(obs.get("source_url") or ""),
        product=item.label(),
        map_price=item.map_price,
        advertised_price=price,
        effective_price=round(effective, 2),
        gap_amount=gap,
        gap_pct=round(100.0 * gap / item.map_price, 2) if item.map_price else 0.0,
        kind=kind,
        authorized=policy.is_authorized(obs.get("site_domain") or obs.get("source_url") or ""),
        currency=currency,
        observed_at=str(obs.get("collected_at") or ""),
        snapshot_id=obs.get("snapshot_id"),
        promotion_text=obs.get("promotion_text"),
        monitor_id=obs.get("monitor_id"),
        product_id=obs.get("product_id"),
    )


def evaluate_observations(observations: Iterable[Dict[str, Any]], policy: MapPolicy) -> List[MapViolation]:
    """All violations, newest first."""
    out = [v for v in (evaluate_observation(o, policy) for o in observations) if v is not None]
    return sorted(out, key=lambda v: v.observed_at, reverse=True)


def current_violations(observations: Iterable[Dict[str, Any]], policy: MapPolicy) -> List[MapViolation]:
    """Only listings whose latest observation is in violation (a seller who fixed the price drops out)."""
    latest: Dict[str, Dict[str, Any]] = {}
    for o in observations:
        url = str(o.get("source_url") or "")
        if url and (url not in latest or str(o.get("collected_at") or "") > str(latest[url].get("collected_at") or "")):
            latest[url] = o
    return evaluate_observations(latest.values(), policy)


ESCALATION = {1: "first_notice", 2: "second_notice"}


def seller_report(violations: List[MapViolation], policy: MapPolicy, window_days: int = 90, now: Optional[datetime] = None) -> List[Dict[str, Any]]:
    """Per-seller summary: distinct violation days in the window decide the escalation level."""
    now = now or datetime.now(timezone.utc)
    since = (now - timedelta(days=window_days)).isoformat()
    by_seller: Dict[str, List[MapViolation]] = defaultdict(list)
    for v in violations:
        if not v.observed_at or v.observed_at >= since:
            by_seller[v.seller].append(v)
    rows = []
    for seller, vs in by_seller.items():
        days = sorted({v.observed_at[:10] for v in vs if v.observed_at})
        authorized = policy.is_authorized(seller)
        level = ESCALATION.get(len(days), "final_notice") if authorized else "unauthorized_seller"
        rows.append({
            "seller": seller,
            "authorized": authorized,
            "violation_days": len(days),
            "first_seen": days[0] if days else None,
            "last_seen": days[-1] if days else None,
            "products": sorted({v.product for v in vs}),
            "worst_gap_pct": max(v.gap_pct for v in vs),
            "escalation": level,
        })
    return sorted(rows, key=lambda r: (-r["violation_days"], -r["worst_gap_pct"], r["seller"]))


_NOTICE_OPENING = {
    "first_notice": "This is a courtesy notice under our Minimum Advertised Price (MAP) policy.",
    "second_notice": "This is a second notice. We previously informed you that listings on your site did not follow our MAP policy.",
    "final_notice": "This is a final notice. Listings on your site have repeatedly been advertised below our MAP policy.",
    "unauthorized_seller": "Our records show that you are not an authorised reseller of these products, but they are listed on your site.",
}
_NOTICE_ASK = {
    "first_notice": "Please update the advertised prices within 48 hours.",
    "second_notice": "Please update the advertised prices within 24 hours. Continued violations may affect your account.",
    "final_notice": "Please update the advertised prices within 24 hours. If the violations continue we will suspend supply under the policy.",
    "unauthorized_seller": "Please remove these listings or contact us about becoming an authorised reseller.",
}


def render_notice(seller: Dict[str, Any], violations: List[MapViolation], policy: MapPolicy) -> str:
    """Plain-text notice letter with an evidence table, ready to review and send."""
    level = seller["escalation"]
    mine = [v for v in violations if v.seller == seller["seller"]]
    lines = [
        f"Subject: {policy.brand or 'Brand'} MAP policy: {level.replace('_', ' ')} for {seller['seller']}",
        "",
        f"Hello {seller['seller']} team,",
        "",
        _NOTICE_OPENING[level],
        "",
        "Listings found:",
        "",
    ]
    for v in sorted(mine, key=lambda x: x.observed_at, reverse=True)[:20]:
        how = f"advertised at {v.currency} {v.advertised_price:.2f}" if v.kind == "advertised" else f"advertised at {v.currency} {v.advertised_price:.2f}, effectively {v.currency} {v.effective_price:.2f} with \"{v.promotion_text}\""
        lines.append(f"- {v.product}: MAP {v.currency} {v.map_price:.2f}, {how} ({v.gap_pct:.1f}% below) on {v.observed_at[:16].replace('T', ' ')} UTC")
        lines.append(f"  {v.url}" + (f" (evidence snapshot {v.snapshot_id})" if v.snapshot_id else ""))
    lines += ["", _NOTICE_ASK[level], "", "Thank you,", policy.brand or "", policy.contact or ""]
    return "\n".join(lines).rstrip() + "\n"


def violation_to_event(v: MapViolation, workspace_id: str) -> ChangeEvent:
    """Turn a violation into a ChangeEvent so the existing alert rules (Slack, webhook, email) deliver it."""
    what = "below MAP" if v.kind == "advertised" else "below MAP after an on-page promotion"
    return ChangeEvent(
        workspace_id=workspace_id,
        monitor_id=v.monitor_id,
        product_id=v.product_id,
        source_url=v.url,
        site_domain=v.seller,
        product_title=v.product,
        event_type=ChangeEventType.MAP_VIOLATION,
        field_name="price",
        old_value=v.map_price,
        new_value=v.effective_price if v.kind == "promotion" else v.advertised_price,
        delta_amount=-v.gap_amount,
        delta_percent=-v.gap_pct,
        currency=v.currency,
        severity=Severity.HIGH if v.gap_pct >= 10 or not v.authorized else Severity.MEDIUM,
        business_summary=f"{v.seller} lists {v.product} {v.gap_pct:.1f}% {what} ({v.currency} {v.advertised_price:.2f} vs MAP {v.currency} {v.map_price:.2f}).",
        after_snapshot_id=v.snapshot_id,
        confidence=1.0,
    )
