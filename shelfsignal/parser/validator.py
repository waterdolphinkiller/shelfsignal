"""Field validation, price sanity checks, and automated parser version test runner."""

from __future__ import annotations

from dataclasses import dataclass, field
from typing import Dict, List, Optional, Tuple

from shelfsignal.parser.extractor import extract_product
from shelfsignal.schema.models import ParserSelectorRule, ProductObservation, TaskRunStatus

VALID_CURRENCIES = {"MYR", "SGD", "USD", "IDR", "THB", "VND", "CNY", "EUR", "GBP", "JPY", "AUD"}


@dataclass
class ValidationResult:
    passed: bool
    errors: List[str] = field(default_factory=list)
    warnings: List[str] = field(default_factory=list)


def validate_observation(
    obs: ProductObservation,
    previous: Optional[ProductObservation] = None,
) -> ValidationResult:
    """Validate field types and business sanity rules (e.g. price cannot silently drop to 0)."""
    errors: List[str] = []
    warnings: List[str] = []

    if not obs.title or len(obs.title.strip()) < 2:
        errors.append("missing_or_short_title")

    if obs.price is None:
        errors.append("missing_price")
    elif obs.price <= 0:
        errors.append("non_positive_price")
    elif obs.price > 1_000_000_000:
        errors.append("unrealistic_price_upper_bound")

    if obs.currency and obs.currency.upper() not in VALID_CURRENCIES:
        warnings.append(f"unrecognized_currency:{obs.currency}")
    elif not obs.currency:
        warnings.append("missing_currency")

    if obs.original_price is not None and obs.price is not None:
        if obs.original_price < obs.price:
            warnings.append("original_price_below_current_price")

    # Guard against sudden parse-glitch drop to near zero vs healthy previous price
    if previous and previous.price and previous.price > 0 and obs.price is not None:
        same_currency = (previous.currency or "") == (obs.currency or "")
        if same_currency and obs.price <= 0:
            errors.append("price_dropped_to_zero_from_positive")
        elif same_currency and obs.price < previous.price * 0.05:
            warnings.append("extreme_price_drop_over_95_percent_needs_review")

    passed = len(errors) == 0
    obs.validation_errors = list(errors)
    if not passed and obs.status in {TaskRunStatus.SUCCESS, TaskRunStatus.PARTIAL_SUCCESS}:
        obs.status = TaskRunStatus.NEEDS_MANUAL_REVIEW if obs.title else TaskRunStatus.FAILED
    return ValidationResult(passed=passed, errors=errors, warnings=warnings)


@dataclass
class ParserTestSummary:
    rule_version_id: str
    site_domain: str
    total_cases: int
    passed_cases: int
    pass_rate: float
    can_publish: bool
    case_results: List[Dict[str, object]] = field(default_factory=list)


def run_parser_test_suite(
    rule: ParserSelectorRule,
    test_pages: List[Tuple[str, str]],
    min_pass_rate: float = 0.85,
) -> ParserTestSummary:
    """Run a candidate ParserSelectorRule against test (url, html) pages before publishing."""
    if not test_pages:
        return ParserTestSummary(
            rule_version_id=rule.version_id,
            site_domain=rule.site_domain,
            total_cases=0,
            passed_cases=0,
            pass_rate=0.0,
            can_publish=False,
        )

    passed = 0
    details: List[Dict[str, object]] = []
    for url, html in test_pages:
        obs = extract_product(html, url, selector_rule=rule)
        val = validate_observation(obs)
        if val.passed:
            passed += 1
        details.append(
            {
                "url": url,
                "passed": val.passed,
                "title": obs.title,
                "price": obs.price,
                "currency": obs.currency,
                "availability": obs.availability.value,
                "confidence": obs.confidence,
                "errors": val.errors,
                "warnings": val.warnings,
            }
        )

    rate = round(passed / len(test_pages), 3)
    return ParserTestSummary(
        rule_version_id=rule.version_id,
        site_domain=rule.site_domain,
        total_cases=len(test_pages),
        passed_cases=passed,
        pass_rate=rate,
        can_publish=rate >= min_pass_rate,
        case_results=details,
    )
