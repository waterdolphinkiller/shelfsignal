"""Automated tests for ShelfSignal v0.2.0 engine upgrades (AsyncIO, Adapters, Blocking, EventBus, SnapshotStore, MCP)."""

from __future__ import annotations

import asyncio
import json
import tempfile
import unittest
from pathlib import Path
from unittest.mock import MagicMock

from shelfsignal.adapters.base import BaseSiteAdapter
from shelfsignal.adapters.registry import AdapterRegistry
from shelfsignal.events.bus import EventBus
from shelfsignal.matcher.blocking import ProductBlockingIndex
from shelfsignal.mcp.server import ShelfSignalMCPServer
from shelfsignal.parser.dom_backend import FastDOM
from shelfsignal.schema.models import MatchLevel, ProductObservation, TaskRunStatus
from shelfsignal.storage.backends import LocalGzipSnapshotStore, S3SnapshotStore
from shelfsignal.storage.database import ShelfSignalDB
from shelfsignal.worker.async_fetcher import AsyncDomainRateLimiter, AsyncHttpFirstFetcher
from shelfsignal.worker.async_runner import AsyncShelfSignalWorker

FIXTURES_DIR = Path(__file__).resolve().parent.parent / "fixtures"


class CustomToyAdapter(BaseSiteAdapter):
    name = "custom_toy"
    priority = 10

    def can_handle(self, url: str, html: str) -> bool:
        return "toy.example" in url

    def parse(self, url: str, html: str, selector_rule=None) -> ProductObservation:
        return ProductObservation(
            source_url=url,
            site_domain="toy.example",
            title="Custom Toy Adapter Item",
            price=88.0,
            currency="MYR",
            confidence=0.99,
            parser_version="adapter:custom_toy",
        )


class TestV020EngineUpgrades(unittest.TestCase):
    def test_fastdom_and_builtin_plus_custom_adapters(self) -> None:
        shopify_html = """
        <html><head><script src="https://cdn.shopify.com/s/files/theme.js"></script></head>
        <body>
          <h1>Glow Serum 30ml</h1>
          <div class="price-current">RM 59.00</div>
          <script>var meta = {"product": {"vendor": "GlowLab", "variants": [{"name": "30ml", "sku": "GL-30", "price": 5900}]}};</script>
        </body></html>
        """
        woo_html = """
        <html class="woocommerce"><body class="single-product">
          <h1 class="product_title">Kopi Arabica 250g</h1>
          <p class="price"><del><span class="woocommerce-Price-amount">RM 45.00</span></del>
          <ins><span class="woocommerce-Price-amount">RM 35.00</span></ins></p>
          <p class="stock">In Stock</p>
          <span class="sku">KOPI-250</span>
        </body></html>
        """
        dom = FastDOM(woo_html)
        self.assertEqual(dom.css_first("h1.product_title").text(), "Kopi Arabica 250g")

        reg = AdapterRegistry()
        self.assertIn("shopify", reg.list_adapters())
        self.assertIn("woocommerce", reg.list_adapters())

        obs_shop = reg.parse("https://shop.example/products/serum", shopify_html)
        self.assertEqual(obs_shop.brand, "GlowLab")
        self.assertEqual(obs_shop.sku, "GL-30")
        self.assertIn("adapter:shopify", obs_shop.extractor_sources)

        obs_woo = reg.parse("https://kopi.example/product/arabica", woo_html)
        self.assertEqual(obs_woo.price, 35.0)
        self.assertEqual(obs_woo.original_price, 45.0)
        self.assertIn("adapter:woocommerce", obs_woo.extractor_sources)

        reg.register(CustomToyAdapter())
        obs_custom = reg.parse("https://toy.example/p/1", "<html></html>")
        self.assertEqual(obs_custom.title, "Custom Toy Adapter Item")

    def test_blocking_index_reduces_comparisons(self) -> None:
        items = []
        for i in range(80):
            brand = f"Brand{i % 20}"
            domain = "site-a.example" if i < 40 else "site-b.example"
            items.append(
                (
                    f"m_{i}",
                    ProductObservation(
                        source_url=f"https://{domain}/p/{i}",
                        site_domain=domain,
                        title=f"{brand} Moisturizer 500ml",
                        brand=brand,
                        sku=f"{brand}-500",
                        price=40.0,
                        currency="MYR",
                    ),
                )
            )
        idx = ProductBlockingIndex()
        matches, stats = idx.find_matches(items, min_level=MatchLevel.LIKELY, cross_domain_only=True)
        self.assertGreaterEqual(len(matches), 20)
        self.assertGreater(stats.reduction_percent, 80.0)

    def test_event_bus_and_snapshot_stores(self) -> None:
        bus = EventBus()
        seen = []
        bus.subscribe("change.price_drop", lambda p: seen.append(("sync", p)))

        async def _async_handler(p):
            seen.append(("async", p))

        bus.subscribe("*", _async_handler)
        asyncio.run(bus.publish_async("change.price_drop", {"sku": "A1"}))
        self.assertEqual(len(seen), 2)

        with tempfile.TemporaryDirectory() as tmp:
            store = LocalGzipSnapshotStore(tmp)
            uri = store.put("snap_1", "<html>hello</html>")
            self.assertEqual(store.get(uri), "<html>hello</html>")
            self.assertTrue(store.delete(uri))

        # Mocked S3SnapshotStore
        fake_s3 = MagicMock()
        stored_blobs = {}

        def fake_put(Bucket, Key, Body, **kwargs):
            stored_blobs[(Bucket, Key)] = Body

        def fake_get(Bucket, Key):
            m = MagicMock()
            m.read.return_value = stored_blobs[(Bucket, Key)]
            return {"Body": m}

        fake_s3.put_object.side_effect = fake_put
        fake_s3.get_object.side_effect = fake_get
        s3_store = S3SnapshotStore(bucket="shelf-bucket", client=fake_s3)
        s3_uri = s3_store.put("s1", "<html>r2-test</html>")
        self.assertTrue(s3_uri.startswith("s3://shelf-bucket/"))
        self.assertEqual(s3_store.get(s3_uri), "<html>r2-test</html>")

    def test_async_worker_end_to_end(self) -> None:
        en_before = (FIXTURES_DIR / "en_product_before.html").read_text(encoding="utf-8")
        en_after = (FIXTURES_DIR / "en_product_after.html").read_text(encoding="utf-8")
        state = {"run": 0}

        async def fake_async_get(url: str, headers=None, timeout=10.0):
            await asyncio.sleep(0.005)
            resp = MagicMock()
            resp.status_code = 200
            resp.headers = {}
            resp.text = en_before if state["run"] == 0 else en_after
            return resp

        with tempfile.TemporaryDirectory() as tmp:
            db = ShelfSignalDB(Path(tmp) / "async.db")
            reg = db.register_user("async@test.my", "pass1234", "Async Op")
            ws_id = reg["default_workspace_id"]
            db.create_monitor(ws_id, "https://glowmy.example/p/1", "glowmy.example")

            bus = EventBus()
            emitted_events = []
            bus.subscribe("change.price_drop", lambda ev: emitted_events.append(ev))

            fetcher = AsyncHttpFirstFetcher(
                rate_limiter=AsyncDomainRateLimiter(default_min_interval_sec=0.0),
                respect_robots=False,
                async_get_fn=fake_async_get,
            )
            worker = AsyncShelfSignalWorker(
                db=db,
                fetcher=fetcher,
                snapshot_store=LocalGzipSnapshotStore(Path(tmp) / "snaps"),
                event_bus=bus,
            )

            out1 = asyncio.run(worker.run_workspace(ws_id, max_concurrency=4))
            self.assertEqual(out1[0].run_status, TaskRunStatus.SUCCESS)
            state["run"] = 1
            out2 = asyncio.run(worker.run_workspace(ws_id, max_concurrency=4))
            self.assertEqual(out2[0].observation.price, 34.90)
            self.assertEqual(len(emitted_events), 1)
            db.close()

    def test_mcp_server_jsonrpc_protocol(self) -> None:
        server = ShelfSignalMCPServer()
        init_resp = server.handle_request({"jsonrpc": "2.0", "id": 1, "method": "initialize"})
        self.assertEqual(init_resp["result"]["serverInfo"]["name"], "shelfsignal-mcp")

        list_resp = server.handle_request({"jsonrpc": "2.0", "id": 2, "method": "tools/list"})
        tool_names = [t["name"] for t in list_resp["result"]["tools"]]
        self.assertIn("shelfsignal_fetch_product", tool_names)
        self.assertIn("shelfsignal_query_changes", tool_names)

        call_resp = server.handle_request(
            {
                "jsonrpc": "2.0",
                "id": 3,
                "method": "tools/call",
                "params": {
                    "name": "shelfsignal_diff_products",
                    "arguments": {
                        "before_target": str(FIXTURES_DIR / "en_product_before.html"),
                        "after_target": str(FIXTURES_DIR / "en_product_after.html"),
                    },
                },
            }
        )
        self.assertFalse(call_resp["result"]["isError"])
        payload = json.loads(call_resp["result"]["content"][0]["text"])
        self.assertGreaterEqual(payload["count"], 2)


if __name__ == "__main__":
    unittest.main()
