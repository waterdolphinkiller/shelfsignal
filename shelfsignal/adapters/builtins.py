"""Built-in site adapters: Shopify, WooCommerce, and Generic Schema/Heuristic fallback."""

from __future__ import annotations

import json
import re
from typing import Optional

from shelfsignal.adapters.base import BaseSiteAdapter
from shelfsignal.parser.extractor import extract_product
from shelfsignal.parser.normalizer import normalize_availability, parse_price_text
from shelfsignal.schema.models import AvailabilityStatus, ParserSelectorRule, ProductObservation


class ShopifySiteAdapter(BaseSiteAdapter):
    """Detects Shopify storefronts (ShopifyAnalytics / cdn.shopify.com) and enriches variant/SKU data."""

    name = "shopify"
    priority = 20

    _META_RE = re.compile(r"var\s+meta\s*=\s*(\{.*?\});", re.DOTALL)

    def can_handle(self, url: str, html: str) -> bool:
        lowered = html[:20000].lower()
        return ("cdn.shopify.com" in lowered or "shopify.theme" in lowered or "shopify-section" in lowered)

    def parse(
        self,
        url: str,
        html: str,
        selector_rule: Optional[ParserSelectorRule] = None,
    ) -> ProductObservation:
        obs = extract_product(html, url, selector_rule=selector_rule, parser_version="adapter:shopify-v1")
        # Enrich from inline Shopify `var meta = {"product": ...}` if present
        m = self._META_RE.search(html)
        if m:
            try:
                meta = json.loads(m.group(1))
                prod = meta.get("product") or {}
                if not obs.brand and prod.get("vendor"):
                    obs.brand = str(prod["vendor"])
                variants = prod.get("variants") or []
                if variants and not obs.variants:
                    obs.variants = [str(v.get("name") or v.get("public_title")) for v in variants if v.get("name") or v.get("public_title")]
                if variants and obs.price is None and variants[0].get("price"):
                    # Shopify inline meta price is often in cents
                    raw_p = float(variants[0]["price"])
                    obs.price = round(raw_p / 100.0, 2) if raw_p > 1000 else raw_p
                if variants and not obs.sku and variants[0].get("sku"):
                    obs.sku = str(variants[0]["sku"])
            except Exception:
                pass
        if "adapter:shopify" not in obs.extractor_sources:
            obs.extractor_sources.insert(0, "adapter:shopify")
        return obs


class WooCommerceSiteAdapter(BaseSiteAdapter):
    """Detects WooCommerce storefronts and enriches Woo-specific price/stock DOM patterns."""

    name = "woocommerce"
    priority = 30

    def can_handle(self, url: str, html: str) -> bool:
        lowered = html[:20000].lower()
        return ("woocommerce" in lowered and ("woocommerce-price-amount" in lowered or "wc-block" in lowered or "single-product" in lowered))

    def parse(
        self,
        url: str,
        html: str,
        selector_rule: Optional[ParserSelectorRule] = None,
    ) -> ProductObservation:
        woo_rule = selector_rule or ParserSelectorRule(
            site_domain="woocommerce",
            version_tag="adapter:woocommerce-v1",
            selectors={
                "title": "h1.product_title",
                "price": "p.price ins .woocommerce-Price-amount" if "<ins" in html.lower() else "p.price .woocommerce-Price-amount",
                "original_price": "p.price del .woocommerce-Price-amount",
                "availability": "p.stock",
                "sku": "span.sku",
            },
        )
        obs = extract_product(html, url, selector_rule=woo_rule, parser_version="adapter:woocommerce-v1")
        if "adapter:woocommerce" not in obs.extractor_sources:
            obs.extractor_sources.insert(0, "adapter:woocommerce")
        return obs


class GenericSchemaAdapter(BaseSiteAdapter):
    """Default fallback adapter covering JSON-LD, OpenGraph, Microdata, custom CSS, and heuristics."""

    name = "generic"
    priority = 999

    def can_handle(self, url: str, html: str) -> bool:
        return True

    def parse(
        self,
        url: str,
        html: str,
        selector_rule: Optional[ParserSelectorRule] = None,
    ) -> ProductObservation:
        return extract_product(html, url, selector_rule=selector_rule)


def parse_shopify_product_json(url: str, payload: dict) -> Optional[ProductObservation]:
    """Parse Shopify's official public `/products/<handle>.json` payload into a ProductObservation."""
    prod = payload.get("product") if isinstance(payload, dict) else None
    if not isinstance(prod, dict) or not prod.get("title"):
        return None
    from urllib.parse import urlparse
    from shelfsignal.parser.normalizer import compute_discount_percent, normalize_specs

    variants = prod.get("variants") or []
    first_v = variants[0] if variants else {}
    price = float(first_v["price"]) if first_v.get("price") not in (None, "") else None
    orig = float(first_v["compare_at_price"]) if first_v.get("compare_at_price") not in (None, "") else None
    if orig is not None and price is not None and orig <= price:
        orig = None
    in_stock = any(v.get("available", True) for v in variants) if variants else True
    images = prod.get("images") or []
    img_url = images[0].get("src") if images and isinstance(images[0], dict) else None
    domain = (urlparse(url).hostname or "shopify.store").lower().removeprefix("www.")
    title = str(prod["title"]).strip()
    variant_names = [str(v.get("title")) for v in variants if v.get("title") and v.get("title") != "Default Title"]

    return ProductObservation(
        source_url=url,
        site_domain=domain,
        title=title,
        brand=str(prod["vendor"]).strip() if prod.get("vendor") else None,
        sku=str(first_v["sku"]).strip() if first_v.get("sku") else None,
        gtin=str(first_v["barcode"]).strip() if first_v.get("barcode") else None,
        variant=variant_names[0] if variant_names else None,
        variants=variant_names,
        category=str(prod["product_type"]).strip() if prod.get("product_type") else None,
        price=price,
        currency="USD",
        original_price=orig,
        discount_percent=compute_discount_percent(price, orig),
        availability=AvailabilityStatus.IN_STOCK if in_stock else AvailabilityStatus.OUT_OF_STOCK,
        image_url=img_url,
        normalized_spec=normalize_specs(title, variant_names[0] if variant_names else None),
        confidence=0.98,
        extractor_sources=["shopify_public_json"],
        parser_version="adapter:shopify-json-v1",
    )


def parse_woocommerce_store_api_json(item: dict) -> Optional[ProductObservation]:
    """Parse a product object from WooCommerce's public `/wp-json/wc/store/v1/products` API."""
    if not isinstance(item, dict) or not item.get("name"):
        return None
    from urllib.parse import urlparse
    from shelfsignal.parser.normalizer import compute_discount_percent, normalize_specs

    url = str(item.get("permalink") or "https://woo.store/product")
    domain = (urlparse(url).hostname or "woo.store").lower().removeprefix("www.")
    prices = item.get("prices") or {}
    minor = int(prices.get("currency_minor_unit", 2))
    scale = 10 ** minor
    price = round(float(prices["price"]) / scale, 2) if prices.get("price") not in (None, "") else None
    orig = round(float(prices["regular_price"]) / scale, 2) if prices.get("regular_price") not in (None, "") else None
    if orig is not None and price is not None and orig <= price:
        orig = None
    cur = str(prices.get("currency_code") or "USD").upper()
    in_stock = bool(item.get("is_in_stock", True))
    imgs = item.get("images") or []
    img_url = imgs[0].get("src") if imgs and isinstance(imgs[0], dict) else None
    title = str(item["name"]).strip()

    return ProductObservation(
        source_url=url,
        site_domain=domain,
        title=title,
        sku=str(item["sku"]).strip() if item.get("sku") else None,
        price=price,
        currency=cur,
        original_price=orig,
        discount_percent=compute_discount_percent(price, orig),
        availability=AvailabilityStatus.IN_STOCK if in_stock else AvailabilityStatus.OUT_OF_STOCK,
        image_url=img_url,
        normalized_spec=normalize_specs(title),
        confidence=0.98,
        extractor_sources=["woocommerce_store_api"],
        parser_version="adapter:woo-store-api-v1",
    )
