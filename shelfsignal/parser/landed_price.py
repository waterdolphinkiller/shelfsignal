"""Effective Landed Price calculator (US-first USD + international shipping thresholds, vouchers, Subscribe & Save & BOGO)."""

from __future__ import annotations

import re
from dataclasses import dataclass, field
from typing import Any, Dict, Optional

from shelfsignal.parser.normalizer import parse_number_string

FREE_SHIPPING_THRESHOLD_RE = re.compile(
    r"(?:free\s*(?:\d-day\s*)?(?:shipping|delivery)\s*(?:over|above|on\s*orders?\s*(?:over|above)?|for\s*orders?\s*(?:over|above)?|from)?|"
    r"penghantaran\s*percuma\s*(?:untuk\s*pesanan|melebihi|atas)?|"
    r"满)\s*(?:US\$|\$|RM|MYR|S\$|SGD|Rp\.?)?\s*(\d+(?:[.,]\d+)?)",
    re.IGNORECASE,
)

FLAT_SHIPPING_RE = re.compile(
    r"(?:(?:shipping|delivery|flat[- ]rate\s*shipping|postage|运费|邮费)\s*[:：]?\s*(?:US\$|\$|RM|MYR|S\$|SGD)?\s*(\d+(?:[.,]\d+)?)|"
    r"(?:US\$|\$|RM|MYR|S\$|SGD)\s*(\d+(?:[.,]\d+)?)\s*(?:flat(?:[- ]rate)?\s*)?(?:shipping|delivery))",
    re.IGNORECASE,
)

FREE_SHIPPING_UNCONDITIONAL_RE = re.compile(
    r"\b(free\s+(?:\d-day\s+)?shipping|free\s+delivery|penghantaran\s+percuma)\b|全场包邮|免运费|包邮",
    re.IGNORECASE,
)

MIN_SPEND_OFF_RE = re.compile(
    r"(?:(?:满|spend\s*|min\.?\s*spend\s*)(?:US\$|\$|RM|MYR|S\$|SGD)?\s*(\d+(?:[.,]\d+)?)\s*(?:减|立减|off|get|save)\s*(?:US\$|\$|RM|MYR|S\$|SGD)?\s*(\d+(?:[.,]\d+)?)|"
    r"(?:US\$|\$|RM|MYR|S\$|SGD)\s*(\d+(?:[.,]\d+)?)\s*off\s*(?:orders?\s*(?:over|of)?\s*)?(?:US\$|\$|RM|MYR|S\$|SGD)\s*(\d+(?:[.,]\d+)?)\+?)",
    re.IGNORECASE,
)

FLAT_OFF_RE = re.compile(
    r"(?:(?:voucher|coupon|extra|jimat|save|立减|减)\s*(?:US\$|\$|RM|MYR|S\$|SGD)\s*(\d+(?:[.,]\d+)?)(?![\d.,]|\s*%)|"
    r"(?:立减|减)\s*(\d+(?:[.,]\d+)?)(?![\d.,]|\s*%)|"
    r"(?:US\$|\$|RM|MYR|S\$|SGD)\s*(\d+(?:[.,]\d+)?)\s*off\b)",
    re.IGNORECASE,
)

EXTRA_PCT_OFF_RE = re.compile(
    r"(?:extra|voucher|coupon|code|promo)\s*(\d+(?:\.\d+)?)\s*%\s*(?:off)?",
    re.IGNORECASE,
)

SUBSCRIBE_SAVE_RE = re.compile(
    r"subscribe\s*(?:&|and)\s*save\s*(\d+(?:\.\d+)?)\s*%",
    re.IGNORECASE,
)

BOGO_PCT_RE = re.compile(
    r"(?:bogo|buy\s*1\s*get\s*1)\s*(\d+(?:\.\d+)?)\s*%\s*off",
    re.IGNORECASE,
)

BOGO_FREE_RE = re.compile(
    r"(?:buy\s*(\d+)\s*(?:get|free)\s*(\d+)(?:\s*free)?|买\s*(\d+)\s*送\s*(\d+))",
    re.IGNORECASE,
)

DEFAULT_ESTIMATED_SHIPPING: Dict[str, float] = {
    "USD": 6.99,
    "MYR": 8.0,
    "SGD": 4.0,
    "CNY": 10.0,
    "GBP": 4.99,
    "EUR": 5.99,
}


@dataclass
class LandedPriceResult:
    list_price: float
    currency: str
    effective_unit_price: float
    estimated_shipping_fee: float
    effective_landed_price: float
    free_shipping_threshold: Optional[float] = None
    promo_savings_per_unit: float = 0.0
    bundle_effective_unit_price: Optional[float] = None
    subscribe_save_unit_price: Optional[float] = None
    breakdown: Dict[str, Any] = field(default_factory=dict)

    def to_dict(self) -> Dict[str, Any]:
        return {
            "list_price": self.list_price,
            "currency": self.currency,
            "effective_unit_price": self.effective_unit_price,
            "estimated_shipping_fee": self.estimated_shipping_fee,
            "effective_landed_price": self.effective_landed_price,
            "free_shipping_threshold": self.free_shipping_threshold,
            "promo_savings_per_unit": self.promo_savings_per_unit,
            "bundle_effective_unit_price": self.bundle_effective_unit_price,
            "subscribe_save_unit_price": self.subscribe_save_unit_price,
            "breakdown": self.breakdown,
        }


def compute_landed_price(
    price: Optional[float],
    currency: Optional[str] = "USD",
    promotion_text: Optional[str] = None,
    shipping_text: Optional[str] = None,
    default_shipping_fee: Optional[float] = None,
) -> Optional[LandedPriceResult]:
    """Calculate transparent effective landed price for qty=1 plus BOGO & Subscribe-and-Save unit prices."""
    if price is None or price <= 0:
        return None

    cur = (currency or "USD").upper()
    promo = promotion_text or ""
    ship = shipping_text or ""
    breakdown: Dict[str, Any] = {"base_price": price}

    promo_savings = 0.0
    bundle_unit: Optional[float] = None
    sub_save_unit: Optional[float] = None

    # US Subscribe & Save (e.g. "Subscribe & Save 15%")
    sub_m = SUBSCRIBE_SAVE_RE.search(promo)
    if sub_m:
        sub_pct = float(sub_m.group(1))
        if 0 < sub_pct < 90:
            sub_save_unit = round(price * (1.0 - sub_pct / 100.0), 2)
            breakdown["subscribe_and_save_pct"] = sub_pct

    # US BOGO % off (e.g. "BOGO 50% off" -> 2nd unit 50% off -> avg 25% off per unit)
    bogo_pct_m = BOGO_PCT_RE.search(promo)
    if bogo_pct_m:
        second_off = float(bogo_pct_m.group(1))
        if 0 < second_off <= 100:
            bundle_unit = round((price + price * (1.0 - second_off / 100.0)) / 2.0, 2)
            breakdown["bogo_pct_off"] = second_off
    else:
        bogo_m = BOGO_FREE_RE.search(promo)
        if bogo_m:
            buy_n = int(bogo_m.group(1) or bogo_m.group(3))
            free_n = int(bogo_m.group(2) or bogo_m.group(4))
            if buy_n > 0 and free_n > 0:
                bundle_unit = round((price * buy_n) / (buy_n + free_n), 2)
                breakdown["bogo"] = f"buy_{buy_n}_free_{free_n}"

    min_m = MIN_SPEND_OFF_RE.search(promo)
    if min_m:
        if min_m.group(1) and min_m.group(2):
            min_spend = parse_number_string(min_m.group(1)) or 0.0
            off_amt = parse_number_string(min_m.group(2)) or 0.0
        else:
            off_amt = parse_number_string(min_m.group(3)) or 0.0
            min_spend = parse_number_string(min_m.group(4)) or 0.0
        breakdown["min_spend_promo"] = {"min_spend": min_spend, "discount": off_amt}
        if price >= min_spend and off_amt < price:
            promo_savings = max(promo_savings, off_amt)
    else:
        flat_m = FLAT_OFF_RE.search(promo)
        if flat_m:
            raw_off = flat_m.group(1) or flat_m.group(2) or flat_m.group(3)
            off_amt = parse_number_string(raw_off) or 0.0
            if 0 < off_amt < price:
                promo_savings = max(promo_savings, off_amt)
                breakdown["voucher_flat_off"] = off_amt

    pct_m = EXTRA_PCT_OFF_RE.search(promo)
    if pct_m:
        pct = float(pct_m.group(1))
        if 0 < pct < 90:
            pct_save = round(price * (pct / 100.0), 2)
            promo_savings = max(promo_savings, pct_save)
            breakdown["extra_voucher_pct"] = pct

    eff_unit = round(max(0.01, price - promo_savings), 2)

    free_threshold: Optional[float] = None
    est_shipping = 0.0

    thresh_m = FREE_SHIPPING_THRESHOLD_RE.search(ship)
    if thresh_m:
        free_threshold = parse_number_string(thresh_m.group(1))
        breakdown["free_shipping_threshold"] = free_threshold
        if free_threshold is not None and eff_unit >= free_threshold:
            est_shipping = 0.0
            breakdown["shipping_rule"] = "free_threshold_met"
        else:
            est_shipping = (
                default_shipping_fee
                if default_shipping_fee is not None
                else DEFAULT_ESTIMATED_SHIPPING.get(cur, 6.99)
            )
            breakdown["shipping_rule"] = "below_free_threshold_estimated_fee"
    else:
        flat_ship_m = FLAT_SHIPPING_RE.search(ship)
        if flat_ship_m:
            raw_s = flat_ship_m.group(1) or flat_ship_m.group(2)
            est_shipping = parse_number_string(raw_s) or 0.0
            breakdown["shipping_rule"] = "explicit_flat_shipping"
        elif FREE_SHIPPING_UNCONDITIONAL_RE.search(ship):
            est_shipping = 0.0
            breakdown["shipping_rule"] = "unconditional_free_shipping"
        else:
            est_shipping = 0.0
            breakdown["shipping_rule"] = "shipping_unspecified"

    landed = round(eff_unit + est_shipping, 2)
    return LandedPriceResult(
        list_price=round(price, 2),
        currency=cur,
        effective_unit_price=eff_unit,
        estimated_shipping_fee=round(est_shipping, 2),
        effective_landed_price=landed,
        free_shipping_threshold=free_threshold,
        promo_savings_per_unit=round(promo_savings, 2),
        bundle_effective_unit_price=bundle_unit,
        subscribe_save_unit_price=sub_save_unit,
        breakdown=breakdown,
    )
