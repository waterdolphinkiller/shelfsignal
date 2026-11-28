"""Structured change detection engine with currency-change separation and stock confirmation."""

from __future__ import annotations

from typing import List, Optional

from shelfsignal.schema.models import (
    AvailabilityStatus,
    ChangeEvent,
    ChangeEventType,
    ProductObservation,
    Severity,
    TaskRunStatus,
)


def _fmt_price(amount: Optional[float], currency: Optional[str]) -> str:
    if amount is None:
        return "N/A"
    prefix = f"{currency} " if currency else ""
    return f"{prefix}{amount:,.2f}"


def detect_changes(
    previous: Optional[ProductObservation],
    current: ProductObservation,
    workspace_id: str = "default",
    monitor_id: Optional[str] = None,
    product_id: Optional[str] = None,
    before_snapshot_id: Optional[str] = None,
    after_snapshot_id: Optional[str] = None,
    consecutive_out_of_stock_count: int = 1,
    require_consecutive_oos: int = 1,
    consecutive_failure_count: int = 0,
) -> List[ChangeEvent]:
    """Compare a new ProductObservation against the last valid observation and emit ChangeEvents."""
    events: List[ChangeEvent] = []

    def _make_event(
        etype: ChangeEventType,
        field_name: str,
        old_val,
        new_val,
        summary: str,
        severity: Severity = Severity.MEDIUM,
        delta_amt: Optional[float] = None,
        delta_pct: Optional[float] = None,
    ) -> ChangeEvent:
        return ChangeEvent(
            workspace_id=workspace_id,
            monitor_id=monitor_id,
            product_id=product_id,
            source_url=current.source_url,
            site_domain=current.site_domain,
            product_title=current.title or (previous.title if previous else None),
            event_type=etype,
            field_name=field_name,
            old_value=old_val,
            new_value=new_val,
            delta_amount=delta_amt,
            delta_percent=delta_pct,
            currency=current.currency or (previous.currency if previous else None),
            severity=severity,
            business_summary=summary,
            before_snapshot_id=before_snapshot_id,
            after_snapshot_id=after_snapshot_id,
            parser_version=current.parser_version,
            confidence=current.confidence,
        )

    # 1. Extraction failure / suspected layout change
    if current.status in {TaskRunStatus.FAILED, TaskRunStatus.NEEDS_MANUAL_REVIEW}:
        if consecutive_failure_count >= 2:
            events.append(
                _make_event(
                    ChangeEventType.LAYOUT_CHANGED,
                    "parser_health",
                    "healthy",
                    f"failed_x{consecutive_failure_count}",
                    f"Page structure may have changed on {current.site_domain} ({consecutive_failure_count} consecutive failures); parser review required.",
                    severity=Severity.HIGH,
                )
            )
        else:
            events.append(
                _make_event(
                    ChangeEventType.EXTRACTION_FAILED,
                    "extraction_status",
                    "success",
                    current.status.value,
                    f"Field extraction failed on {current.site_domain}: {', '.join(current.validation_errors) or 'missing key fields'}.",
                    severity=Severity.MEDIUM,
                )
            )
        return events

    # 2. First observation -> product added
    if previous is None:
        events.append(
            _make_event(
                ChangeEventType.PRODUCT_ADDED,
                "product",
                None,
                current.title or current.source_url,
                f"New monitored product captured: {current.title or current.source_url} at {_fmt_price(current.price, current.currency)}.",
                severity=Severity.LOW,
            )
        )
        return events

    # 3. Currency change guard (NEVER misclassify MYR->SGD as a price drop!)
    currency_changed = bool(
        previous.currency and current.currency and previous.currency.upper() != current.currency.upper()
    )
    if currency_changed:
        events.append(
            _make_event(
                ChangeEventType.CURRENCY_CHANGE,
                "currency",
                previous.currency,
                current.currency,
                f"Currency changed from {previous.currency} to {current.currency} ({_fmt_price(previous.price, previous.currency)} -> {_fmt_price(current.price, current.currency)}); suppressed price-drop alert.",
                severity=Severity.HIGH,
            )
        )
    elif previous.price is not None and current.price is not None and previous.price > 0 and current.price > 0:
        if abs(current.price - previous.price) >= 0.01:
            delta_amt = round(current.price - previous.price, 2)
            delta_pct = round((delta_amt / previous.price) * 100.0, 2)
            if delta_amt < 0:
                sev = Severity.HIGH if abs(delta_pct) >= 10.0 else Severity.MEDIUM
                events.append(
                    _make_event(
                        ChangeEventType.PRICE_DROP,
                        "price",
                        previous.price,
                        current.price,
                        f"Competitor price dropped {abs(delta_pct):.1f}% ({_fmt_price(previous.price, current.currency)} -> {_fmt_price(current.price, current.currency)}).",
                        severity=sev,
                        delta_amt=delta_amt,
                        delta_pct=delta_pct,
                    )
                )
            else:
                sev = Severity.MEDIUM if delta_pct >= 10.0 else Severity.LOW
                events.append(
                    _make_event(
                        ChangeEventType.PRICE_INCREASE,
                        "price",
                        previous.price,
                        current.price,
                        f"Competitor price increased +{delta_pct:.1f}% ({_fmt_price(previous.price, current.currency)} -> {_fmt_price(current.price, current.currency)}).",
                        severity=sev,
                        delta_amt=delta_amt,
                        delta_pct=delta_pct,
                    )
                )

    # 4. Original price / discount change
    if not currency_changed and previous.original_price != current.original_price:
        if previous.original_price is not None or current.original_price is not None:
            events.append(
                _make_event(
                    ChangeEventType.ORIGINAL_PRICE_CHANGE,
                    "original_price",
                    previous.original_price,
                    current.original_price,
                    f"List/original price changed from {_fmt_price(previous.original_price, current.currency)} to {_fmt_price(current.original_price, current.currency)}.",
                    severity=Severity.LOW,
                )
            )

    # 5. Availability / Stock changes with consecutive OOS verification guard
    if previous.availability != current.availability and current.availability != AvailabilityStatus.UNKNOWN:
        if current.availability == AvailabilityStatus.OUT_OF_STOCK:
            if consecutive_out_of_stock_count >= require_consecutive_oos:
                events.append(
                    _make_event(
                        ChangeEventType.STOCK_OUT,
                        "availability",
                        previous.availability.value,
                        current.availability.value,
                        f"Competitor SKU went out of stock ({previous.availability.value} -> out_of_stock).",
                        severity=Severity.HIGH,
                    )
                )
        elif (
            previous.availability == AvailabilityStatus.OUT_OF_STOCK
            and current.availability in {AvailabilityStatus.IN_STOCK, AvailabilityStatus.LIMITED_STOCK}
        ):
            events.append(
                _make_event(
                    ChangeEventType.RESTOCKED,
                    "availability",
                    previous.availability.value,
                    current.availability.value,
                    f"Competitor SKU restocked ({previous.availability.value} -> {current.availability.value}).",
                    severity=Severity.MEDIUM,
                )
            )
        else:
            events.append(
                _make_event(
                    ChangeEventType.AVAILABILITY_CHANGE,
                    "availability",
                    previous.availability.value,
                    current.availability.value,
                    f"Availability changed from {previous.availability.value} to {current.availability.value}.",
                    severity=Severity.LOW,
                )
            )

    # 6. Variants added/removed
    prev_vars = set(previous.variants or [])
    curr_vars = set(current.variants or [])
    if prev_vars != curr_vars and (prev_vars or curr_vars):
        added = sorted(curr_vars - prev_vars)
        removed = sorted(prev_vars - curr_vars)
        parts = []
        if added:
            parts.append(f"added {len(added)} variant(s): {', '.join(added[:3])}")
        if removed:
            parts.append(f"removed {len(removed)} variant(s): {', '.join(removed[:3])}")
        events.append(
            _make_event(
                ChangeEventType.VARIANT_CHANGE,
                "variants",
                sorted(prev_vars),
                sorted(curr_vars),
                f"Product variants updated ({'; '.join(parts)}).",
                severity=Severity.MEDIUM,
            )
        )

    # 7. Title, Promotion, and Shipping changes
    if previous.title and current.title and previous.title.strip() != current.title.strip():
        events.append(
            _make_event(
                ChangeEventType.TITLE_CHANGE,
                "title",
                previous.title,
                current.title,
                f"Product title changed from '{previous.title}' to '{current.title}'.",
                severity=Severity.LOW,
            )
        )

    if (previous.promotion_text or "").strip() != (current.promotion_text or "").strip():
        events.append(
            _make_event(
                ChangeEventType.PROMOTION_CHANGE,
                "promotion_text",
                previous.promotion_text,
                current.promotion_text,
                f"Promotion text changed: '{previous.promotion_text or 'None'}' -> '{current.promotion_text or 'None'}'.",
                severity=Severity.MEDIUM,
            )
        )

    if (previous.shipping_text or "").strip() != (current.shipping_text or "").strip():
        events.append(
            _make_event(
                ChangeEventType.SHIPPING_CHANGE,
                "shipping_text",
                previous.shipping_text,
                current.shipping_text,
                f"Shipping terms changed: '{previous.shipping_text or 'None'}' -> '{current.shipping_text or 'None'}'.",
                severity=Severity.LOW,
            )
        )

    return events
