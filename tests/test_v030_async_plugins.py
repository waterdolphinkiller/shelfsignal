"""Fault-injection & stress tests for ShelfSignal v0.3.0 Async Engine & Plugin Architecture."""

from __future__ import annotations

import asyncio
import unittest
from pathlib import Path
from unittest.mock import MagicMock

from shelfsignal.adapters.base import BaseSiteAdapter
from shelfsignal.adapters.registry import AdapterRegistry
from shelfsignal.schema.models import ProductObservation, TaskRunStatus
from shelfsignal.worker.async_engine import (
    AsyncRobotsCache,
    CircuitState,
    DomainCircuitBreaker,
    EngineMetrics,
)
from shelfsignal.worker.async_fetcher import AsyncDomainRateLimiter, AsyncHttpFirstFetcher

ROOT_DIR = Path(__file__).resolve().parent.parent
FIXTURES_DIR = ROOT_DIR / "fixtures"
ADAPTERS_DIR = ROOT_DIR / "adapters"


class CrashingThirdPartyAdapter(BaseSiteAdapter):
    """Simulates a buggy community plugin that throws an exception during parse()."""

    name = "buggy_plugin"
    priority = 1

    def can_handle(self, url: str, html: str) -> bool:
        return True

    def match_score(self, url: str, html: str) -> float:
        return 1.0  # Wins selection, then crashes!

    def parse(self, url: str, html: str, selector_rule=None) -> ProductObservation:
        raise RuntimeError("Simulated third-party plugin crash!")


class TestV030AsyncEngineAndPlugins(unittest.TestCase):

    def test_monitor_reads_hold_connection_lock_through_row_conversion(self) -> None:
        import sqlite3
        from concurrent.futures import ThreadPoolExecutor
        from shelfsignal.storage.database import ShelfSignalDB

        db = ShelfSignalDB(":memory:")
        self.addCleanup(db.close)
        ws = db.register_user("read@example.org", "test-pass")["default_workspace_id"]
        monitor = db.create_monitor(ws, "https://example.org/p", "example.org")

        def other_thread_can_enter():
            lock = db._conn._lock
            if not lock.acquire(blocking=False):
                return False
            lock.release()
            return True

        observed = []
        with ThreadPoolExecutor(max_workers=1) as pool:
            def record_lock_state(cursor, row):
                observed.append(pool.submit(other_thread_can_enter).result(timeout=5))
                return sqlite3.Row(cursor, row)

            db._conn._raw.row_factory = record_lock_state
            self.assertEqual(db.get_monitor(monitor["id"]), monitor)
            self.assertEqual(db.list_monitors(ws), [monitor])
            self.assertTrue(pool.submit(other_thread_can_enter).result(timeout=5))
        self.assertEqual(observed, [False, False])

    def test_circuit_breaker_short_circuits_on_429_and_recovers(self) -> None:
        cb = DomainCircuitBreaker(failure_threshold=3, cooldown_sec=30.0)
        self.assertTrue(cb.allow_request("rate.example", now=100.0)[0])

        # 429 triggers immediate open honoring Retry-After
        state = cb.record_failure("rate.example", "http_429_rate_limited", immediate_open=True, retry_after_sec=45.0, now=100.0)
        self.assertEqual(state, CircuitState.OPEN)
        allowed, reason = cb.allow_request("rate.example", now=120.0)
        self.assertFalse(allowed)
        self.assertIn("circuit_open:rate.example", reason)

        # After cooldown -> HALF_OPEN probe -> success closes circuit
        allowed2, reason2 = cb.allow_request("rate.example", now=150.0)
        self.assertTrue(allowed2)
        self.assertEqual(reason2, "half_open_probe")
        cb.record_success("rate.example")
        self.assertEqual(cb.snapshot()["rate.example"]["state"], "closed")

    def test_single_flight_async_robots_cache(self) -> None:
        robots_calls = {"count": 0}

        async def fake_get(url: str, headers=None, timeout=5.0):
            await asyncio.sleep(0.01)
            resp = MagicMock()
            if url.endswith("/robots.txt"):
                robots_calls["count"] += 1
                resp.status_code = 200
                resp.text = "User-agent: *\nDisallow: /secret/\nCrawl-delay: 0\n"
                resp.headers = {}
            else:
                resp.status_code = 200
                resp.text = (FIXTURES_DIR / "en_product_before.html").read_text(encoding="utf-8")
                resp.headers = {}
            return resp

        async def _run():
            cache = AsyncRobotsCache()
            urls = [f"https://singleflight.example/products/{i}" for i in range(12)]
            results = await asyncio.gather(*(cache.can_fetch(u, async_get_fn=fake_get) for u in urls))
            self.assertTrue(all(r.allowed for r in results))
            # Single-flight lock must guarantee only ONE remote robots.txt fetch!
            self.assertEqual(robots_calls["count"], 1)
            blocked = await cache.can_fetch("https://singleflight.example/secret/x", async_get_fn=fake_get)
            self.assertFalse(blocked.allowed)

        asyncio.run(_run())

    def test_transient_503_retries_but_429_hard_stops_and_trips_circuit(self) -> None:
        html_ok = (FIXTURES_DIR / "en_product_before.html").read_text(encoding="utf-8")
        attempts = {"flaky": 0, "limited": 0}

        async def fake_get(url: str, headers=None, timeout=5.0):
            resp = MagicMock()
            resp.headers = {}
            if "flaky.example" in url:
                attempts["flaky"] += 1
                if attempts["flaky"] == 1:
                    resp.status_code = 503
                    resp.text = "Service Unavailable"
                else:
                    resp.status_code = 200
                    resp.text = html_ok
            else:
                attempts["limited"] += 1
                resp.status_code = 429
                resp.headers = {"Retry-After": "60"}
                resp.text = "Too Many Requests"
            return resp

        async def _run():
            metrics = EngineMetrics()
            fetcher = AsyncHttpFirstFetcher(
                max_retries=2,
                retry_base_sec=0.005,
                rate_limiter=AsyncDomainRateLimiter(default_min_interval_sec=0.0),
                metrics=metrics,
                respect_robots=False,
                async_get_fn=fake_get,
            )
            # Flaky 503 recovers on retry #2
            res1, obs1 = await fetcher.fetch_and_extract("https://flaky.example/products/a")
            self.assertEqual(res1.run_status, TaskRunStatus.SUCCESS)
            self.assertEqual(obs1.price, 39.90)
            self.assertEqual(attempts["flaky"], 2)
            self.assertEqual(metrics.retries_total, 1)

            # 429 must NEVER retry and must trip circuit breaker for subsequent URLs
            res2, _ = await fetcher.fetch_and_extract("https://limited.example/products/1")
            self.assertEqual(res2.run_status, TaskRunStatus.RESTRICTED)
            self.assertEqual(attempts["limited"], 1)

            res3, _ = await fetcher.fetch_and_extract("https://limited.example/products/2")
            self.assertEqual(res3.run_status, TaskRunStatus.RESTRICTED)
            self.assertIn("circuit_open:limited.example", res3.error_reason)
            self.assertEqual(attempts["limited"], 1)  # Zero extra network call!
            self.assertEqual(metrics.circuit_short_circuits, 1)
            self.assertIn("shelfsignal_circuit_short_circuits_total 1", metrics.to_prometheus_text())

        asyncio.run(_run())

    def test_plugin_fault_isolation_and_declarative_yaml_adapter(self) -> None:
        reg = AdapterRegistry(declarative_dir=ADAPTERS_DIR)
        self.assertIn("kl_beauty_example", reg.list_adapters())

        # Declarative YAML adapter parses custom KL store with zero Python code
        kl_html = """
        <html><body>
          <h1 class="kb-title">KL Botanical Toner 200ml</h1>
          <span class="kb-sale-price">52.00</span>
          <span class="kb-rrp">68.00</span>
          <div class="kb-stock-tag">Ready Stock KL</div>
          <div class="kb-promo">Merdeka Sale</div>
        </body></html>
        """
        obs_kl = reg.parse("https://klbeauty.example/products/toner-200ml", kl_html)
        self.assertEqual(obs_kl.title, "KL Botanical Toner 200ml")
        self.assertEqual(obs_kl.price, 52.0)
        self.assertEqual(obs_kl.currency, "MYR")
        self.assertEqual(obs_kl.brand, "KLBeauty")
        self.assertIn("declarative:kl_beauty_example", obs_kl.extractor_sources)

        # Fault isolation: crashing plugin must not break extraction; falls back cleanly!
        reg.register(CrashingThirdPartyAdapter())
        en_html = (FIXTURES_DIR / "en_product_before.html").read_text(encoding="utf-8")
        obs_safe = reg.parse("https://glowmy.example/products/cleanser-500ml", en_html)
        self.assertEqual(obs_safe.price, 39.90)
        self.assertTrue(any(e["adapter"] == "buggy_plugin" for e in reg.plugin_errors))


    def test_v031_all_last_mile_wirings(self) -> None:
        import concurrent.futures
        import tempfile
        from fastapi.testclient import TestClient
        from shelfsignal.ai.assistant import LLMProviderAdapter
        from shelfsignal.api.app import create_app
        from shelfsignal.storage.database import ShelfSignalDB

        # 1. Verify pre_fetch hook executes before HTTP request
        seen_headers = {}

        class HeaderHookAdapter(BaseSiteAdapter):
            name = "header_hook"
            priority = 5
            supported_domains = ("hooked.example",)

            def can_handle(self, url: str, html: str) -> bool:
                return "hooked.example" in url

            def pre_fetch(self, url: str, headers: dict) -> dict:
                headers["X-ShelfSignal-Plugin"] = "hooked-v1"
                return headers

            def parse(self, url: str, html: str, selector_rule=None):
                return ProductObservation(source_url=url, site_domain="hooked.example", title="Hooked", price=10.0, currency="MYR")

        async def fake_get(url: str, headers=None, timeout=5.0):
            seen_headers.update(headers or {})
            r = MagicMock()
            r.status_code = 200
            r.headers = {}
            r.text = (FIXTURES_DIR / "en_product_before.html").read_text(encoding="utf-8")
            return r

        reg = AdapterRegistry()
        reg.register(HeaderHookAdapter())
        fetcher = AsyncHttpFirstFetcher(
            adapters=reg,
            rate_limiter=AsyncDomainRateLimiter(default_min_interval_sec=0.0),
            respect_robots=False,
            async_get_fn=fake_get,
        )
        asyncio.run(fetcher.fetch_and_extract("https://hooked.example/p/1"))
        self.assertEqual(seen_headers.get("X-ShelfSignal-Plugin"), "hooked-v1")

        # 2. Verify thread-safe concurrent SQLite WAL writes via RLock
        with tempfile.TemporaryDirectory() as tmp:
            db_path = Path(tmp) / "concurrent.db"
            db = ShelfSignalDB(db_path)
            u = db.register_user("conc@test.my", "pass1234", "Conc")
            ws = u["default_workspace_id"]

            def _add(i: int):
                return db.create_monitor(ws, f"https://s{i}.example/p/{i}", f"s{i}.example")

            with concurrent.futures.ThreadPoolExecutor(max_workers=8) as ex:
                res = list(ex.map(_add, range(24)))
            self.assertEqual(len(res), 24)
            self.assertEqual(len(db.list_monitors(ws)), 24)
            db.close()

            # 3. Verify FastAPI /api/metrics, /api/metrics/prometheus & /api/adapters
            client = TestClient(create_app(db_path=str(db_path)))
            self.assertEqual(client.get("/api/metrics").status_code, 200)
            prom = client.get("/api/metrics/prometheus")
            self.assertEqual(prom.status_code, 200)
            self.assertIn("shelfsignal_requests_total", prom.text)
            self.assertEqual(client.get("/api/adapters").status_code, 200)
            # close the app's SQLite connection so the temp dir can be removed (Windows)
            client.app.state.db.close()

        # 4. Verify LLMProviderAdapter budget circuit breaker (offline safe)
        llm = LLMProviderAdapter(provider="openai", api_key="test-key", max_tokens_budget=100)
        self.assertTrue(llm.is_remote_enabled)
        llm.tokens_used = 150
        self.assertFalse(llm.is_remote_enabled)
        self.assertIsNone(llm.complete_json("sys", "user"))


if __name__ == "__main__":
    unittest.main()
