# Site Adapter & Plugin Development Guide (v0.2.0)

ShelfSignal v0.2.0 supports a full plugin architecture via `BaseSiteAdapter` and Python `entry_points`.

## Built-in Adapters

1. `ShopifySiteAdapter` (priority `20`): Detects Shopify storefronts and enriches vendor, SKU, and variant pricing from inline Shopify metadata.
2. `WooCommerceSiteAdapter` (priority `30`): Detects WooCommerce product pages and prioritizes `<ins>` sale prices over `<del>` compare-at prices.
3. `GenericSchemaAdapter` (priority `999`): Fallback covering custom CSS rules, JSON-LD, OpenGraph, Microdata, and multilingual heuristics.

## Writing a Custom Plugin Adapter

```python
from shelfsignal.adapters import BaseSiteAdapter
from shelfsignal.parser.extractor import extract_product

class MyStoreAdapter(BaseSiteAdapter):
    name = "mystore"
    priority = 15

    def can_handle(self, url: str, html: str) -> bool:
        return "mystore.example" in url

    def parse(self, url: str, html: str, selector_rule=None):
        return extract_product(html, url, selector_rule=selector_rule, parser_version="adapter:mystore-v1")
```

To publish as an auto-discovered pip plugin, declare an entry point in your package's `pyproject.toml`:

```toml
[project.entry-points."shelfsignal.adapters"]
mystore = "my_pkg.adapter:MyStoreAdapter"
```

Verify discovery via `shelfsignal adapters`.
