"""Unified ShelfSignal product, change event, match, and operational schemas."""

from __future__ import annotations

import json
import uuid
from datetime import datetime, timezone
from enum import Enum
from typing import Any, Dict, List, Optional

from pydantic import BaseModel, Field


def utc_now_iso() -> str:
    """Return current UTC timestamp in ISO-8601 Z format."""
    return datetime.now(timezone.utc).replace(microsecond=0).isoformat().replace("+00:00", "Z")


def new_id(prefix: str) -> str:
    """Generate a compact prefixed unique identifier."""
    return f"{prefix}_{uuid.uuid4().hex[:12]}"


class PageType(str, Enum):
    PRODUCT_DETAIL = "product_detail"
    PRODUCT_LIST = "product_list"
    CATEGORY = "category"
    PRICING = "pricing"
    CONTENT = "content"


class AvailabilityStatus(str, Enum):
    IN_STOCK = "in_stock"
    OUT_OF_STOCK = "out_of_stock"
    LIMITED_STOCK = "limited_stock"
    PREORDER = "preorder"
    DISCONTINUED = "discontinued"
    UNKNOWN = "unknown"


class MatchLevel(str, Enum):
    EXACT = "Exact Match"
    LIKELY = "Likely Match"
    POSSIBLE = "Possible Match"
    NOT_MATCH = "Not Match"


class MatchReviewStatus(str, Enum):
    PENDING = "pending"
    CONFIRMED = "confirmed"
    EXCLUDED = "excluded"
    MERGED = "merged"


class ChangeEventType(str, Enum):
    PRICE_DROP = "price_drop"
    PRICE_INCREASE = "price_increase"
    ORIGINAL_PRICE_CHANGE = "original_price_change"
    DISCOUNT_CHANGE = "discount_change"
    CURRENCY_CHANGE = "currency_change"
    STOCK_OUT = "stock_out"
    RESTOCKED = "restocked"
    AVAILABILITY_CHANGE = "availability_change"
    PRODUCT_ADDED = "product_added"
    PRODUCT_REMOVED = "product_removed"
    VARIANT_CHANGE = "variant_change"
    TITLE_CHANGE = "title_change"
    DESCRIPTION_CHANGE = "description_change"
    PROMOTION_CHANGE = "promotion_change"
    SHIPPING_CHANGE = "shipping_change"
    EXTRACTION_FAILED = "extraction_failed"
    LAYOUT_CHANGED = "layout_changed"
    MAP_VIOLATION = "map_violation"


class Severity(str, Enum):
    LOW = "low"
    MEDIUM = "medium"
    HIGH = "high"
    CRITICAL = "critical"


class TaskRunStatus(str, Enum):
    SUCCESS = "success"
    PARTIAL_SUCCESS = "partial_success"
    FAILED = "failed"
    RESTRICTED = "restricted"
    NEEDS_MANUAL_REVIEW = "needs_manual_review"


class WorkspaceRole(str, Enum):
    OWNER = "owner"
    ADMIN = "admin"
    MEMBER = "member"
    VIEWER = "viewer"


class PlanTier(str, Enum):
    FREE = "free"
    STARTER = "starter"
    GROWTH = "growth"
    AGENCY = "agency"
    CUSTOM = "custom"


PLAN_LIMITS: Dict[str, Dict[str, Any]] = {
    PlanTier.FREE.value: {
        "max_monitors": 10,
        "max_monthly_fetches": 400,
        "max_browser_renders": 20,
        "history_days": 7,
        "max_workspaces": 1,
        "webhooks_enabled": False,
        "csv_export": True,
    },
    PlanTier.STARTER.value: {
        "max_monitors": 100,
        "max_monthly_fetches": 4000,
        "max_browser_renders": 200,
        "history_days": 30,
        "max_workspaces": 1,
        "webhooks_enabled": False,
        "csv_export": True,
    },
    PlanTier.GROWTH.value: {
        "max_monitors": 500,
        "max_monthly_fetches": 20000,
        "max_browser_renders": 1000,
        "history_days": 180,
        "max_workspaces": 3,
        "webhooks_enabled": True,
        "csv_export": True,
    },
    PlanTier.AGENCY.value: {
        "max_monitors": 2000,
        "max_monthly_fetches": 80000,
        "max_browser_renders": 5000,
        "history_days": 365,
        "max_workspaces": 30,
        "webhooks_enabled": True,
        "csv_export": True,
    },
    PlanTier.CUSTOM.value: {
        "max_monitors": 100000,
        "max_monthly_fetches": 1000000,
        "max_browser_renders": 100000,
        "history_days": 730,
        "max_workspaces": 500,
        "webhooks_enabled": True,
        "csv_export": True,
    },
}


class NormalizedSpec(BaseModel):
    """Normalized physical/packaging attributes extracted from title or variant."""

    quantity_value: Optional[float] = None
    quantity_unit: Optional[str] = None
    pack_count: int = 1
    is_bundle: bool = False
    color: Optional[str] = None
    size: Optional[str] = None
    canonical_tokens: List[str] = Field(default_factory=list)


class ProductObservation(BaseModel):
    """Standardized product record extracted from a public webpage snapshot."""

    observation_id: str = Field(default_factory=lambda: new_id("obs"))
    source_url: str
    site_domain: str
    page_type: PageType = PageType.PRODUCT_DETAIL
    title: Optional[str] = None
    brand: Optional[str] = None
    sku: Optional[str] = None
    gtin: Optional[str] = None
    mpn: Optional[str] = None
    variant: Optional[str] = None
    variants: List[str] = Field(default_factory=list)
    category: Optional[str] = None
    price: Optional[float] = None
    price_min: Optional[float] = None
    price_max: Optional[float] = None
    currency: Optional[str] = None
    original_price: Optional[float] = None
    discount_percent: Optional[float] = None
    availability: AvailabilityStatus = AvailabilityStatus.UNKNOWN
    promotion_text: Optional[str] = None
    shipping_text: Optional[str] = None
    description: Optional[str] = None
    image_url: Optional[str] = None
    language: str = "en"
    normalized_spec: NormalizedSpec = Field(default_factory=NormalizedSpec)
    collected_at: str = Field(default_factory=utc_now_iso)
    confidence: float = 0.0
    field_confidences: Dict[str, float] = Field(default_factory=dict)
    extractor_sources: List[str] = Field(default_factory=list)
    parser_version: str = "builtin-v1"
    snapshot_hash: Optional[str] = None
    validation_errors: List[str] = Field(default_factory=list)
    status: TaskRunStatus = TaskRunStatus.SUCCESS

    def to_public_dict(self) -> Dict[str, Any]:
        """Return the concise ShelfSignal public JSON representation."""
        return {
            "source_url": self.source_url,
            "site_domain": self.site_domain,
            "page_type": self.page_type.value,
            "title": self.title,
            "brand": self.brand,
            "sku": self.sku,
            "gtin": self.gtin,
            "variant": self.variant,
            "price": self.price,
            "currency": self.currency,
            "original_price": self.original_price,
            "discount_percent": self.discount_percent,
            "availability": self.availability.value,
            "promotion_text": self.promotion_text,
            "shipping_text": self.shipping_text,
            "image_url": self.image_url,
            "language": self.language,
            "collected_at": self.collected_at,
            "confidence": round(self.confidence, 3),
            "parser_version": self.parser_version,
            "status": self.status.value,
        }


class ChangeEvent(BaseModel):
    """Structured competitive change event with full evidence chain."""

    event_id: str = Field(default_factory=lambda: new_id("evt"))
    workspace_id: str = "default"
    monitor_id: Optional[str] = None
    product_id: Optional[str] = None
    source_url: str
    site_domain: str
    product_title: Optional[str] = None
    event_type: ChangeEventType
    field_name: str
    old_value: Optional[Any] = None
    new_value: Optional[Any] = None
    delta_amount: Optional[float] = None
    delta_percent: Optional[float] = None
    currency: Optional[str] = None
    severity: Severity = Severity.MEDIUM
    business_summary: str
    before_snapshot_id: Optional[str] = None
    after_snapshot_id: Optional[str] = None
    parser_version: str = "builtin-v1"
    confidence: float = 0.0
    detected_at: str = Field(default_factory=utc_now_iso)
    acknowledged: bool = False
    useful_feedback: Optional[bool] = None


class ProductMatchResult(BaseModel):
    """Cross-site product matching evaluation with signal breakdown."""

    match_id: str = Field(default_factory=lambda: new_id("mat"))
    left_product_id: str
    right_product_id: str
    level: MatchLevel
    score: float
    signals: Dict[str, Any] = Field(default_factory=dict)
    review_status: MatchReviewStatus = MatchReviewStatus.PENDING
    reason: str = ""
    auto_price_compare_allowed: bool = False


class ParserSelectorRule(BaseModel):
    """Versioned CSS selector rules for a domain or site adapter."""

    version_id: str = Field(default_factory=lambda: new_id("prv"))
    site_domain: str
    version_tag: str = "v1"
    selectors: Dict[str, str] = Field(default_factory=dict)
    is_active: bool = False
    created_by: str = "system"
    created_at: str = Field(default_factory=utc_now_iso)
    notes: str = ""


class AlertRule(BaseModel):
    """Smart alert trigger configuration with deduplication & cooldown."""

    alert_id: str = Field(default_factory=lambda: new_id("alr"))
    workspace_id: str = "default"
    name: str
    monitor_id: Optional[str] = None
    price_drop_percent_threshold: float = 5.0
    price_increase_percent_threshold: float = 10.0
    alert_on_stock_out: bool = True
    alert_on_restock: bool = True
    alert_on_new_product: bool = True
    alert_on_promotion_change: bool = True
    alert_on_extraction_failure_streak: int = 3
    alert_on_layout_change: bool = True
    alert_on_map_violation: bool = True
    cooldown_minutes: int = 360
    channels: List[str] = Field(default_factory=lambda: ["email"])
    webhook_url: Optional[str] = None
    webhook_secret: Optional[str] = None
    email_recipients: List[str] = Field(default_factory=list)
    enabled: bool = True


class ListPageItem(BaseModel):
    """Lightweight product entry extracted from a category or listing page."""

    url: str
    title: Optional[str] = None
    price: Optional[float] = None
    currency: Optional[str] = None
    image_url: Optional[str] = None


def export_json_schemas() -> Dict[str, Any]:
    """Export JSON Schemas for core ShelfSignal data contracts."""
    return {
        "ProductObservation": json.loads(ProductObservation.schema_json()),
        "ChangeEvent": json.loads(ChangeEvent.schema_json()),
        "ProductMatchResult": json.loads(ProductMatchResult.schema_json()),
        "AlertRule": json.loads(AlertRule.schema_json()),
    }
