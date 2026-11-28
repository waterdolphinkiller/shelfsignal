"""ShelfSignal strategy & margin defense exports."""

from shelfsignal.strategy.margin import (
    MarginDefenseDecision,
    RecommendedAction,
    SkuEconomics,
    compute_margin_floor_price,
    compute_net_profit_and_margin,
    evaluate_margin_defense,
)

__all__ = [
    "MarginDefenseDecision",
    "RecommendedAction",
    "SkuEconomics",
    "compute_margin_floor_price",
    "compute_net_profit_and_margin",
    "evaluate_margin_defense",
]
