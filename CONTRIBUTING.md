# Contributing to ShelfSignal

Contributions are welcome—especially declarative YAML adapters for public US DTC storefronts, parser edge-case fixtures, and unit tests.

## Quick Development Setup

```bash
pip install -r requirements.txt
PYTHONPATH=. python scripts/verify_release.py
```

## Adding a Declarative YAML Store Adapter (3 Minutes)

1. Copy `adapters/us_shopify_dtc_example.yaml` to `adapters/<your_store>.yaml`.
2. Set `domains`, `currency_hint`, and CSS `selectors` (`title`, `price`, `original_price`, `availability`, `sku`, `promotion_text`).
3. Verify your adapter locally using the Visual Adapter Studio (`python -m shelfsignal demo --serve`) or `python -m shelfsignal fetch <fixture.html>`.
4. Run `PYTHONPATH=. python scripts/verify_release.py` before opening a Pull Request.

## Compliance Policy

Pull Requests that introduce CAPTCHA bypasses, authentication/paywall circumvention, or `robots.txt` overrides will not be accepted. See [ACCEPTABLE_USE.md](ACCEPTABLE_USE.md).
