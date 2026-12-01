"""Deterministic Margin Defense & Action Decision Engine (v0.5.0).

Turns competitive price/stock signals + SKU unit economics (COGS, fees, fulfillment,
margin floor) into verifiable, non-hallucinated pricing & merchandising actions.
"""

from __future__ import annotations

from dataclasses import dataclass, field
from decimal import ROUND_CEILING, Decimal
from enum import Enum
from typing import Any, Dict, List, Optional

from shelfsignal.schema.models import AvailabilityStatus


class RecommendedAction(str, Enum):
    CAPTURE_OOS_DEMAND = "capture_oos_demand"
    HOLD_PRICE = "hold_price"
    MATCH_PRICE = "match_price"
    LAUNCH_VOUCHER_OR_BUNDLE = "launch_voucher_or_bundle"
    REVIEW_COST_STRUCTURE = "review_cost_structure"


@dataclass
class SkuEconomics:
    own_price: float
    cogs: float
    platform_fee_pct: float = 3.0
    fulfillment_cost: float = 0.0
    min_margin_pct: float = 20.0
    currency: str = "USD"


@dataclass
class MarginDefenseDecision:
    recommended_action: RecommendedAction
    currency: str
    own_price: float
    competitor_effective_price: Optional[float]
    competitor_availability: str
    current_net_profit: float
    current_margin_pct: float
    margin_floor_pct: float
    floor_price: float
    match_net_profit: Optional[float]
    match_margin_pct: Optional[float]
    breaches_margin_floor: bool
    suggested_price: float
    max_safe_voucher: float
    rationale: str
    webhook_action_payload: Dict[str, Any] = field(default_factory=dict)

    def to_dict(self) -> Dict[str, Any]:
        return {
            "recommended_action": self.recommended_action.value,
            "currency": self.currency,
            "own_price": self.own_price,
            "competitor_effective_price": self.competitor_effective_price,
            "competitor_availability": self.competitor_availability,
            "current_net_profit": self.current_net_profit,
            "current_margin_pct": self.current_margin_pct,
            "margin_floor_pct": self.margin_floor_pct,
            "floor_price": self.floor_price,
            "match_net_profit": self.match_net_profit,
            "match_margin_pct": self.match_margin_pct,
            "breaches_margin_floor": self.breaches_margin_floor,
            "suggested_price": self.suggested_price,
            "max_safe_voucher": self.max_safe_voucher,
            "rationale": self.rationale,
            "webhook_action_payload": self.webhook_action_payload,
        }


def compute_net_profit_and_margin(
    price: float,
    cogs: float,
    platform_fee_pct: float,
    fulfillment_cost: float,
) -> tuple[float, float]:
    """Return (net_profit, net_margin_pct) for a given selling price."""
    if price <= 0:
        raise ValueError("price must be > 0")
    net_revenue = price * (1.0 - (platform_fee_pct / 100.0))
    profit = net_revenue - cogs - fulfillment_cost
    margin_pct = (profit / price) * 100.0
    return round(profit, 2), round(margin_pct, 2)


def compute_margin_floor_price(
    cogs: float,
    platform_fee_pct: float,
    fulfillment_cost: float,
    min_margin_pct: float,
) -> float:
    """Compute the minimum selling price, in whole cents, that still keeps min_margin_pct.

    Rounded up, never to the nearest cent: rounding 18.1818 down to 18.18 would sell below the floor.
    """
    denom = 1.0 - (platform_fee_pct / 100.0) - (min_margin_pct / 100.0)
    if denom <= 0.01:
        raise ValueError("platform_fee_pct + min_margin_pct must be < 99%")
    exact = (cogs + fulfillment_cost) / denom
    # round(..., 6) drops float noise first, so an exact 20.00 is not pushed up to 20.01
    return float(Decimal(repr(round(exact, 6))).quantize(Decimal("0.01"), rounding=ROUND_CEILING))


def evaluate_margin_defense(
    econ: SkuEconomics,
    competitor_price: Optional[float],
    competitor_availability: str = AvailabilityStatus.IN_STOCK.value,
    competitor_landed_price: Optional[float] = None,
    competitor_domain: str = "competitor",
    product_title: str = "SKU",
) -> MarginDefenseDecision:
    """Evaluate deterministic profit-preserving action against a competitor price/stock signal."""
    if econ.own_price <= 0 or econ.cogs < 0:
        raise ValueError("own_price must be > 0 and cogs >= 0")

    curr_profit, curr_margin = compute_net_profit_and_margin(
        econ.own_price, econ.cogs, econ.platform_fee_pct, econ.fulfillment_cost
    )
    floor_price = compute_margin_floor_price(
        econ.cogs, econ.platform_fee_pct, econ.fulfillment_cost, econ.min_margin_pct
    )
    max_safe_voucher = round(max(0.0, econ.own_price - floor_price), 2)

    comp_eff = competitor_landed_price if (competitor_landed_price and competitor_landed_price > 0) else competitor_price
    comp_avail = (competitor_availability or AvailabilityStatus.UNKNOWN.value).lower()

    match_profit: Optional[float] = None
    match_margin: Optional[float] = None
    breaches_floor = False
    if comp_eff is not None and comp_eff > 0:
        match_profit, match_margin = compute_net_profit_and_margin(
            comp_eff, econ.cogs, econ.platform_fee_pct, econ.fulfillment_cost
        )
        breaches_floor = match_margin < econ.min_margin_pct

    # Decision tree (100% deterministic, zero LLM guesswork)
    if curr_margin < econ.min_margin_pct:
        action = RecommendedAction.REVIEW_COST_STRUCTURE
        suggested_price = floor_price
        rationale = (
            f"Current price ({econ.currency} {econ.own_price:.2f}) yields {curr_margin:.1f}% margin, "
            f"already below your {econ.min_margin_pct:.1f}% floor. Raise price to at least {econ.currency} {floor_price:.2f} or lower COGS/fulfillment."
        )
    elif comp_avail == AvailabilityStatus.OUT_OF_STOCK.value:
        action = RecommendedAction.CAPTURE_OOS_DEMAND
        suggested_price = round(econ.own_price, 2)
        rationale = (
            f"{competitor_domain} is currently OUT OF STOCK on {product_title}. "
            f"Do NOT discount; hold {econ.currency} {econ.own_price:.2f} (net margin {curr_margin:.1f}%) and shift ad budget to capture displaced buyers."
        )
    elif comp_eff is None or comp_eff >= econ.own_price:
        action = RecommendedAction.HOLD_PRICE
        suggested_price = round(econ.own_price, 2)
        comp_str = f"{econ.currency} {comp_eff:.2f}" if comp_eff else "N/A"
        rationale = (
            f"Your price ({econ.currency} {econ.own_price:.2f}) is already competitive vs {competitor_domain} ({comp_str}). "
            f"Hold price to protect {curr_margin:.1f}% net margin ({econ.currency} {curr_profit:.2f}/unit)."
        )
    elif not breaches_floor:
        action = RecommendedAction.MATCH_PRICE
        suggested_price = round(comp_eff, 2)
        rationale = (
            f"{competitor_domain} undercut you at {econ.currency} {comp_eff:.2f}. "
            f"Matching keeps net margin at {match_margin:.1f}% ({econ.currency} {match_profit:.2f}/unit), safely above your {econ.min_margin_pct:.1f}% floor."
        )
    else:
        action = RecommendedAction.LAUNCH_VOUCHER_OR_BUNDLE
        suggested_price = floor_price
        rationale = (
            f"Matching {competitor_domain} at {econ.currency} {comp_eff:.2f} would drop net margin from {curr_margin:.1f}% to {match_margin:.1f}% "
            f"(breaching your {econ.min_margin_pct:.1f}% floor at {econ.currency} {floor_price:.2f}). "
            f"Keep list price at {econ.currency} {econ.own_price:.2f} and counter with up to a {econ.currency} {max_safe_voucher:.2f} targeted voucher or bundle."
        )

    webhook_payload = {
        "schema": "shelfsignal.action.v1",
        "action": action.value,
        "product_title": product_title,
        "competitor_domain": competitor_domain,
        "currency": econ.currency,
        "current_price": econ.own_price,
        "suggested_price": suggested_price,
        "max_safe_voucher": max_safe_voucher,
        "requires_human_approval": True,
    }

    return MarginDefenseDecision(
        recommended_action=action,
        currency=econ.currency,
        own_price=round(econ.own_price, 2),
        competitor_effective_price=round(comp_eff, 2) if comp_eff is not None else None,
        competitor_availability=comp_avail,
        current_net_profit=curr_profit,
        current_margin_pct=curr_margin,
        margin_floor_pct=econ.min_margin_pct,
        floor_price=floor_price,
        match_net_profit=match_profit,
        match_margin_pct=match_margin,
        breaches_margin_floor=breaches_floor,
        suggested_price=suggested_price,
        max_safe_voucher=max_safe_voucher,
        rationale=rationale,
        webhook_action_payload=webhook_payload,
    )
