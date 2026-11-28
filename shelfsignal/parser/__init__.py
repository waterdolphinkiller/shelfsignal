"""ShelfSignal parser exports."""

from shelfsignal.parser.extractor import (
    classify_page_type,
    detect_js_spa_shell,
    extract_listing_items,
    extract_product,
)
from shelfsignal.parser.normalizer import (
    compute_discount_percent,
    detect_currency,
    detect_language,
    normalize_availability,
    normalize_specs,
    parse_price_text,
)
from shelfsignal.parser.validator import (
    ParserTestSummary,
    ValidationResult,
    run_parser_test_suite,
    validate_observation,
)

__all__ = [
    "ParserTestSummary",
    "ValidationResult",
    "classify_page_type",
    "compute_discount_percent",
    "detect_currency",
    "detect_js_spa_shell",
    "detect_language",
    "extract_listing_items",
    "extract_product",
    "normalize_availability",
    "normalize_specs",
    "parse_price_text",
    "run_parser_test_suite",
    "validate_observation",
]
