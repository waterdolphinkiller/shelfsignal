# Changelog

## v1.3.0 (2026-11-28)
- Unified package, CLI, README, static site, and social card (`og-card.png`) version to `v1.3.0`.
- Added US WooCommerce (`us_woocommerce_example.yaml`) and US BigCommerce (`us_bigcommerce_example.yaml`) starter YAML adapters.
- Added `scripts/verify_release.py` one-command release gatekeeper and wired Python 3.13 + full site/dashboard checks into GitHub Actions CI.
- Improved dashboard keyboard accessibility (`:focus-visible`, ARIA labels) and narrow-screen `.tabs` horizontal scrolling.
- Added `CHANGELOG.md` and `CONTRIBUTING.md`.

## v1.2.4 (2026-11-28)
- Enforced `validate_public_url` (SSRF guard), `robots.txt`, rate limiting, and `status_code=0` safety in `force_browser=True` mode with dedicated regression test (32/32 tests passing).
- Aligned CLI documentation flags (`landed-price 32.99`, `--comp-price`) across `site/` and CLI help text.

## v1.2.0 – v1.2.3 (2026-11-28)
- Upgraded `site/` to November 2026 SEO/GEO/AEO standards: 4-page US storytelling topic cluster, `llms-full.txt`, Cloudflare `Content-Signal` + 19 AI crawlers in `robots.txt`, 11 canonicals + `og-card.png`, 26 JSON-LD blocks, 7 AEO TL;DR blocks, and `scripts/set_site_domain.py`.
- Upgraded `dashboard.html` with 3-step Quick Start bar, `Promo Active` / `Shipping Added` quick filter chips, drag-to-reorder saved filter views with non-blocking inline input, `escHtml()` XSS sanitization, and end-to-end **Browser Mode (JS)** trigger.

## v1.0.0 – v1.1.0 (2026-11-27)
- US-First market pivot (`USD` defaults, US shipping thresholds, BOGO 50% off, Subscribe & Save 15%, `EN / 华语` toggle).
- AsyncIO HTTP-first crawler, single-flight `robots.txt` cache, 429/403 circuit breaker, O(N) spec-aware SKU matcher, COGS Margin Defense engine, 9-tool stdio MCP server, and Playwright Shopify Plus fallback.
