"""Structured product & listing page parser powered by FastDOM (selectolax primary, BS4+lxml fallback)."""

from __future__ import annotations

import hashlib
import json
import re
from typing import Any, Dict, List, Optional, Tuple
from urllib.parse import urljoin, urlparse

from shelfsignal.parser.dom_backend import FastDOM
from shelfsignal.parser.normalizer import (
    compute_discount_percent,
    detect_currency,
    detect_language,
    normalize_availability,
    normalize_specs,
    parse_price_text,
)
from shelfsignal.schema.models import (
    AvailabilityStatus,
    ListPageItem,
    PageType,
    ParserSelectorRule,
    ProductObservation,
    TaskRunStatus,
    utc_now_iso,
)

PROMO_RE = re.compile(
    r"((?:save|off|discount|voucher|promo|jimat|diskaun|优惠|立减|满减|折|特价|买\d+送\d+)[^\n<]{0,60})",
    re.IGNORECASE,
)
SHIPPING_RE = re.compile(
    r"((?:free shipping|free delivery|same[- ]day delivery|freight\s*(?:shipping|delivery)|flat[- ]?rate\s*shipping|penghantaran percuma|包邮|免运费|满\d+包邮)[^\n<]{0,70})",
    re.IGNORECASE,
)
SKU_RE = re.compile(r"\b(?:SKU|Item\s*Code|Model|型号|货号)\s*[:：#]?\s*([A-Za-z0-9\-_]{3,32})", re.IGNORECASE)
GTIN_RE = re.compile(r"\b(?:GTIN|EAN|UPC|Barcode)\s*[:：#]?\s*(\d{8,14})\b", re.IGNORECASE)


def _extract_domain(url: str) -> str:
    parsed = urlparse(url)
    return (parsed.netloc or "local.fixture").lower().removeprefix("www.")


def _clean_text(value: Optional[str]) -> Optional[str]:
    if not value:
        return None
    cleaned = re.sub(r"\s+", " ", str(value)).strip()
    return cleaned or None


def _flatten_jsonld(data: Any) -> List[Dict[str, Any]]:
    items: List[Dict[str, Any]] = []
    if isinstance(data, dict):
        if "@graph" in data and isinstance(data["@graph"], list):
            for node in data["@graph"]:
                items.extend(_flatten_jsonld(node))
        else:
            items.append(data)
    elif isinstance(data, list):
        for entry in data:
            items.extend(_flatten_jsonld(entry))
    return items


def _is_product_type(node: Dict[str, Any]) -> bool:
    t = node.get("@type")
    if isinstance(t, list):
        return any(str(x).lower() in {"product", "productgroup"} for x in t)
    return str(t or "").lower() in {"product", "productgroup"}


def classify_page_type(url: str, html: str, dom: Optional[FastDOM] = None) -> PageType:
    """Classify a public webpage into product_detail, product_list, category, pricing, or content."""
    d = dom or FastDOM(html)
    path = urlparse(url).path.lower()

    for script in d.css('script[type*="ld+json"]'):
        try:
            payload = json.loads(script.text(strip=False) or "")
            for node in _flatten_jsonld(payload):
                if _is_product_type(node):
                    return PageType.PRODUCT_DETAIL
                t = str(node.get("@type") or "").lower()
                if t in {"itemlist", "collectionpage"}:
                    return PageType.PRODUCT_LIST
        except Exception:
            continue

    if any(seg in path for seg in ["/pricing", "/plans", "/packages"]):
        return PageType.PRICING
    if any(seg in path for seg in ["/category/", "/categories/", "/collections/", "/c/"]):
        return PageType.CATEGORY
    if any(seg in path for seg in ["/product/", "/products/", "/item/", "/p/", "/dp/"]):
        return PageType.PRODUCT_DETAIL

    product_cards = d.css("[data-product-card], .product-card, .product-item, .grid-product")
    if len(product_cards) >= 3:
        return PageType.PRODUCT_LIST

    og_type = d.css_first('meta[property="og:type"]')
    if og_type and "product" in str(og_type.attr("content") or "").lower():
        return PageType.PRODUCT_DETAIL

    return PageType.CONTENT


def _extract_from_jsonld(dom: FastDOM, base_url: str) -> Dict[str, Any]:
    out: Dict[str, Any] = {}
    for script in dom.css('script[type*="ld+json"]'):
        raw = script.text(strip=False)
        if not raw:
            continue
        try:
            payload = json.loads(raw)
        except Exception:
            continue
        for node in _flatten_jsonld(payload):
            if not _is_product_type(node):
                continue
            out["title"] = _clean_text(node.get("name"))
            brand = node.get("brand")
            if isinstance(brand, dict):
                out["brand"] = _clean_text(brand.get("name"))
            elif isinstance(brand, str):
                out["brand"] = _clean_text(brand)
            out["sku"] = _clean_text(node.get("sku"))
            for gtin_key in ("gtin13", "gtin14", "gtin12", "gtin8", "gtin", "ean", "upc"):
                if node.get(gtin_key):
                    out["gtin"] = _clean_text(str(node.get(gtin_key)))
                    break
            out["mpn"] = _clean_text(node.get("mpn"))
            out["category"] = _clean_text(node.get("category"))
            out["description"] = _clean_text(node.get("description"))
            img = node.get("image")
            if isinstance(img, list) and img:
                img = img[0]
            if isinstance(img, dict):
                img = img.get("url")
            if isinstance(img, str):
                out["image_url"] = urljoin(base_url, img)

            offers = node.get("offers")
            if isinstance(offers, list) and offers:
                offer = offers[0]
                if len(offers) > 1:
                    out["variants"] = [
                        _clean_text(o.get("name") or o.get("sku"))
                        for o in offers
                        if isinstance(o, dict) and (o.get("name") or o.get("sku"))
                    ]
            elif isinstance(offers, dict):
                offer = offers
            else:
                offer = {}

            if isinstance(offer, dict):
                offer_type = str(offer.get("@type") or "").lower()
                currency = _clean_text(offer.get("priceCurrency"))
                if currency:
                    out["currency"] = currency.upper()
                if offer_type == "aggregateoffer":
                    lo = offer.get("lowPrice")
                    hi = offer.get("highPrice")
                    if lo is not None:
                        p_val, _, _, _ = parse_price_text(str(lo), default_currency=out.get("currency"))
                        out["price"] = p_val
                        out["price_min"] = p_val
                    if hi is not None:
                        hi_val, _, _, _ = parse_price_text(str(hi), default_currency=out.get("currency"))
                        out["price_max"] = hi_val
                else:
                    if offer.get("price") is not None:
                        p_val, cur, _, _ = parse_price_text(
                            str(offer.get("price")), default_currency=out.get("currency")
                        )
                        out["price"] = p_val
                        if cur and not out.get("currency"):
                            out["currency"] = cur
                avail = offer.get("availability")
                if avail:
                    out["availability"] = normalize_availability(str(avail))
                ps = offer.get("priceSpecification")
                if isinstance(ps, dict) and ps.get("price") is not None:
                    orig, _, _, _ = parse_price_text(str(ps.get("price")), default_currency=out.get("currency"))
                    if orig and (out.get("price") is None or orig > out["price"]):
                        out["original_price"] = orig
            if out.get("title") or out.get("price") is not None:
                return out
    return out




def _find_product_dict_recursive(obj: Any, depth: int = 0) -> Optional[Dict[str, Any]]:
    if depth > 6:
        return None
    if isinstance(obj, dict):
        if ("price" in obj or "salePrice" in obj or "priceAmount" in obj) and ("name" in obj or "title" in obj):
            return obj
        for v in obj.values():
            found = _find_product_dict_recursive(v, depth + 1)
            if found:
                return found
    elif isinstance(obj, list):
        for item in obj[:10]:
            found = _find_product_dict_recursive(item, depth + 1)
            if found:
                return found
    return None


def _extract_from_ssr_hydration(dom: FastDOM) -> Dict[str, Any]:
    """Extract product data embedded in Next.js __NEXT_DATA__ or Nuxt/SSR JSON scripts."""
    out: Dict[str, Any] = {}
    for sel in ('script#__NEXT_DATA__', 'script[type="application/json"][id*="data"]', 'script[type="application/json"][id*="state"]'):
        node = dom.css_first(sel)
        if not node:
            continue
        raw = node.text(strip=False)
        if not raw:
            continue
        try:
            payload = json.loads(raw)
        except Exception:
            continue
        prod = _find_product_dict_recursive(payload)
        if not prod:
            continue
        out["title"] = _clean_text(prod.get("name") or prod.get("title"))
        cur = _clean_text(prod.get("currency") or prod.get("priceCurrency"))
        if cur:
            out["currency"] = cur.upper()
        raw_p = prod.get("price") if prod.get("price") is not None else (prod.get("salePrice") or prod.get("priceAmount"))
        if raw_p is not None:
            p_val, c_val, _, _ = parse_price_text(str(raw_p), default_currency=out.get("currency"))
            out["price"] = p_val
            if c_val and not out.get("currency"):
                out["currency"] = c_val
        if prod.get("sku"):
            out["sku"] = _clean_text(str(prod["sku"]))
        if prod.get("brand"):
            b = prod["brand"]
            out["brand"] = _clean_text(b.get("name") if isinstance(b, dict) else str(b))
        if isinstance(prod.get("inStock"), bool):
            out["availability"] = AvailabilityStatus.IN_STOCK if prod["inStock"] else AvailabilityStatus.OUT_OF_STOCK
        elif prod.get("availability"):
            out["availability"] = normalize_availability(str(prod["availability"]))
        if out.get("price") is not None:
            return {k: v for k, v in out.items() if v is not None}
    return {}

def _extract_from_opengraph(dom: FastDOM, base_url: str) -> Dict[str, Any]:
    out: Dict[str, Any] = {}

    def meta_val(*names: str) -> Optional[str]:
        for name in names:
            tag = dom.css_first(f'meta[property="{name}"]') or dom.css_first(f'meta[name="{name}"]')
            if tag and tag.attr("content"):
                return _clean_text(tag.attr("content"))
        return None

    out["title"] = meta_val("og:title", "twitter:title")
    out["brand"] = meta_val("product:brand", "og:brand")
    out["description"] = meta_val("og:description", "description")
    img = meta_val("og:image", "twitter:image")
    if img:
        out["image_url"] = urljoin(base_url, img)
    cur = meta_val("product:price:currency", "og:price:currency")
    if cur:
        out["currency"] = cur.upper()
    amt = meta_val("product:price:amount", "og:price:amount")
    if amt:
        p, c, pmin, pmax = parse_price_text(amt, default_currency=out.get("currency"))
        out["price"] = p
        out["price_min"] = pmin
        out["price_max"] = pmax
        if c and not out.get("currency"):
            out["currency"] = c
    orig = meta_val("product:original_price:amount", "og:price:standard_amount")
    if orig:
        op, _, _, _ = parse_price_text(orig, default_currency=out.get("currency"))
        out["original_price"] = op
    avail = meta_val("product:availability", "og:availability")
    if avail:
        out["availability"] = normalize_availability(avail)
    return {k: v for k, v in out.items() if v is not None}


def _extract_from_microdata(dom: FastDOM, base_url: str) -> Dict[str, Any]:
    out: Dict[str, Any] = {}

    def prop_text(prop: str) -> Optional[str]:
        el = dom.css_first(f'[itemprop="{prop}"]')
        if not el:
            return None
        return _clean_text(el.attr("content") or el.attr("href") or el.attr("src") or el.text())

    out["title"] = prop_text("name")
    out["brand"] = prop_text("brand")
    out["sku"] = prop_text("sku")
    out["gtin"] = prop_text("gtin13") or prop_text("gtin")
    out["currency"] = prop_text("priceCurrency")
    p_raw = prop_text("price")
    if p_raw:
        p, c, pmin, pmax = parse_price_text(p_raw, default_currency=out.get("currency"))
        out["price"] = p
        out["price_min"] = pmin
        out["price_max"] = pmax
        if c and not out.get("currency"):
            out["currency"] = c
    avail = prop_text("availability")
    if avail:
        out["availability"] = normalize_availability(avail)
    img = prop_text("image")
    if img:
        out["image_url"] = urljoin(base_url, img)
    return {k: v for k, v in out.items() if v is not None}


def _extract_from_selectors(dom: FastDOM, rule: ParserSelectorRule, base_url: str) -> Dict[str, Any]:
    out: Dict[str, Any] = {}
    for field, css in rule.selectors.items():
        if not css:
            continue
        el = dom.css_first(css)
        if not el:
            continue
        if field == "image_url":
            src = el.attr("src") or el.attr("data-src") or el.attr("content")
            if src:
                out[field] = urljoin(base_url, src)
            continue
        text = _clean_text(el.attr("content") or el.text())
        if not text:
            continue
        if field == "price":
            p, cur, pmin, pmax = parse_price_text(text)
            out["price"] = p
            out["price_min"] = pmin
            out["price_max"] = pmax
            if cur:
                out["currency"] = cur
        elif field == "original_price":
            op, cur, _, _ = parse_price_text(text)
            out["original_price"] = op
            if cur and "currency" not in out:
                out["currency"] = cur
        elif field == "availability":
            out["availability"] = normalize_availability(text)
        else:
            out[field] = text
    return {k: v for k, v in out.items() if v is not None}


def _extract_from_heuristics(dom: FastDOM, base_url: str) -> Dict[str, Any]:
    out: Dict[str, Any] = {}
    h1 = dom.css_first("h1")
    if h1:
        out["title"] = _clean_text(h1.text())
    else:
        title_el = dom.css_first("title")
        if title_el:
            out["title"] = _clean_text(title_el.text())

    for css in [
        "[data-price]",
        "[data-product-price]",
        "[data-price-amount]",
        ".price-current",
        ".sale-price",
        ".product-price",
        ".price",
        "#product-price",
    ]:
        el = dom.css_first(css)
        if el:
            attr_cur = el.attr("data-currency") or el.attr("data-price-currency")
            text = _clean_text(el.attr("data-price") or el.attr("data-product-price") or el.attr("data-price-amount") or el.text())
            if attr_cur and "currency" not in out:
                out["currency"] = attr_cur.upper()
            p, cur, pmin, pmax = parse_price_text(text)
            if p is not None:
                out["price"] = p
                out["price_min"] = pmin
                out["price_max"] = pmax
                if cur:
                    out["currency"] = cur
                break

    # Tailwind / obfuscated-class fallback: scan visible currency-prefixed price expressions in main/body
    if "price" not in out:
        body_sample = dom.full_text(limit=3000)
        m_cur = re.search(r"(?:RM|MYR|S\$|SGD|CA?\$|CAD|AU?\$|AUD|US\$|£|€|\$|Rp\.?|฿|¥|￥)\s*\d[\d.,]*|\d[\d.,]*\s*(?:₫|€)", body_sample)
        if m_cur:
            p, cur, pmin, pmax = parse_price_text(m_cur.group(0))
            if p is not None and p > 0:
                out["price"] = p
                out["price_min"] = pmin
                out["price_max"] = pmax
                if cur:
                    out["currency"] = cur

    for css in [".original-price", ".compare-price", ".was-price", ".strike-price", ".line-through", "del", "s"]:
        el = dom.css_first(css)
        if el:
            op, cur, _, _ = parse_price_text(el.text(), default_currency=out.get("currency"))
            if op is not None and (out.get("price") is None or op > out["price"]):
                out["original_price"] = op
                if cur and not out.get("currency"):
                    out["currency"] = cur
                break

    for css in ["[data-availability]", ".stock-status", ".availability", ".inventory-badge", "button.add-to-cart"]:
        el = dom.css_first(css)
        if el:
            st = normalize_availability(el.attr("data-availability") or el.text())
            if st != AvailabilityStatus.UNKNOWN:
                out["availability"] = st
                break

    for css in [".variant-selected", "[data-variant]", ".product-variant"]:
        el = dom.css_first(css)
        if el:
            out["variant"] = _clean_text(el.text())
            break

    variant_els = dom.css(".variant-option, [data-variant-option]")
    if variant_els:
        out["variants"] = [t for e in variant_els if (t := _clean_text(e.text()))]

    for css in [".promo-badge", ".promotion", ".discount-badge", "[data-promo]"]:
        el = dom.css_first(css)
        if el:
            out["promotion_text"] = _clean_text(el.text())
            break

    for css in [".shipping-info", ".delivery-info", "[data-shipping]"]:
        el = dom.css_first(css)
        if el:
            out["shipping_text"] = _clean_text(el.text())
            break

    page_text = dom.full_text(limit=6000)
    if "promotion_text" not in out:
        pm = PROMO_RE.search(page_text)
        if pm:
            out["promotion_text"] = _clean_text(pm.group(1))
    if "shipping_text" not in out:
        sm = SHIPPING_RE.search(page_text)
        if sm:
            out["shipping_text"] = _clean_text(sm.group(1))
    if "sku" not in out:
        sk = SKU_RE.search(page_text)
        if sk:
            out["sku"] = _clean_text(sk.group(1))
    if "gtin" not in out:
        gt = GTIN_RE.search(page_text)
        if gt:
            out["gtin"] = _clean_text(gt.group(1))

    if "availability" not in out:
        out["availability"] = normalize_availability(page_text[:1200])

    img = dom.css_first(".product-image img, img.main-image, img[itemprop='image']")
    if img and img.attr("src"):
        out["image_url"] = urljoin(base_url, str(img.attr("src")))

    return {k: v for k, v in out.items() if v is not None}


def detect_js_spa_shell(html: str, obs: ProductObservation) -> bool:
    """Detect whether a page appears to be an unrendered JS SPA shell missing key fields."""
    if obs.title and obs.price is not None:
        return False
    lowered = html.lower()
    spa_markers = [
        'id="__next"',
        'id="root"',
        'id="app"',
        "window.__nuxt__",
        "please enable javascript",
        "loading product",
    ]
    return any(m in lowered for m in spa_markers) and (obs.price is None or not obs.title)


def extract_product(
    html: str,
    source_url: str,
    selector_rule: Optional[ParserSelectorRule] = None,
    parser_version: str = "builtin-v1",
) -> ProductObservation:
    """Parse a public product HTML document into a standardized ProductObservation via FastDOM."""
    dom = FastDOM(html)
    page_type = classify_page_type(source_url, html, dom=dom)
    snapshot_hash = hashlib.sha256(html.encode("utf-8", errors="ignore")).hexdigest()

    sources_data: List[Tuple[str, float, Dict[str, Any]]] = []
    if selector_rule and selector_rule.selectors:
        sel_data = _extract_from_selectors(dom, selector_rule, source_url)
        if sel_data:
            sources_data.append(("custom_selector", 0.96, sel_data))
            parser_version = selector_rule.version_tag

    jsonld = _extract_from_jsonld(dom, source_url)
    if jsonld:
        sources_data.append(("json_ld", 0.95, jsonld))

    ssr = _extract_from_ssr_hydration(dom)
    if ssr:
        sources_data.append(("ssr_hydration", 0.92, ssr))

    og = _extract_from_opengraph(dom, source_url)
    if og:
        sources_data.append(("open_graph", 0.85, og))

    micro = _extract_from_microdata(dom, source_url)
    if micro:
        sources_data.append(("microdata", 0.88, micro))

    heur = _extract_from_heuristics(dom, source_url)
    if heur:
        sources_data.append(("heuristic_dom", 0.72, heur))

    merged: Dict[str, Any] = {}
    field_conf: Dict[str, float] = {}
    field_votes: Dict[str, List[Any]] = {}

    for src_name, base_conf, payload in sources_data:
        for key, val in payload.items():
            if val is None or val == "" or val == AvailabilityStatus.UNKNOWN:
                continue
            field_votes.setdefault(key, []).append(val)
            if key not in merged:
                merged[key] = val
                field_conf[key] = base_conf

    for key, vals in field_votes.items():
        if len(vals) >= 2 and all(v == vals[0] for v in vals[:2]):
            field_conf[key] = min(0.99, field_conf.get(key, 0.7) + 0.04)

    title = merged.get("title")
    variant = merged.get("variant")
    price = merged.get("price")
    original_price = merged.get("original_price")
    currency = merged.get("currency") or detect_currency(dom.full_text(limit=2000))
    discount_pct = compute_discount_percent(price, original_price)

    page_text_sample = " ".join(filter(None, [title, merged.get("promotion_text"), merged.get("shipping_text")]))
    language = detect_language(page_text_sample or dom.full_text(limit=600))
    spec = normalize_specs(title, variant)

    critical_weights = {"title": 0.30, "price": 0.35, "currency": 0.15, "availability": 0.20}
    overall_conf = 0.0
    for f, w in critical_weights.items():
        if f in field_conf:
            overall_conf += w * field_conf[f]
        elif f == "currency" and currency:
            overall_conf += w * 0.70

    if title and price is not None and price > 0:
        status = TaskRunStatus.SUCCESS
    elif title or price is not None:
        status = TaskRunStatus.PARTIAL_SUCCESS
    else:
        status = TaskRunStatus.FAILED

    return ProductObservation(
        source_url=source_url,
        site_domain=_extract_domain(source_url),
        page_type=page_type,
        title=title,
        brand=merged.get("brand"),
        sku=merged.get("sku"),
        gtin=merged.get("gtin"),
        mpn=merged.get("mpn"),
        variant=variant,
        variants=merged.get("variants", []),
        category=merged.get("category"),
        price=price,
        price_min=merged.get("price_min"),
        price_max=merged.get("price_max"),
        currency=currency,
        original_price=original_price,
        discount_percent=discount_pct,
        availability=merged.get("availability", AvailabilityStatus.UNKNOWN),
        promotion_text=merged.get("promotion_text"),
        shipping_text=merged.get("shipping_text"),
        description=merged.get("description"),
        image_url=merged.get("image_url"),
        language=language,
        normalized_spec=spec,
        collected_at=utc_now_iso(),
        confidence=round(overall_conf, 3),
        field_confidences={k: round(v, 3) for k, v in field_conf.items()},
        extractor_sources=[s[0] for s in sources_data],
        parser_version=parser_version,
        snapshot_hash=snapshot_hash,
        status=status,
    )


def extract_listing_items(html: str, source_url: str) -> Tuple[List[ListPageItem], Optional[str]]:
    """Extract product links and next-page pagination URL from a category/listing page via FastDOM."""
    dom = FastDOM(html)
    items: List[ListPageItem] = []
    seen_urls = set()

    for script in dom.css('script[type*="ld+json"]'):
        try:
            payload = json.loads(script.text(strip=False) or "")
            for node in _flatten_jsonld(payload):
                if str(node.get("@type") or "").lower() == "itemlist":
                    for elem in node.get("itemListElement", []):
                        item_obj = elem.get("item", elem) if isinstance(elem, dict) else {}
                        raw_url = item_obj.get("url")
                        if raw_url:
                            full = urljoin(source_url, str(raw_url))
                            if full not in seen_urls:
                                seen_urls.add(full)
                                items.append(ListPageItem(url=full, title=_clean_text(item_obj.get("name"))))
        except Exception:
            continue

    # Use inner HTML via FastDOM for cards
    from bs4 import BeautifulSoup

    soup = BeautifulSoup(html, "lxml")
    for card in soup.select("[data-product-card], .product-card, .product-item, .grid-product"):
        link = card.find("a", href=True)
        if not link:
            continue
        full = urljoin(source_url, str(link["href"]))
        if full in seen_urls:
            continue
        seen_urls.add(full)
        title_el = card.select_one(".product-title, h2, h3, a")
        price_el = card.select_one(".price, .product-price, [data-price]")
        img_el = card.find("img")
        p_val, cur, _, _ = parse_price_text(price_el.get_text(" ", strip=True) if price_el else None)
        items.append(
            ListPageItem(
                url=full,
                title=_clean_text(title_el.get_text(" ", strip=True) if title_el else None),
                price=p_val,
                currency=cur,
                image_url=urljoin(source_url, str(img_el["src"])) if img_el and img_el.get("src") else None,
            )
        )

    next_link = dom.css_first('a[rel="next"], a.next-page, .pagination a.next')
    next_url = urljoin(source_url, str(next_link.attr("href"))) if next_link and next_link.attr("href") else None
    return items, next_url
