# Product Schema Specification (`shelfsignal-schema`)

Every extracted public product page is normalized into `ProductObservation`.

## Core Fields

| Field | Type | Required | Description |
|---|---|---|---|
| `source_url` | string | Yes | Original public product URL |
| `site_domain` | string | Yes | Normalized hostname without `www.` |
| `page_type` | enum | Yes | `product_detail`, `product_list`, `category`, `pricing`, `content` |
| `title` | string | No | Original product title preserved in source language |
| `brand` | string | No | Brand name from JSON-LD/meta/DOM |
| `sku` / `gtin` / `mpn` | string | No | Standard or store-level product identifiers |
| `variant` / `variants` | string / list | No | Active variant and list of available variant options |
| `price` / `original_price` | float | No | Numeric current price and compare-at price |
| `currency` | string | No | ISO 4217 code (`MYR`, `SGD`, `USD`, `IDR`, `THB`, `VND`, `CNY`) |
| `discount_percent` | float | No | Calculated when `original_price > price > 0` |
| `availability` | enum | Yes | `in_stock`, `out_of_stock`, `limited_stock`, `preorder`, `discontinued`, `unknown` |
| `promotion_text` | string | No | Extracted discount or bundle promo copy |
| `shipping_text` | string | No | Free shipping threshold or delivery promise |
| `normalized_spec` | object | Yes | Canonical `quantity_value`, `quantity_unit`, `pack_count`, `is_bundle`, `color`, `size` |
| `confidence` | float | Yes | Deterministic 0–1 score computed from extractor source priority & cross-source agreement |
| `parser_version` | string | Yes | Built-in or versioned custom selector tag |
| `status` | enum | Yes | `success`, `partial_success`, `failed`, `restricted`, `needs_manual_review` |

Export machine-readable JSON Schemas anytime:

```bash
shelfsignal schema --out schemas.json
```
