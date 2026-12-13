"""Multi-language (EN/MS/ZH + SEA extensible) price, currency, stock, and spec normalizer."""

from __future__ import annotations

import re
from typing import Dict, List, Optional, Tuple

from shelfsignal.schema.models import AvailabilityStatus, NormalizedSpec

# Currency patterns ordered from most specific to generic
CURRENCY_PATTERNS: List[Tuple[str, re.Pattern[str]]] = [
    ("MYR", re.compile(r"(?:\bMYR\b|\bRM(?=\b|\d))", re.IGNORECASE)),
    ("USD", re.compile(r"(?:\bUSD\b|US\$)", re.IGNORECASE)),
    ("SGD", re.compile(r"(?:\bSGD\b|(?<![a-z])S\$)", re.IGNORECASE)),
    ("CAD", re.compile(r"(?:\bCAD\b|CA?\$)", re.IGNORECASE)),
    ("AUD", re.compile(r"(?:\bAUD\b|AU?\$)", re.IGNORECASE)),
    ("GBP", re.compile(r"(?:\bGBP\b|£)", re.IGNORECASE)),
    ("EUR", re.compile(r"(?:\bEUR\b|€)", re.IGNORECASE)),
    ("USD", re.compile(r"\$")),
    ("IDR", re.compile(r"(?:\bIDR\b|\bRp\.?)", re.IGNORECASE)),
    ("THB", re.compile(r"(?:\bTHB\b|฿)", re.IGNORECASE)),
    ("VND", re.compile(r"(?:\bVND\b|₫)", re.IGNORECASE)),
    ("CNY", re.compile(r"(?:\bCNY\b|\bRMB\b|¥|￥)", re.IGNORECASE)),
]

PRICE_NUMBER_RE = re.compile(r"(?:\d{1,3}(?:[.,]\d{3})+|\d+)(?:[.,]\d{1,2})?")

OUT_OF_STOCK_PHRASES = [
    "out of stock",
    "sold out",
    "unavailable",
    "currently unavailable",
    "outofstock",
    "kehabisan stok",
    "tiada stok",
    "stok habis",
    "habis dijual",
    "缺货",
    "无货",
    "售罄",
    "已售完",
    "暂时缺货",
    "已下架",
]

IN_STOCK_PHRASES = [
    "in stock",
    "instock",
    "available",
    "ready stock",
    "add to cart",
    "buy now",
    "stok tersedia",
    "ada stok",
    "sedia dihantar",
    "现货",
    "有货",
    "库存充足",
    "立即购买",
    "加入购物车",
]

PREORDER_PHRASES = [
    "pre-order",
    "preorder",
    "pra-tempah",
    "pratempah",
    "预售",
    "预订",
]

LIMITED_STOCK_PHRASES = [
    "low stock",
    "only a few left",
    "limited stock",
    "stok terhad",
    "库存紧张",
    "仅剩",
]

DISCONTINUED_PHRASES = [
    "discontinued",
    "no longer available",
    "tidak lagi dijual",
    "已停产",
]

# Unit normalization map to canonical base units (ml, g, cm, pcs)
UNIT_ALIASES: Dict[str, Tuple[str, float]] = {
    "ml": ("ml", 1.0),
    "milliliter": ("ml", 1.0),
    "millilitre": ("ml", 1.0),
    "l": ("ml", 1000.0),
    "liter": ("ml", 1000.0),
    "litre": ("ml", 1000.0),
    "g": ("g", 1.0),
    "gm": ("g", 1.0),
    "gram": ("g", 1.0),
    "grams": ("g", 1.0),
    "kg": ("g", 1000.0),
    "kilogram": ("g", 1000.0),
    "oz": ("g", 28.3495),
    "fl oz": ("ml", 29.5735),
    "lb": ("g", 453.592),
    "lbs": ("g", 453.592),
    "pound": ("g", 453.592),
    "pounds": ("g", 453.592),
    "mm": ("cm", 0.1),
    "cm": ("cm", 1.0),
    "m": ("cm", 100.0),
    "inch": ("cm", 2.54),
    "in": ("cm", 2.54),
    "gb": ("gb", 1.0),
    "tb": ("gb", 1024.0),
    "mah": ("mah", 1.0),
    "w": ("w", 1.0),
    "pcs": ("pcs", 1.0),
    "pc": ("pcs", 1.0),
    "capsules": ("pcs", 1.0),
    "tablets": ("pcs", 1.0),
    "sachets": ("pcs", 1.0),
    "sheets": ("pcs", 1.0),
    "片": ("pcs", 1.0),
    "粒": ("pcs", 1.0),
    "支": ("pcs", 1.0),
    "瓶": ("pcs", 1.0),
    "件": ("pcs", 1.0),
    "毫升": ("ml", 1.0),
    "升": ("ml", 1000.0),
    "克": ("g", 1.0),
    "千克": ("g", 1000.0),
    "公斤": ("g", 1000.0),
}

PACK_PATTERNS = [
    re.compile(r"(\d+)\s*[xX×]\s*\d+", re.IGNORECASE),
    re.compile(r"(?:pack\s*of|set\s*of|bundle\s*of|box\s*of)\s*(\d+)", re.IGNORECASE),
    re.compile(r"(\d+)\s*(?:-|\s)?(?:pack|packs|pk|set|bundle|pek|kotak|套装|件装|瓶装|盒装|支装)", re.IGNORECASE),
    re.compile(r"买\s*(\d+)\s*送\s*(\d+)"),
]

QTY_PATTERN = re.compile(
    r"(\d+(?:\.\d+)?)\s*(fl\s*oz|ml|milliliters?|millilitres?|l|liters?|litres?|kg|kilograms?|g|gm|grams?|lbs?|pounds?|oz|mm|cm|gb|tb|mah|pcs|pc|capsules|tablets|sachets|sheets|毫升|升|千克|公斤|克|片|粒|支|瓶|件)(?![a-zA-Z])",
    re.IGNORECASE,
)

COLOR_WORDS = {
    "black", "white", "red", "blue", "green", "pink", "gold", "silver", "grey", "gray",
    "purple", "beige", "brown", "navy", "orange", "yellow", "ivory", "rose",
    "hitam", "putih", "merah", "biru", "hijau", "merah jambu", "emas", "perak",
    "黑色", "白色", "红色", "蓝色", "绿色", "粉色", "金色", "银色", "灰色", "紫色",
}

SIZE_PATTERN = re.compile(r"\b(XXS|XS|S|M|L|XL|XXL|2XL|3XL)\b")

MALAY_MARKERS = re.compile(
    r"\b(stok|tersedia|kehabisan|penghantaran|percuma|diskaun|jimat|harga|beli|tambah ke troli|saiz|warna)\b",
    re.IGNORECASE,
)
CHINESE_RE = re.compile(r"[\u4e00-\u9fff]")


def detect_language(text: str) -> str:
    """Detect primary language among zh, ms, en."""
    if not text:
        return "en"
    zh_chars = len(CHINESE_RE.findall(text))
    if zh_chars >= 4 or (len(text) > 0 and zh_chars / max(len(text), 1) > 0.12):
        return "zh"
    if MALAY_MARKERS.search(text):
        return "ms"
    return "en"


def detect_currency(text: Optional[str], default_currency: Optional[str] = None) -> Optional[str]:
    """Detect ISO currency code from price text or page context."""
    if not text:
        return default_currency
    for code, pattern in CURRENCY_PATTERNS:
        if pattern.search(text):
            return code
    return default_currency


def parse_number_string(raw: str) -> Optional[float]:
    """Parse international decimal/thousand formatted numbers (e.g. 1,299.50 or 1.299,50)."""
    cleaned = raw.strip()
    if not cleaned:
        return None
    # Both comma and dot present
    if "," in cleaned and "." in cleaned:
        if cleaned.rfind(",") > cleaned.rfind("."):
            # European/Indonesian style: 1.299,50
            cleaned = cleaned.replace(".", "").replace(",", ".")
        else:
            # US/MY/SG style: 1,299.50
            cleaned = cleaned.replace(",", "")
    elif "," in cleaned:
        parts = cleaned.split(",")
        if len(parts[-1]) == 2 and len(parts) == 2:
            # Likely decimal comma: 29,90
            cleaned = cleaned.replace(",", ".")
        else:
            # Thousand separator: 1,299
            cleaned = cleaned.replace(",", "")
    elif "." in cleaned:
        parts = cleaned.split(".")
        if len(parts) > 2 or (len(parts) == 2 and len(parts[-1]) == 3 and len(parts[0]) >= 1):
            # e.g., 150.000 (IDR)
            if len(parts[-1]) == 3 and int(parts[0]) >= 1:
                cleaned = cleaned.replace(".", "")
    try:
        val = float(cleaned)
        return round(val, 2)
    except ValueError:
        return None


def parse_price_text(
    text: Optional[str], default_currency: Optional[str] = None
) -> Tuple[Optional[float], Optional[str], Optional[float], Optional[float]]:
    """Parse price string into (price, currency, price_min, price_max)."""
    if not text:
        return None, default_currency, None, None
    currency = detect_currency(text, default_currency=default_currency)
    # Remove percentage patterns like "25% off" before extracting price numbers
    # Rejoin split integer/fraction spans like "RM 89 .90" -> "RM 89.90"
    rejoined = re.sub(r"(\d)\s+\.(\d{1,2})(?!\d)", r"\1.\2", text)
    sanitized = re.sub(r"\d+(?:\.\d+)?\s*%", " ", rejoined)
    matches = PRICE_NUMBER_RE.findall(sanitized)
    values = [v for m in matches if (v := parse_number_string(m)) is not None and v >= 0]
    if not values:
        return None, currency, None, None
    # Check for range indicator ("-", "~", "to")
    if len(values) >= 2 and re.search(r"[-–~]|\bto\b|至", sanitized, re.IGNORECASE):
        lo, hi = min(values[0], values[1]), max(values[0], values[1])
        return lo, currency, lo, hi
    return values[0], currency, None, None


def normalize_availability(text: Optional[str]) -> AvailabilityStatus:
    """Normalize multilingual stock text or schema.org availability URI."""
    if not text:
        return AvailabilityStatus.UNKNOWN
    lowered = text.strip().lower()
    if any(p in lowered for p in DISCONTINUED_PHRASES):
        return AvailabilityStatus.DISCONTINUED
    if any(p in lowered for p in OUT_OF_STOCK_PHRASES):
        return AvailabilityStatus.OUT_OF_STOCK
    if any(p in lowered for p in PREORDER_PHRASES):
        return AvailabilityStatus.PREORDER
    if any(p in lowered for p in LIMITED_STOCK_PHRASES):
        return AvailabilityStatus.LIMITED_STOCK
    if any(p in lowered for p in IN_STOCK_PHRASES):
        return AvailabilityStatus.IN_STOCK
    return AvailabilityStatus.UNKNOWN


def compute_discount_percent(price: Optional[float], original_price: Optional[float]) -> Optional[float]:
    """Calculate discount percentage when original_price > price."""
    if price is None or original_price is None:
        return None
    if original_price <= 0 or price <= 0 or price >= original_price:
        return None
    return round(((original_price - price) / original_price) * 100.0, 2)


def normalize_specs(title: Optional[str], variant: Optional[str] = None) -> NormalizedSpec:
    """Extract canonical quantity, unit, pack count, bundle flag, color, size, and tokens."""
    combined = " ".join(part for part in [title or "", variant or ""] if part).strip()
    if not combined:
        return NormalizedSpec()

    pack_count = 1
    is_bundle = bool(re.search(r"\b(bundle|combo|set|duo|trio|twin|pek berkembar)\b|套装|组合装|礼盒", combined, re.IGNORECASE))
    for pat in PACK_PATTERNS:
        m = pat.search(combined)
        if m:
            if m.lastindex == 2:
                pack_count = int(m.group(1)) + int(m.group(2))
                is_bundle = True
            else:
                pack_count = max(1, int(m.group(1)))
                if pack_count > 1:
                    is_bundle = True
            break

    qty_val: Optional[float] = None
    qty_unit: Optional[str] = None
    qm = QTY_PATTERN.search(combined)
    if qm:
        raw_num = float(qm.group(1))
        raw_unit = re.sub(r"\s+", " ", qm.group(2).strip().lower())
        base_unit, factor = UNIT_ALIASES.get(raw_unit, (raw_unit, 1.0))
        qty_val = round(raw_num * factor, 2)
        qty_unit = base_unit

    lowered = combined.lower()
    color = next((c for c in COLOR_WORDS if re.search(rf"(?:^|\W){re.escape(c)}(?:$|\W)", lowered)), None)
    size_match = SIZE_PATTERN.search(combined)
    size = size_match.group(1) if size_match else None

    # Build canonical tokens (alphanumeric + CJK)
    raw_tokens = re.findall(r"[a-z0-9]+|[\u4e00-\u9fff]+", lowered)
    stop_words = {"the", "and", "for", "with", "of", "in", "by", "official", "original", "new", "hot", "sale"}
    tokens = [t for t in raw_tokens if t not in stop_words and len(t) > 1]

    return NormalizedSpec(
        quantity_value=qty_val,
        quantity_unit=qty_unit,
        pack_count=pack_count,
        is_bundle=is_bundle,
        color=color,
        size=size,
        canonical_tokens=list(dict.fromkeys(tokens)),
    )
