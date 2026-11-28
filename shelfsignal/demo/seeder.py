"""One-command realistic US DTC & Agency demo seeder (`shelfsignal demo`)."""

from __future__ import annotations

from datetime import datetime, timedelta, timezone
from pathlib import Path
from typing import Any, Dict

from shelfsignal.matcher.engine import match_products
from shelfsignal.parser.landed_price import compute_landed_price
from shelfsignal.schema.models import (
    AlertRule,
    AvailabilityStatus,
    ChangeEvent,
    ChangeEventType,
    MatchReviewStatus,
    ProductObservation,
    Severity,
)
from shelfsignal.storage.database import ShelfSignalDB


def seed_demo_workspace(db_path: str | Path = "shelfsignal_demo.db") -> Dict[str, Any]:
    """Populate a realistic 14-day US DTC & agency demo workspace in <1 second."""
    p = Path(db_path)
    if p.exists():
        p.unlink()

    db = ShelfSignalDB(p)
    reg = db.register_user(
        email="demo@shelfsignal.dev",
        password="demo-password",
        full_name="Maya Chen (Austin DTC Lead)",
        org_name="Northstar Commerce Agency (US)",
        plan_tier="agency",
    )
    ws_id = reg["default_workspace_id"]
    org_id = reg["organization_id"]

    db._conn.execute(
        "UPDATE workspaces SET name = ?, brand_name = ?, brand_color = ?, default_currency = ? WHERE id = ?",
        ("LumenSkin USA — DTC Client", "LumenSkin USA", "#134652", "USD", ws_id),
    )
    db._conn.commit()

    ws2 = db.create_workspace(org_id, "ApexAudio USA — Electronics Client", "ApexAudio USA", "#9a3412", "USD")

    db.add_competitor(ws_id, "VerveBeauty US", "vervebeauty.example", "US")
    db.add_competitor(ws_id, "NordicGlow Store", "nordicglow.example", "US")
    db.add_competitor(ws_id, "PureBotanics Direct", "purebotanics.example", "US")

    m_own = db.create_monitor(ws_id, "https://lumenskin.example/products/ceramide-cleanser-16oz", "lumenskin.example", is_own_store=True)
    m_comp1 = db.create_monitor(ws_id, "https://vervebeauty.example/products/ceramide-cleanser-16oz", "vervebeauty.example", is_own_store=False)
    m_comp2 = db.create_monitor(ws_id, "https://nordicglow.example/products/barrier-cleanser-16oz", "nordicglow.example", is_own_store=False)
    m_comp3 = db.create_monitor(ws_id, "https://purebotanics.example/products/niacinamide-serum-1oz", "purebotanics.example", is_own_store=False)

    now = datetime.now(timezone.utc).replace(microsecond=0)

    def _iso(days_ago: int) -> str:
        return (now - timedelta(days=days_ago)).isoformat().replace("+00:00", "Z")

    own_obs = ProductObservation(
        source_url=m_own["url"],
        site_domain="lumenskin.example",
        title="LumenSkin Ceramide Barrier Cleanser 16 fl oz",
        brand="LumenSkin",
        sku="LS-CLN-16OZ",
        gtin="0850012345678",
        variant="16 fl oz",
        price=38.00,
        original_price=46.00,
        discount_percent=17.39,
        currency="USD",
        availability=AvailabilityStatus.IN_STOCK,
        promotion_text="Subscribe & Save 15%",
        shipping_text="Free shipping over $50",
        language="en",
        collected_at=_iso(0),
        confidence=0.97,
    )
    own_pid = db.upsert_product_for_monitor(ws_id, m_own["id"], own_obs, is_own_product=True)
    db.save_observation(ws_id, m_own["id"], own_obs, product_id=own_pid)

    comp1_prices = [42.00, 42.00, 39.99, 38.00, 38.00, 34.99, 32.99]
    days_points = [14, 12, 10, 7, 5, 2, 0]
    last_comp1_obs = None
    comp1_pid = None
    for d_ago, pr in zip(days_points, comp1_prices):
        avail = AvailabilityStatus.OUT_OF_STOCK if d_ago == 0 else AvailabilityStatus.IN_STOCK
        obs = ProductObservation(
            source_url=m_comp1["url"],
            site_domain="vervebeauty.example",
            title="LumenSkin Ceramide Barrier Cleanser 16 fl oz",
            brand="LumenSkin",
            sku="LS-CLN-16OZ",
            gtin="0850012345678",
            variant="16 fl oz",
            price=pr,
            original_price=46.00,
            discount_percent=round(((46.00 - pr) / 46.00) * 100, 2),
            currency="USD",
            availability=avail,
            promotion_text="Flash Sale $5 off" if d_ago == 0 else "Save 15%",
            shipping_text="Free shipping over $50",
            language="en",
            collected_at=_iso(d_ago),
            confidence=0.96,
        )
        comp1_pid = db.upsert_product_for_monitor(ws_id, m_comp1["id"], obs, is_own_product=False)
        db.save_observation(ws_id, m_comp1["id"], obs, product_id=comp1_pid)
        last_comp1_obs = obs

    comp2_obs = ProductObservation(
        source_url=m_comp2["url"],
        site_domain="nordicglow.example",
        title="LumenSkin Ceramide Barrier Cleanser 16 fl oz",
        brand="LumenSkin",
        sku="LS-CLN-16OZ",
        gtin="0850012345678",
        variant="16 fl oz",
        price=35.50,
        original_price=44.00,
        discount_percent=19.32,
        currency="USD",
        availability=AvailabilityStatus.IN_STOCK,
        promotion_text="Voucher $5 off",
        shipping_text="$6.99 flat shipping",
        language="en",
        collected_at=_iso(0),
        confidence=0.95,
    )
    comp2_pid = db.upsert_product_for_monitor(ws_id, m_comp2["id"], comp2_obs)
    db.save_observation(ws_id, m_comp2["id"], comp2_obs, product_id=comp2_pid)

    comp3_obs = ProductObservation(
        source_url=m_comp3["url"],
        site_domain="purebotanics.example",
        title="PureBotanics Niacinamide 10% Serum 1 fl oz",
        brand="PureBotanics",
        sku="PB-NIA-1OZ",
        variant="1 fl oz",
        price=48.00,
        original_price=58.00,
        discount_percent=17.24,
        currency="USD",
        availability=AvailabilityStatus.IN_STOCK,
        promotion_text="BOGO 50% off",
        shipping_text="Free 2-day shipping",
        language="en",
        collected_at=_iso(0),
        confidence=0.93,
    )
    comp3_pid = db.upsert_product_for_monitor(ws_id, m_comp3["id"], comp3_obs)
    db.save_observation(ws_id, m_comp3["id"], comp3_obs, product_id=comp3_pid)

    events = [
        ChangeEvent(
            workspace_id=ws_id,
            monitor_id=m_comp1["id"],
            product_id=comp1_pid,
            source_url=m_comp1["url"],
            site_domain="vervebeauty.example",
            product_title="LumenSkin Ceramide Barrier Cleanser 16 fl oz",
            event_type=ChangeEventType.PRICE_DROP,
            field_name="price",
            old_value=38.00,
            new_value=32.99,
            delta_amount=-5.01,
            delta_percent=-13.18,
            currency="USD",
            severity=Severity.HIGH,
            business_summary="Competitor price dropped 13.2% (USD 38.00 -> USD 32.99); effective landed price with $5 voucher + $6.99 shipping is USD 34.98.",
            confidence=0.96,
            detected_at=_iso(0),
            useful_feedback=True,
            acknowledged=True,
        ),
        ChangeEvent(
            workspace_id=ws_id,
            monitor_id=m_comp1["id"],
            product_id=comp1_pid,
            source_url=m_comp1["url"],
            site_domain="vervebeauty.example",
            product_title="LumenSkin Ceramide Barrier Cleanser 16 fl oz",
            event_type=ChangeEventType.STOCK_OUT,
            field_name="availability",
            old_value="in_stock",
            new_value="out_of_stock",
            currency="USD",
            severity=Severity.HIGH,
            business_summary="Primary US competitor went out of stock after flash sale — capture displaced demand without discounting.",
            confidence=0.96,
            detected_at=_iso(0),
            useful_feedback=True,
            acknowledged=True,
        ),
        ChangeEvent(
            workspace_id=ws_id,
            monitor_id=m_comp2["id"],
            product_id=comp2_pid,
            source_url=m_comp2["url"],
            site_domain="nordicglow.example",
            product_title="LumenSkin Ceramide Barrier Cleanser 16 fl oz",
            event_type=ChangeEventType.PROMOTION_CHANGE,
            field_name="promotion_text",
            old_value="Save 10%",
            new_value="Voucher $5 off",
            currency="USD",
            severity=Severity.MEDIUM,
            business_summary="NordicGlow launched a $5 off voucher (net unit price $30.50 + $6.99 flat shipping = $37.49 landed).",
            confidence=0.95,
            detected_at=_iso(1),
        ),
        ChangeEvent(
            workspace_id=ws_id,
            monitor_id=m_comp3["id"],
            product_id=comp3_pid,
            source_url=m_comp3["url"],
            site_domain="purebotanics.example",
            product_title="PureBotanics Niacinamide 10% Serum 1 fl oz",
            event_type=ChangeEventType.PRODUCT_ADDED,
            field_name="catalog_listing",
            old_value=None,
            new_value="PureBotanics Niacinamide 10% Serum 1 fl oz",
            currency="USD",
            severity=Severity.LOW,
            business_summary="New competitor SKU discovered in purebotanics.example catalog (BOGO 50% off -> $36.00/unit).",
            confidence=0.93,
            detected_at=_iso(2),
        ),
    ]
    for ev in events:
        db.save_change_event(ev)

    m_res1 = match_products(own_obs, last_comp1_obs, left_id=m_own["id"], right_id=m_comp1["id"])
    m_res1.review_status = MatchReviewStatus.CONFIRMED
    db.save_product_match(ws_id, m_res1)

    m_res2 = match_products(own_obs, comp2_obs, left_id=m_own["id"], right_id=m_comp2["id"])
    db.save_product_match(ws_id, m_res2)

    db.save_alert_rule(
        AlertRule(
            workspace_id=ws_id,
            name="US Core Skincare Price & Stock Alert",
            price_drop_percent_threshold=5.0,
            channels=["email", "slack"],
            email_recipients=["pricing@lumenskin.example"],
        )
    )
    db.set_product_economics(
        ws_id,
        m_own["id"],
        cogs=16.50,
        platform_fee_pct=2.9,
        fulfillment_cost=5.50,
        min_margin_pct=25.0,
        currency="USD",
    )
    db.record_usage(org_id, ws_id, "successful_fetch", 10)
    db.close()

    return {
        "db_path": str(p),
        "primary_workspace_id": ws_id,
        "secondary_workspace_id": ws2["id"],
        "monitors_seeded": 4,
        "events_seeded": len(events),
        "sample_landed_price": compute_landed_price(32.99, "USD", "Flash Sale $5 off", "Free shipping over $50").to_dict(),
    }
