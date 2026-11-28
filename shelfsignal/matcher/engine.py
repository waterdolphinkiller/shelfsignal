"""Multi-signal cross-site product matching engine (GTIN/SKU/Brand/Spec/Title)."""

from __future__ import annotations

from typing import Any, Dict, Optional

from shelfsignal.parser.normalizer import normalize_specs
from shelfsignal.schema.models import (
    MatchLevel,
    MatchReviewStatus,
    ProductMatchResult,
    ProductObservation,
)


def _norm_code(val: Optional[str]) -> Optional[str]:
    if not val:
        return None
    cleaned = "".join(ch for ch in val.strip().upper() if ch.isalnum())
    return cleaned or None


def _jaccard(a: set[str], b: set[str]) -> float:
    if not a or not b:
        return 0.0
    inter = len(a & b)
    union = len(a | b)
    return inter / union if union else 0.0


def match_products(
    left: ProductObservation,
    right: ProductObservation,
    left_id: Optional[str] = None,
    right_id: Optional[str] = None,
) -> ProductMatchResult:
    """Evaluate whether two product observations represent the same physical SKU & spec."""
    lid = left_id or left.observation_id
    rid = right_id or right.observation_id

    signals: Dict[str, Any] = {}
    reasons: list[str] = []

    # 1. Standard identifiers (GTIN / EAN / UPC / MPN)
    l_gtin, r_gtin = _norm_code(left.gtin), _norm_code(right.gtin)
    if l_gtin and r_gtin:
        if l_gtin == r_gtin:
            signals["gtin_match"] = True
            return ProductMatchResult(
                left_product_id=lid,
                right_product_id=rid,
                level=MatchLevel.EXACT,
                score=0.99,
                signals=signals,
                review_status=MatchReviewStatus.PENDING,
                reason=f"Exact standard identifier match (GTIN/EAN={l_gtin})",
                auto_price_compare_allowed=True,
            )
        signals["gtin_mismatch"] = True
        reasons.append(f"GTIN mismatch ({l_gtin} vs {r_gtin})")

    l_mpn, r_mpn = _norm_code(left.mpn), _norm_code(right.mpn)
    mpn_match = bool(l_mpn and r_mpn and l_mpn == r_mpn)
    if mpn_match:
        signals["mpn_match"] = True

    # 2. Brand + SKU comparison
    l_brand = (left.brand or "").strip().lower()
    r_brand = (right.brand or "").strip().lower()
    brand_match: Optional[bool] = None
    if l_brand and r_brand:
        brand_match = (l_brand == r_brand) or (l_brand in r_brand) or (r_brand in l_brand)
        signals["brand_match"] = brand_match

    l_sku, r_sku = _norm_code(left.sku), _norm_code(right.sku)
    sku_match = bool(l_sku and r_sku and l_sku == r_sku)
    if sku_match:
        signals["sku_match"] = True

    # 3. Spec, volume, pack count & bundle compatibility (CRITICAL guardrail)
    l_spec = left.normalized_spec if left.normalized_spec.canonical_tokens else normalize_specs(left.title, left.variant)
    r_spec = right.normalized_spec if right.normalized_spec.canonical_tokens else normalize_specs(right.title, right.variant)

    spec_conflict = False
    spec_bonus = 0.0

    # Pack count / bundle mismatch must block Exact/Likely match!
    if l_spec.pack_count != r_spec.pack_count or l_spec.is_bundle != r_spec.is_bundle:
        spec_conflict = True
        signals["pack_or_bundle_conflict"] = f"{l_spec.pack_count}pk vs {r_spec.pack_count}pk"
        reasons.append(f"Pack/bundle mismatch ({l_spec.pack_count} vs {r_spec.pack_count})")

    # Quantity/capacity mismatch (e.g. 500ml vs 1000ml)
    if (
        l_spec.quantity_value is not None
        and r_spec.quantity_value is not None
        and l_spec.quantity_unit == r_spec.quantity_unit
    ):
        ratio = min(l_spec.quantity_value, r_spec.quantity_value) / max(l_spec.quantity_value, r_spec.quantity_value)
        if ratio < 0.95:
            spec_conflict = True
            signals["quantity_conflict"] = (
                f"{l_spec.quantity_value}{l_spec.quantity_unit} vs {r_spec.quantity_value}{r_spec.quantity_unit}"
            )
            reasons.append(f"Quantity/size mismatch ({signals['quantity_conflict']})")
        else:
            spec_bonus += 0.18
            signals["quantity_match"] = f"{l_spec.quantity_value}{l_spec.quantity_unit}"

    if l_spec.color and r_spec.color and l_spec.color != r_spec.color:
        signals["color_diff"] = f"{l_spec.color} vs {r_spec.color}"
        reasons.append(f"Color differs ({l_spec.color} vs {r_spec.color})")

    if l_spec.size and r_spec.size and l_spec.size != r_spec.size:
        spec_conflict = True
        signals["size_conflict"] = f"{l_spec.size} vs {r_spec.size}"
        reasons.append(f"Size mismatch ({l_spec.size} vs {r_spec.size})")

    # 4. Title & category token similarity
    title_sim = _jaccard(set(l_spec.canonical_tokens), set(r_spec.canonical_tokens))
    signals["title_token_similarity"] = round(title_sim, 3)

    cat_bonus = 0.0
    if left.category and right.category:
        if left.category.strip().lower() == right.category.strip().lower():
            cat_bonus = 0.06
            signals["category_match"] = True

    # Aggregate weighted score
    score = title_sim * 0.55 + spec_bonus + cat_bonus
    if brand_match is True:
        score += 0.16
    elif brand_match is False:
        score -= 0.28
        reasons.append(f"Brand mismatch ({left.brand} vs {right.brand})")

    if sku_match and not spec_conflict:
        score = max(score, 0.92 if brand_match is not False else 0.80)
    if mpn_match and not spec_conflict:
        score = max(score, 0.94)

    if signals.get("gtin_mismatch"):
        score = min(score, 0.25)
    if spec_conflict:
        # Never allow Exact or Likely match when physical size/pack/bundle differs
        score = min(score, 0.42)

    score = round(max(0.0, min(1.0, score)), 3)

    if score >= 0.88 and not spec_conflict:
        level = MatchLevel.EXACT
        auto_ok = True
        summary = "High-confidence product & spec match"
    elif score >= 0.70 and not spec_conflict:
        level = MatchLevel.LIKELY
        auto_ok = True
        summary = "Strong similarity across brand, title, and specs; review recommended"
    elif score >= 0.45:
        level = MatchLevel.POSSIBLE
        auto_ok = False
        summary = "Candidate match only; excluded from automatic price comparison until confirmed"
    else:
        level = MatchLevel.NOT_MATCH
        auto_ok = False
        summary = "Different product or incompatible pack/size specification"

    if reasons:
        summary = f"{summary} ({'; '.join(reasons)})"

    return ProductMatchResult(
        left_product_id=lid,
        right_product_id=rid,
        level=level,
        score=score,
        signals=signals,
        review_status=MatchReviewStatus.PENDING,
        reason=summary,
        auto_price_compare_allowed=auto_ok,
    )
