# Change Event Specification

ShelfSignal emits a `ChangeEvent` whenever a verified observation differs meaningfully from the previous valid observation.

## Supported Event Types

- `price_drop` / `price_increase`: Same-currency numeric price changes (`>= 0.01`).
- `currency_change`: Currency code changed (e.g. `MYR -> SGD`); explicitly isolated so it never fires a false price-drop alert.
- `original_price_change`: Compare-at / list price updated.
- `stock_out` / `restocked` / `availability_change`: Inventory transitions with optional consecutive out-of-stock confirmation.
- `product_added` / `product_removed`: First baseline capture or removed SKU.
- `variant_change`: New or removed variant/pack options.
- `title_change`, `promotion_change`, `shipping_change`: Merchandising and delivery term updates.
- `extraction_failed` / `layout_changed`: Parser failure or suspected site redesign requiring automated repair or review.

## Evidence Chain Fields

Every event carries `source_url`, `before_snapshot_id`, `after_snapshot_id`, `parser_version`, `confidence`, `detected_at`, and `useful_feedback` (supporting the North Star metric: Weekly Useful Change Events).
