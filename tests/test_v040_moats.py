"""End-to-end tests for ShelfSignal v0.4.0's 5 competitive moats."""

from __future__ import annotations

import asyncio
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
from shelfsignal.parser.landed_price import compute_landed_price
from shelfsignal.storage.database import ShelfSignalDB
from shelfsignal.worker.catalog import CatalogDiscoveryEngine
from shelfsignal.worker.scheduler import ShelfSignalScheduler

FIXTURES_DIR = Path(__file__).resolve().parent.parent / "fixtures"


class TestV040CompetitiveMoats(unittest.TestCase):
    def test_effective_landed_price_sea_promos_and_shipping(self) -> None:
        # 1. Below free shipping threshold + RM5 voucher
        r1 = compute_landed_price(34.90, "MYR", "Flash Deal RM5 off", "Free shipping over RM80")
        self.assertEqual(r1.effective_unit_price, 29.90)
        self.assertEqual(r1.estimated_shipping_fee, 8.0)
        self.assertEqual(r1.effective_landed_price, 37.90)

        # 2. Above free shipping threshold + min spend promo
        r2 = compute_landed_price(120.0, "MYR", "满RM100减RM15", "Free shipping over RM100")
        self.assertEqual(r2.effective_unit_price, 105.0)
        self.assertEqual(r2.estimated_shipping_fee, 0.0)
        self.assertEqual(r2.effective_landed_price, 105.0)

        # 3. BOGO unit cost calculation
        r3 = compute_landed_price(60.0, "MYR", "Buy 2 Free 1", "Free shipping")
        self.assertEqual(r3.bundle_effective_unit_price, 40.0)

    def test_catalog_discovery_added_removed_and_auto_enroll(self) -> None:
        cat_v1 = (FIXTURES_DIR / "category_list.html").read_text(encoding="utf-8")
        cat_v2 = """
        <html><body>
          <div class="product-card"><a href="/products/cleanser-500ml"><h2 class="product-title">HydraGlow Ceramide Cleanser 500ml</h2></a><span class="price">RM 39.90</span></div>
          <div class="product-card"><a href="/products/serum-30ml"><h2 class="product-title">HydraGlow Niacinamide Serum 30ml</h2></a><span class="price">RM 55.00</span></div>
          <div class="product-card"><a href="/products/sunscreen-spf50"><h2 class="product-title">HydraGlow UV Gel SPF50 50ml</h2></a><span class="price">RM 48.00</span></div>
        </body></html>
        """
        with tempfile.TemporaryDirectory() as tmp:
            db = ShelfSignalDB(Path(tmp) / "cat.db")
            reg = db.register_user("cat@test.my", "pass1234", "Cat")
            ws_id = reg["default_workspace_id"]
            eng = CatalogDiscoveryEngine(db)

            out1 = eng.scan_catalog_html(ws_id, "https://glowmy.example/collections/skincare", cat_v1)
            self.assertEqual(out1.total_found, 3)

            out2 = eng.scan_catalog_html(ws_id, "https://glowmy.example/collections/skincare", cat_v2, auto_enroll=True)
            self.assertEqual(len(out2.added_items), 1)
            self.assertEqual(len(out2.removed_urls), 1)
            self.assertEqual(len(out2.enrolled_monitor_ids), 1)
            ev_types = {e.event_type.value for e in out2.events}
            self.assertEqual(ev_types, {"product_added", "product_removed"})
            db.close()

    def test_demo_seeder_svg_report_scheduler_adapter_studio_and_mcp(self) -> None:
        with tempfile.TemporaryDirectory() as tmp:
            demo_db = Path(tmp) / "demo.db"
            info = seed_demo_workspace(demo_db)
            ws_id = info["primary_workspace_id"]
            self.assertEqual(info["monitors_seeded"], 4)

            app = create_app(db_path=str(demo_db), snapshot_dir=str(Path(tmp) / "snaps"))
            client = TestClient(app)

            # 1. Comparison table includes effective_landed_price
            comp = client.get(f"/api/workspaces/{ws_id}/comparison").json()
            self.assertTrue(any(c.get("effective_landed_price") is not None for c in comp))

            # 2. Branded HTML weekly report contains inline SVG price trend chart & Print/PDF button
            rep = client.get(f"/api/workspaces/{ws_id}/report?fmt=html")
            self.assertEqual(rep.status_code, 200)
            self.assertIn("<svg", rep.text)
            self.assertIn("Print / Save as PDF", rep.text)

            # 3. Scheduler status endpoint works
            sched = client.get("/api/scheduler/status").json()
            self.assertIn("currently_due", sched)

            # 4. Visual YAML Adapter Studio preview endpoint works
            preview = client.post(
                "/api/adapters/preview-yaml",
                json={
                    "name": "penang_shop",
                    "domains": ["penang.example"],
                    "currency_hint": "MYR",
                    "selectors": {"title": "h1.p-name", "price": ".p-price"},
                    "sample_url": "https://penang.example/p/1",
                    "sample_html": "<h1 class='p-name'>White Coffee 3in1</h1><span class='p-price'>RM 18.90</span>",
                },
            ).json()
            self.assertEqual(preview["extracted"]["price"], 18.90)
            self.assertIn("penang_shop", preview["yaml"])

            # 5. CLI demo & landed-price commands
            runner = CliRunner()
            r_lp = runner.invoke(cli, ["landed-price", "34.90", "--currency", "MYR", "--promo", "RM5 off", "--shipping", "Free shipping over RM80"])
            self.assertEqual(r_lp.exit_code, 0)
            self.assertEqual(json.loads(r_lp.output)["effective_landed_price"], 37.90)

            # 6. MCP Server now exposes 8 tools including landed_price & discover_catalog
            mcp = ShelfSignalMCPServer(default_db_path=str(demo_db))
            tools = mcp.handle_request({"jsonrpc": "2.0", "id": 1, "method": "tools/list"})["result"]["tools"]
            self.assertGreaterEqual(len(tools), 8)
            lp_call = mcp.handle_request(
                {
                    "jsonrpc": "2.0",
                    "id": 2,
                    "method": "tools/call",
                    "params": {"name": "shelfsignal_landed_price", "arguments": {"price": 60.0, "promotion_text": "Buy 2 Free 1"}},
                }
            )
            self.assertEqual(json.loads(lp_call["result"]["content"][0]["text"])["bundle_effective_unit_price"], 40.0)
            # close the app's SQLite connection so the temp dir can be removed (Windows)
            app.state.db.close()


    def test_v041_edge_case_hardening(self) -> None:
        # 1. "Save 30%" must NOT be misparsed as "Save RM 3"
        lp = compute_landed_price(34.90, "MYR", "Save 30%", "Free shipping over RM80")
        self.assertEqual(lp.effective_unit_price, 34.90)
        self.assertEqual(lp.promo_savings_per_unit, 0.0)
        self.assertEqual(lp.effective_landed_price, 42.90)

        # 2. Empty catalog page must NOT mass-delist previously seen SKUs
        cat_v1 = (FIXTURES_DIR / "category_list.html").read_text(encoding="utf-8")
        with tempfile.TemporaryDirectory() as tmp:
            db = ShelfSignalDB(Path(tmp) / "guard.db")
            ws_id = db.register_user("g@test.my", "pass1234", "G")["default_workspace_id"]
            eng = CatalogDiscoveryEngine(db)
            eng.scan_catalog_html(ws_id, "https://glowmy.example/collections/skincare", cat_v1)
            empty_out = eng.scan_catalog_html(ws_id, "https://glowmy.example/collections/skincare", "<html><body>502 Error</body></html>")
            self.assertEqual(empty_out.warning, "empty_catalog_page_aborted_delist")
            self.assertEqual(len(empty_out.removed_urls), 0)
            db.close()

        # 3. Dashboard picker includes DOMParser XSS sanitizer
        dash = (Path(__file__).resolve().parent.parent / "shelfsignal" / "api" / "dashboard.html").read_text(encoding="utf-8")
        self.assertIn("sanitizeHtmlForPicker", dash)


if __name__ == "__main__":
    unittest.main()
