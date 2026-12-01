"""Automated tests for ShelfSignal v0.5.0 Margin Defense & Action Decision Engine."""

from __future__ import annotations

import json
import tempfile
import unittest
from pathlib import Path

from click.testing import CliRunner
from fastapi.testclient import TestClient

from shelfsignal.api.app import create_app
from shelfsignal.cli.main import cli
from shelfsignal.demo.seeder import seed_demo_workspace
from shelfsignal.mcp.server import ShelfSignalMCPServer
from shelfsignal.strategy.margin import (
    RecommendedAction,
    SkuEconomics,
    compute_margin_floor_price,
    evaluate_margin_defense,
)


class TestV050MarginDefenseEngine(unittest.TestCase):
    def test_deterministic_margin_decisions(self) -> None:
        econ = SkuEconomics(
            own_price=39.90,
            cogs=21.00,
            platform_fee_pct=3.0,
            fulfillment_cost=4.50,
            min_margin_pct=20.0,
            currency="MYR",
        )
        # Floor price = (21 + 4.5) / (1 - 0.03 - 0.20) = 25.5 / 0.77 = 33.12
        self.assertEqual(compute_margin_floor_price(21.0, 3.0, 4.5, 20.0), 33.12)

        # Case 1: Competitor undercut breaches margin floor -> launch_voucher_or_bundle
        d1 = evaluate_margin_defense(econ, competitor_price=31.00, competitor_availability="in_stock", competitor_domain="rival.my")
        self.assertEqual(d1.recommended_action, RecommendedAction.LAUNCH_VOUCHER_OR_BUNDLE)
        self.assertTrue(d1.breaches_margin_floor)
        self.assertEqual(d1.suggested_price, 33.12)
        self.assertEqual(d1.max_safe_voucher, 6.78)
        self.assertTrue(d1.webhook_action_payload["requires_human_approval"])

        # Case 2: Competitor undercut stays above floor -> match_price
        d2 = evaluate_margin_defense(econ, competitor_price=35.90, competitor_availability="in_stock")
        self.assertEqual(d2.recommended_action, RecommendedAction.MATCH_PRICE)
        self.assertFalse(d2.breaches_margin_floor)
        self.assertEqual(d2.suggested_price, 35.90)

        # Case 3: Competitor out of stock -> capture_oos_demand (never discount!)
        d3 = evaluate_margin_defense(econ, competitor_price=30.00, competitor_availability="out_of_stock")
        self.assertEqual(d3.recommended_action, RecommendedAction.CAPTURE_OOS_DEMAND)
        self.assertEqual(d3.suggested_price, 39.90)

        # Case 4: Competitor more expensive -> hold_price
        d4 = evaluate_margin_defense(econ, competitor_price=44.00, competitor_availability="in_stock")
        self.assertEqual(d4.recommended_action, RecommendedAction.HOLD_PRICE)

    def test_api_cli_demo_and_mcp_margin_integration(self) -> None:
        with tempfile.TemporaryDirectory() as tmp:
            demo_db = Path(tmp) / "demo_v050.db"
            info = seed_demo_workspace(demo_db)
            ws_id = info["primary_workspace_id"]

            client = TestClient(create_app(db_path=str(demo_db), snapshot_dir=str(Path(tmp) / "snaps")))

            # Stateless API simulator
            sim = client.post(
                "/api/strategy/margin-defense",
                json={
                    "own_price": 39.90,
                    "cogs": 22.00,
                    "platform_fee_pct": 3.0,
                    "fulfillment_cost": 4.50,
                    "min_margin_pct": 20.0,
                    "competitor_price": 32.00,
                    "competitor_availability": "in_stock",
                    "currency": "MYR",
                },
            )
            self.assertEqual(sim.status_code, 200)
            self.assertEqual(sim.json()["recommended_action"], "launch_voucher_or_bundle")

            # Workspace-level automated strategy recommendations from seeded economics
            recs = client.get(f"/api/workspaces/{ws_id}/strategy/recommendations")
            self.assertEqual(recs.status_code, 200)
            self.assertGreaterEqual(len(recs.json()), 1)

            # CLI margin command
            runner = CliRunner()
            r_cli = runner.invoke(
                cli,
                ["margin", "--own-price", "39.90", "--cogs", "21.0", "--comp-price", "31.0", "--fulfillment", "4.5"],
            )
            self.assertEqual(r_cli.exit_code, 0)
            self.assertEqual(json.loads(r_cli.output)["recommended_action"], "launch_voucher_or_bundle")

            # MCP Server exposes 9 tools including shelfsignal_margin_defense
            mcp = ShelfSignalMCPServer(default_db_path=str(demo_db))
            tools = mcp.handle_request({"jsonrpc": "2.0", "id": 1, "method": "tools/list"})["result"]["tools"]
            self.assertEqual(len(tools), 9)
            m_call = mcp.handle_request(
                {
                    "jsonrpc": "2.0",
                    "id": 2,
                    "method": "tools/call",
                    "params": {
                        "name": "shelfsignal_margin_defense",
                        "arguments": {
                            "own_price": 39.90,
                            "cogs": 21.0,
                            "fulfillment_cost": 4.5,
                            "competitor_price": 30.0,
                            "competitor_availability": "out_of_stock",
                        },
                    },
                }
            )
            self.assertEqual(json.loads(m_call["result"]["content"][0]["text"])["recommended_action"], "capture_oos_demand")
            # close the app's SQLite connection so the temp dir can be removed (Windows)
            client.app.state.db.close()


    def test_v051_ux_endpoints_and_dashboard_features(self) -> None:
        with tempfile.TemporaryDirectory() as tmp:
            db_path = Path(tmp) / "ux.db"
            client = TestClient(create_app(db_path=str(db_path), snapshot_dir=str(Path(tmp) / "snaps")))

            # 1. One-click Demo Seed endpoint
            seed_res = client.post("/api/demo/seed")
            self.assertEqual(seed_res.status_code, 200)
            ws_id = seed_res.json()["primary_workspace_id"]

            # 2. Bulk URL import (drag & drop CSV/TXT backend)
            bulk = client.post(
                f"/api/workspaces/{ws_id}/monitors/bulk",
                json={"urls": ["https://store-x.example/p/1", "https://store-x.example/p/2", "https://store-x.example/p/1"]},
            )
            self.assertEqual(bulk.status_code, 200)
            self.assertEqual(bulk.json()["created_count"], 2)

            # 3. 1-Click Auto-Detect Selectors endpoint
            auto = client.post(
                "/api/adapters/auto-detect",
                json={
                    "site_domain": "shop.my",
                    "html": "<html><body><h1>Glow Cream</h1><span class='price-current'>RM 42.00</span><div class='stock-status'>In Stock</div></body></html>",
                },
            )
            self.assertEqual(auto.status_code, 200)
            self.assertIn("price", auto.json()["selectors"])

            # 4. Verify dashboard HTML contains all 5 UX upgrades
            html = client.get("/").text
            for marker in ("openCmdPalette", "urlDropzone", "field-chip", "drawerBackdrop", "toggleLang", "toastWrap"):
                self.assertIn(marker, html)
            # close the app's SQLite connection so the temp dir can be removed (Windows)
            client.app.state.db.close()


    def test_v100_us_first_promos_and_demo(self) -> None:
        from shelfsignal.parser.landed_price import compute_landed_price

        # US Subscribe & Save 15% + Free shipping over $50
        r1 = compute_landed_price(38.00, "USD", "Subscribe & Save 15%", "Free shipping over $50")
        self.assertEqual(r1.subscribe_save_unit_price, 32.30)
        self.assertEqual(r1.estimated_shipping_fee, 6.99)
        self.assertEqual(r1.effective_landed_price, 44.99)

        # US BOGO 50% off -> avg 25% off per unit
        r2 = compute_landed_price(48.00, "USD", "BOGO 50% off", "Free 2-day shipping")
        self.assertEqual(r2.bundle_effective_unit_price, 36.00)
        self.assertEqual(r2.estimated_shipping_fee, 0.0)

        # US $10 off $75+ threshold met
        r3 = compute_landed_price(80.00, "USD", "$10 off $75+", "$6.99 flat shipping")
        self.assertEqual(r3.effective_unit_price, 70.00)
        self.assertEqual(r3.estimated_shipping_fee, 6.99)
        self.assertEqual(r3.effective_landed_price, 76.99)

        # US Demo seeder uses USD
        with tempfile.TemporaryDirectory() as tmp:
            info = seed_demo_workspace(Path(tmp) / "us_demo.db")
            self.assertEqual(info["sample_landed_price"]["currency"], "USD")


    def test_v101_four_p0_us_fixes(self) -> None:
        from shelfsignal.adapters.registry import AdapterRegistry
        from shelfsignal.parser.landed_price import compute_landed_price
        from shelfsignal.parser.normalizer import normalize_specs, parse_price_text
        from shelfsignal.parser.validator import validate_observation
        from shelfsignal.schema.models import ProductObservation, TaskRunStatus

        # 1. CAD, GBP, EUR detection
        self.assertEqual(parse_price_text("C$ 54.99")[1], "CAD")
        self.assertEqual(parse_price_text("£31.99")[1], "GBP")
        self.assertEqual(parse_price_text("€29,90")[:2], (29.9, "EUR"))

        # 2. US weight oz vs fl oz + lb/lbs
        s_oz = normalize_specs("Espresso Beans 12 oz")
        s_fl = normalize_specs("Cleanser 16 fl oz")
        s_lb = normalize_specs("Coffee Bag 2 lb")
        self.assertEqual(s_oz.quantity_unit, "g")
        self.assertAlmostEqual(s_oz.quantity_value, 340.19, delta=0.5)
        self.assertEqual(s_fl.quantity_unit, "ml")
        self.assertEqual(s_lb.quantity_unit, "g")
        self.assertAlmostEqual(s_lb.quantity_value, 907.18, delta=0.5)

        # 3. Tailwind plain $ + Freight delivery
        reg = AdapterRegistry(declarative_dir="adapters")
        html = '<html><body><main><h1 class="text-3xl">Walnut Table</h1><span class="text-2xl">$1,299.00</span><span class="line-through">$1,599.00</span><div>Freight delivery: $149</div></main></body></html>'
        obs = reg.parse("https://home.example/p/table", html)
        self.assertEqual(obs.price, 1299.0)
        self.assertEqual(obs.currency, "USD")
        lp = compute_landed_price(obs.price, obs.currency, obs.promotion_text, obs.shipping_text)
        self.assertEqual(lp.estimated_shipping_fee, 149.0)

        # 4. Price=0 validation forces needs_manual_review
        prev = ProductObservation(source_url="https://x.com/1", site_domain="x.com", title="Widget", price=50.0, currency="USD")
        bad = reg.parse("https://x.com/1", '<html><body><h1>Widget</h1><div class="price">$0.00</div></body></html>')
        val = validate_observation(bad, previous=prev)
        self.assertFalse(val.passed)
        self.assertEqual(bad.status, TaskRunStatus.NEEDS_MANUAL_REVIEW)


    def test_v102_shopify_json_and_clean_module_entry(self) -> None:
        import subprocess, sys
        from shelfsignal.adapters.builtins import parse_shopify_product_json

        obs = parse_shopify_product_json(
            "https://fellowproducts.com/products/stagg-ekg-electric-pour-over-kettle",
            {
                "product": {
                    "title": "Stagg EKG Electric Kettle",
                    "vendor": "Fellow",
                    "product_type": "Kettles",
                    "variants": [{"title": "Matte Black", "price": "159.96", "compare_at_price": "199.95", "sku": "FEK-BLK", "available": True}],
                }
            },
        )
        self.assertEqual(obs.price, 159.96)
        self.assertEqual(obs.original_price, 199.95)
        self.assertEqual(obs.sku, "FEK-BLK")

        # Verify `python -m shelfsignal --version` has ZERO RuntimeWarning on stderr
        proc = subprocess.run([sys.executable, "-m", "shelfsignal", "--version"], capture_output=True, text=True)
        self.assertEqual(proc.returncode, 0)
        self.assertNotIn("RuntimeWarning", proc.stderr)


    def test_v103_domain_removeprefix_and_woo_api(self) -> None:
        from shelfsignal.adapters.builtins import parse_woocommerce_store_api_json
        from shelfsignal.parser.extractor import extract_product

        # Domain starting with "w" like webscraper.io must NOT lose its leading "w"!
        obs = extract_product("<html><body><h1>Test</h1><div class='price'>$19.99</div></body></html>", "https://webscraper.io/product/1")
        self.assertEqual(obs.site_domain, "webscraper.io")

        woo_obs = parse_woocommerce_store_api_json(
            {
                "name": "Artisan Espresso Roast 12 oz",
                "permalink": "https://www.roastery.example/product/espresso",
                "sku": "ESP-12OZ",
                "is_in_stock": True,
                "prices": {"price": "1850", "regular_price": "2200", "currency_code": "USD", "currency_minor_unit": 2},
            }
        )
        self.assertEqual(woo_obs.site_domain, "roastery.example")
        self.assertEqual(woo_obs.price, 18.50)
        self.assertEqual(woo_obs.original_price, 22.00)



    def test_v124_force_browser_compliance_and_status_code(self) -> None:
        from shelfsignal.worker.fetcher import HttpFirstFetcher
        fetcher = HttpFirstFetcher()
        res, obs = fetcher.fetch_and_extract("http://127.0.0.1:8000/admin", force_browser=True)
        self.assertIsNone(obs)
        self.assertEqual(res.status_code, 0)
        self.assertEqual(res.run_status.value, "restricted")


if __name__ == "__main__":
    unittest.main()
