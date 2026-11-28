"""O(N) Candidate Blocking Index for scalable cross-site product matching (replaces O(N^2) brute force)."""

from __future__ import annotations

from collections import defaultdict
from dataclasses import dataclass
from typing import Dict, List, Set, Tuple

from shelfsignal.matcher.engine import match_products
from shelfsignal.parser.normalizer import normalize_specs
from shelfsignal.schema.models import MatchLevel, ProductMatchResult, ProductObservation


@dataclass
class BlockingStats:
    total_products: int
    brute_force_pairs: int
    evaluated_pairs: int
    reduction_percent: float


class ProductBlockingIndex:
    """Multi-key inverted blocking index (GTIN, Brand+Unit+Pack, rare title tokens) for near-O(N) matching."""

    def __init__(self, max_bucket_size: int = 80) -> None:
        self.max_bucket_size = max_bucket_size

    def _keys_for(self, obs: ProductObservation) -> Set[str]:
        keys: Set[str] = set()
        if obs.gtin:
            norm_gtin = "".join(ch for ch in obs.gtin.upper() if ch.isalnum())
            if norm_gtin:
                keys.add(f"gtin:{norm_gtin}")
        if obs.sku:
            norm_sku = "".join(ch for ch in obs.sku.upper() if ch.isalnum())
            if len(norm_sku) >= 3:
                keys.add(f"sku:{norm_sku}")

        spec = obs.normalized_spec if obs.normalized_spec.canonical_tokens else normalize_specs(obs.title, obs.variant)
        brand = (obs.brand or "").strip().lower()
        if brand:
            qty_sig = f"{spec.quantity_value or ''}{spec.quantity_unit or ''}_p{spec.pack_count}"
            keys.add(f"brand_spec:{brand}:{qty_sig}")
            keys.add(f"brand:{brand}")

        # Add top 3 longest (most discriminative) canonical title tokens (brand-scoped when brand known)
        sorted_tokens = sorted(spec.canonical_tokens, key=len, reverse=True)
        for tok in sorted_tokens[:3]:
            if len(tok) >= 4:
                if brand:
                    keys.add(f"btok:{brand}:{tok}:p{spec.pack_count}")
                else:
                    keys.add(f"tok:{tok}:p{spec.pack_count}")

        return keys

    def find_matches(
        self,
        items: List[Tuple[str, ProductObservation]],
        min_level: MatchLevel = MatchLevel.POSSIBLE,
        cross_domain_only: bool = True,
    ) -> Tuple[List[ProductMatchResult], BlockingStats]:
        """Generate candidate pairs via inverted buckets and score only plausible cross-site matches."""
        n = len(items)
        brute_force = (n * (n - 1)) // 2

        buckets: Dict[str, List[int]] = defaultdict(list)
        for idx, (_, obs) in enumerate(items):
            for key in self._keys_for(obs):
                buckets[key].append(idx)

        candidate_pairs: Set[Tuple[int, int]] = set()
        for key, indices in buckets.items():
            # Skip overly generic buckets unless it's an exact GTIN/SKU bucket
            if len(indices) > self.max_bucket_size and not key.startswith(("gtin:", "sku:")):
                continue
            for a_i in range(len(indices)):
                for b_i in range(a_i + 1, len(indices)):
                    i, j = indices[a_i], indices[b_i]
                    if i > j:
                        i, j = j, i
                    if cross_domain_only and items[i][1].site_domain == items[j][1].site_domain:
                        continue
                    candidate_pairs.add((i, j))

        level_rank = {
            MatchLevel.NOT_MATCH: 0,
            MatchLevel.POSSIBLE: 1,
            MatchLevel.LIKELY: 2,
            MatchLevel.EXACT: 3,
        }
        min_rank = level_rank[min_level]

        results: List[ProductMatchResult] = []
        for i, j in sorted(candidate_pairs):
            lid, lobs = items[i]
            rid, robs = items[j]
            res = match_products(lobs, robs, left_id=lid, right_id=rid)
            if level_rank[res.level] >= min_rank:
                results.append(res)

        results.sort(key=lambda r: r.score, reverse=True)
        reduction = round((1.0 - (len(candidate_pairs) / brute_force)) * 100.0, 2) if brute_force > 0 else 0.0
        stats = BlockingStats(
            total_products=n,
            brute_force_pairs=brute_force,
            evaluated_pairs=len(candidate_pairs),
            reduction_percent=reduction,
        )
        return results, stats
