"""Comprehensive automated test suite for ShelfSignal open-source platform."""

from __future__ import annotations

import json
import tempfile
import unittest
from pathlib import Path
from unittest.mock import MagicMock

from click.testing import CliRunner
from fastapi.testclient import TestClient

from shelfsignal.ai.assistant import (
    natural_language_query,
    propose_page_selectors,
    repair_parser_with_gate,
    summarize_changes_with_evidence,
)
from shelfsignal.alerts.engine import AlertEngine, sign_webhook_payload
from shelfsignal.api.app import create_app
from shelfsignal.cli.main import cli
from shelfsignal.detector.engine import detect_changes
from shelfsignal.matcher.engine import match_products
from shelfsignal.parser.extractor import (
    classify_page_type,
    detect_js_spa_shell,
    extract_listing_items,
    extract_product,
)
from shelfsignal.parser.normalizer import (
    detect_language,
    normalize_availability,
    normalize_specs,
    parse_price_text,
)
from shelfsignal.parser.validator import run_parser_test_suite, validate_observation
from shelfsignal.reports.generator import (
    discount_checker,
    export_csv,
    generate_agency_weekly_report,
    price_change_calculator,
    structured_data_tester,
)
from shelfsignal.schema.models import (
    AlertRule,
    AvailabilityStatus,
    ChangeEventType,
    MatchLevel,
    MatchReviewStatus,
    PageType,
    ParserSelectorRule,
    ProductObservation,
    TaskRunStatus,
    export_json_schemas,
)
from shelfsignal.storage.database import ShelfSignalDB
from shelfsignal.worker.compliance import (
    RobotsComplianceChecker,
    detect_access_restriction,
    validate_public_url,
)
from shelfsignal.worker.fetcher import (
    HttpFirstFetcher,
    read_compressed_snapshot,
    save_compressed_snapshot,
)
from shelfsignal.worker.runner import ShelfSignalWorker

FIXTURES_DIR = Path(__file__).resolve().parent.parent / "fixtures"


class TestNormalizerAndParser(unittest.TestCase):
    def test_price_currency_boundaries(self) -> None:
        for text, expected in [
            ("RM 1299.90", (1299.90, "MYR", None, None)),
            ("RM 1299 - 1599", (1299, "MYR", 1299, 1599)),
            ("US$89.90", (89.90, "USD", None, None)),
            ("RM99.90", (99.90, "MYR", None, None)),
            ("S$89", (89, "SGD", None, None)),
            ("A$89", (89, "AUD", None, None)),
            ("RM 1,299.90", (1299.90, "MYR", None, None)),
            ("€1.299,90", (1299.90, "EUR", None, None)),
            ("25% off", (None, None, None, None)),
            ("FIRM99", (99, None, None, None)),
            ("RMB 99", (99, "CNY", None, None)),
        ]:
            with self.subTest(text=text):
                self.assertEqual(parse_price_text(text), expected)
        self.assertEqual(parse_price_text("1299.90", "CAD"), (1299.90, "CAD", None, None))

    def test_price_currency_boundaries_json_ld(self) -> None:
        html = """<script type="application/ld+json">
        {"@context":"https://schema.org","@type":"Product","name":"Camera",
         "offers":{"@type":"Offer","price":"1299.90","priceCurrency":"MYR"}}
        </script>"""
        product = extract_product(html, "https://shop.example/products/camera")
        self.assertEqual((product.price, product.currency), (1299.90, "MYR"))

    def test_multilingual_price_currency_and_stock(self) -> None:
        p, cur, lo, hi = parse_price_text("RM 1,299.50")
        self.assertEqual((p, cur, lo, hi), (1299.50, "MYR", None, None))

        p2, cur2, lo2, hi2 = parse_price_text("S$ 29.90 - S$ 49.90")
        self.assertEqual((p2, cur2, lo2, hi2), (29.90, "SGD", 29.90, 49.90))

        self.assertEqual(normalize_availability("Kehabisan Stok"), AvailabilityStatus.OUT_OF_STOCK)
        self.assertEqual(normalize_availability("Stok Tersedia"), AvailabilityStatus.IN_STOCK)
        self.assertEqual(normalize_availability("现货"), AvailabilityStatus.IN_STOCK)
        self.assertEqual(normalize_availability("已售罄"), AvailabilityStatus.OUT_OF_STOCK)

        self.assertEqual(detect_language("Stok Tersedia Penghantaran Percuma"), "ms")
        self.assertEqual(detect_language("声浪降噪蓝牙耳机现货包邮"), "zh")

    def test_spec_normalizer_pack_and_volume(self) -> None:
        s1 = normalize_specs("HydraGlow Cleanser 500ml")
        s2 = normalize_specs("HydraGlow Cleanser 2x500ml Twin Pack")
        self.assertEqual(s1.quantity_value, 500.0)
        self.assertEqual(s1.quantity_unit, "ml")
        self.assertEqual(s1.pack_count, 1)
        self.assertFalse(s1.is_bundle)
        self.assertEqual(s2.pack_count, 2)
        self.assertTrue(s2.is_bundle)

    def test_extract_en_ms_zh_and_listing_fixtures(self) -> None:
        en_html = (FIXTURES_DIR / "en_product_before.html").read_text(encoding="utf-8")
        obs_en = extract_product(en_html, "https://glowmy.example/products/cleanser-500ml")
        val = validate_observation(obs_en)
        self.assertTrue(val.passed)
        self.assertEqual(obs_en.page_type, PageType.PRODUCT_DETAIL)
        self.assertEqual(obs_en.price, 39.90)
        self.assertEqual(obs_en.original_price, 49.90)
        self.assertEqual(obs_en.currency, "MYR")
        self.assertEqual(obs_en.gtin, "9551234567890")
        self.assertEqual(obs_en.availability, AvailabilityStatus.IN_STOCK)
        self.assertGreater(obs_en.confidence, 0.85)

        ms_html = (FIXTURES_DIR / "ms_product.html").read_text(encoding="utf-8")
        obs_ms = extract_product(ms_html, "https://cantik.example/product/cleanser")
        self.assertEqual(obs_ms.language, "ms")
        self.assertEqual(obs_ms.price, 38.50)
        self.assertEqual(obs_ms.currency, "MYR")
        self.assertEqual(obs_ms.availability, AvailabilityStatus.IN_STOCK)

        zh_html = (FIXTURES_DIR / "zh_sg_product.html").read_text(encoding="utf-8")
        obs_zh = extract_product(zh_html, "https://sound.sg/products/sl-pro")
        self.assertEqual(obs_zh.language, "zh")
        self.assertEqual(obs_zh.price, 129.00)
        self.assertEqual(obs_zh.currency, "SGD")
        self.assertEqual(obs_zh.availability, AvailabilityStatus.IN_STOCK)

        list_html = (FIXTURES_DIR / "category_list.html").read_text(encoding="utf-8")
        self.assertEqual(classify_page_type("https://glowmy.example/collections/skincare", list_html), PageType.CATEGORY)
        items, next_url = extract_listing_items(list_html, "https://glowmy.example/collections/skincare")
        self.assertEqual(len(items), 3)
        self.assertEqual(next_url, "https://glowmy.example/collections/skincare?page=2")

    def test_js_spa_detection_and_json_schemas(self) -> None:
        spa = '<html><body><div id="__next">Loading product...</div></body></html>'
        obs = extract_product(spa, "https://spa.example/product/1")
        self.assertTrue(detect_js_spa_shell(spa, obs))
        schemas = export_json_schemas()
        self.assertIn("ProductObservation", schemas)
        self.assertIn("ChangeEvent", schemas)


class TestMatcherDetectorAlertsCompliance(unittest.TestCase):
    def test_matcher_exact_gtin_and_spec_conflict_guard(self) -> None:
        a = ProductObservation(
            source_url="https://a.example/p1",
            site_domain="a.example",
            title="HydraGlow Ceramide Cleanser 500ml",
            brand="HydraGlow",
            sku="HG-500",
            gtin="9551234567890",
            price=39.90,
            currency="MYR",
        )
        b_same = ProductObservation(
            source_url="https://b.example/p1",
            site_domain="b.example",
            title="HydraGlow Pembersih Ceramide 500ml",
            brand="HydraGlow",
            gtin="9551234567890",
            price=37.90,
            currency="MYR",
        )
        b_diff_size = ProductObservation(
            source_url="https://b.example/p2",
            site_domain="b.example",
            title="HydraGlow Ceramide Cleanser 1000ml",
            brand="HydraGlow",
            price=69.90,
            currency="MYR",
        )
        b_bundle = ProductObservation(
            source_url="https://b.example/p3",
            site_domain="b.example",
            title="HydraGlow Ceramide Cleanser 2x500ml Bundle",
            brand="HydraGlow",
            price=72.00,
            currency="MYR",
        )

        res_exact = match_products(a, b_same)
        self.assertEqual(res_exact.level, MatchLevel.EXACT)
        self.assertTrue(res_exact.auto_price_compare_allowed)

        res_size = match_products(a, b_diff_size)
        self.assertEqual(res_size.level, MatchLevel.NOT_MATCH)
        self.assertFalse(res_size.auto_price_compare_allowed)

        res_bundle = match_products(a, b_bundle)
        self.assertEqual(res_bundle.level, MatchLevel.NOT_MATCH)
        self.assertFalse(res_bundle.auto_price_compare_allowed)

    def test_change_detection_and_currency_guard(self) -> None:
        before = extract_product(
            (FIXTURES_DIR / "en_product_before.html").read_text(encoding="utf-8"),
            "https://glowmy.example/products/cleanser-500ml",
        )
        after = extract_product(
            (FIXTURES_DIR / "en_product_after.html").read_text(encoding="utf-8"),
            "https://glowmy.example/products/cleanser-500ml",
        )
        events = detect_changes(before, after)
        types = {e.event_type for e in events}
        self.assertIn(ChangeEventType.PRICE_DROP, types)
        self.assertIn(ChangeEventType.STOCK_OUT, types)
        self.assertIn(ChangeEventType.VARIANT_CHANGE, types)
        self.assertIn(ChangeEventType.PROMOTION_CHANGE, types)
        self.assertIn(ChangeEventType.SHIPPING_CHANGE, types)

        # Currency change must NOT trigger false price_drop
        sgd_after = after.copy(update={"currency": "SGD", "price": 12.00})
        cur_events = detect_changes(before, sgd_after)
        cur_types = {e.event_type for e in cur_events}
        self.assertIn(ChangeEventType.CURRENCY_CHANGE, cur_types)
        self.assertNotIn(ChangeEventType.PRICE_DROP, cur_types)

    def test_alert_cooldown_and_webhook_signature(self) -> None:
        before = extract_product((FIXTURES_DIR / "en_product_before.html").read_text(encoding="utf-8"), "https://glowmy.example/p")
        after = extract_product((FIXTURES_DIR / "en_product_after.html").read_text(encoding="utf-8"), "https://glowmy.example/p")
        drop_event = next(e for e in detect_changes(before, after) if e.event_type == ChangeEventType.PRICE_DROP)

        rule = AlertRule(name="Major Drop", price_drop_percent_threshold=10.0, channels=["email", "webhook", "slack"])
        engine = AlertEngine()
        self.assertTrue(engine.should_trigger(rule, drop_event))
        # Second trigger within cooldown window should be suppressed
        self.assertFalse(engine.should_trigger(rule, drop_event))

        deliveries = engine.dispatch(rule, drop_event, dry_run=True)
        self.assertEqual(len(deliveries), 3)
        sig = sign_webhook_payload(b'{"hello":"world"}', "secret123")
        self.assertTrue(sig.startswith("sha256="))

    def test_compliance_ssrf_robots_and_hard_stop(self) -> None:
        self.assertFalse(validate_public_url("http://127.0.0.1/admin")[0])
        self.assertFalse(validate_public_url("https://shop.example/login")[0])
        self.assertTrue(validate_public_url("https://shop.example/products/item-1")[0])

        rc = RobotsComplianceChecker()
        rc.register_robots_txt("https://shop.example", "User-agent: *\nDisallow: /private/\nCrawl-delay: 2\n")
        self.assertFalse(rc.can_fetch("https://shop.example/private/x", fetch_remote=False).allowed)
        ok_res = rc.can_fetch("https://shop.example/products/x", fetch_remote=False)
        self.assertTrue(ok_res.allowed)
        self.assertEqual(ok_res.crawl_delay, 2.0)

        self.assertEqual(detect_access_restriction(403), "http_403_forbidden")
        self.assertEqual(detect_access_restriction(429), "http_429_rate_limited")
        self.assertEqual(
            detect_access_restriction(200, "<html>Verify you are human - reCAPTCHA</html>"),
            "access_control_or_captcha_detected",
        )


class TestEndToEndWorkerStorageAIAPIAndCLI(unittest.TestCase):
    def test_full_pipeline_worker_ai_reports_and_api(self) -> None:
        with tempfile.TemporaryDirectory() as tmp:
            db_path = Path(tmp) / "test.db"
            snap_dir = Path(tmp) / "snaps"

            en_before = (FIXTURES_DIR / "en_product_before.html").read_text(encoding="utf-8")
            en_after = (FIXTURES_DIR / "en_product_after.html").read_text(encoding="utf-8")
            ms_html = (FIXTURES_DIR / "ms_product.html").read_text(encoding="utf-8")

            # Mock HTTP fetcher returning before -> after on subsequent calls
            call_state = {"glowmy": 0}

            def fake_http_get(url: str, headers=None, timeout=10.0):
                resp = MagicMock()
                resp.headers = {"ETag": f'"v{call_state["glowmy"]}"'}
                if "glowmy.example" in url:
                    resp.status_code = 200
                    resp.text = en_before if call_state["glowmy"] == 0 else en_after
                    call_state["glowmy"] += 1
                elif "cantik.example" in url:
                    resp.status_code = 200
                    resp.text = ms_html
                else:
                    resp.status_code = 403
                    resp.text = "Access Denied"
                return resp

            fetcher = HttpFirstFetcher(http_get_fn=fake_http_get, respect_robots=False)
            app = create_app(db_path=str(db_path), snapshot_dir=str(snap_dir), fetcher=fetcher)
            client = TestClient(app)

            # 1. Auth & Workspace
            reg = client.post(
                "/api/auth/register",
                json={"email": "ops@agency.my", "password": "strong-password", "full_name": "Aina", "plan_tier": "agency"},
            )
            self.assertEqual(reg.status_code, 200)
            ws_id = reg.json()["default_workspace_id"]
            org_id = reg.json()["organization_id"]

            login = client.post("/api/auth/login", json={"email": "ops@agency.my", "password": "strong-password"})
            self.assertEqual(login.status_code, 200)

            # 2. Add Monitors & Alert Rule
            m1 = client.post(
                f"/api/workspaces/{ws_id}/monitors",
                json={"url": "https://glowmy.example/products/cleanser-500ml", "is_own_store": False},
            ).json()["id"]
            m2 = client.post(
                f"/api/workspaces/{ws_id}/monitors",
                json={"url": "https://cantik.example/product/cleanser", "is_own_store": True},
            ).json()["id"]
            m_blocked = client.post(
                f"/api/workspaces/{ws_id}/monitors",
                json={"url": "https://blocked.example/product/x"},
            ).json()["id"]

            client.post(
                f"/api/workspaces/{ws_id}/alerts",
                json={"name": "Drop Alert", "price_drop_percent_threshold": 5.0, "channels": ["email"]},
            )

            # 3. Run #1 (baseline) and Run #2 (price drop + OOS)
            r1 = client.post(f"/api/monitors/{m1}/run").json()
            self.assertEqual(r1["run_status"], "success")
            self.assertEqual(r1["observation"]["price"], 39.90)

            r2 = client.post(f"/api/monitors/{m1}/run").json()
            self.assertEqual(r2["observation"]["price"], 34.90)
            self.assertGreaterEqual(len(r2["events"]), 2)
            self.assertGreaterEqual(r2["deliveries_count"], 1)

            client.post(f"/api/monitors/{m2}/run")

            # Restricted 403 must stop cleanly
            r_blk = client.post(f"/api/monitors/{m_blocked}/run").json()
            self.assertEqual(r_blk["run_status"], "restricted")
            self.assertEqual(r_blk["error_reason"], "http_403_forbidden")

            # 4. Cross-site Matching & Manual Confirm
            matches = client.post(f"/api/workspaces/{ws_id}/matches/run").json()
            self.assertGreaterEqual(len(matches), 1)
            mid = matches[0]["match_id"]
            rev = client.post(f"/api/matches/{mid}/review", json={"status": "confirmed"}).json()
            self.assertEqual(rev["review_status"], "confirmed")

            # 5. Feedback (North Star), AI Summary, NL Query (ZH), CSV & Reports
            events = client.get(f"/api/workspaces/{ws_id}/events").json()
            self.assertGreaterEqual(len(events), 2)
            client.post(f"/api/events/{events[0]['id']}/feedback", json={"useful": True})

            summary = client.get(f"/api/workspaces/{ws_id}/summary").json()
            self.assertGreaterEqual(len(summary["bullets"]), 1)

            nl = client.post(
                f"/api/workspaces/{ws_id}/query",
                json={"question": "过去 7 天哪些竞品降价超过 5%？"},
            ).json()
            self.assertEqual(nl["intent"], "price_drops_above_threshold")
            self.assertGreaterEqual(nl["count"], 1)

            csv_resp = client.get(f"/api/workspaces/{ws_id}/export.csv")
            self.assertEqual(csv_resp.status_code, 200)
            self.assertIn("HydraGlow", csv_resp.text)

            html_rep = client.get(f"/api/workspaces/{ws_id}/report?fmt=html")
            self.assertEqual(html_rep.status_code, 200)
            self.assertIn("Weekly Competitive Intelligence Report", html_rep.text)

            # 6. Parser Repair Gate (pass + rollback on broken HTML)
            good_html = '<html><body><div class="p-heading">Serum X</div><span class="p-amount">RM 45.00</span></body></html>'
            rep_ok = client.post(
                "/api/parsers/repair",
                json={"site_domain": "custom.example", "failed_url": "https://custom.example/p/1", "failed_html": good_html},
            ).json()
            self.assertTrue(rep_ok["published"])

            bad_html = "<html><body><div>Empty broken page</div></body></html>"
            rep_fail = client.post(
                "/api/parsers/repair",
                json={"site_domain": "custom.example", "failed_url": "https://custom.example/p/1", "failed_html": bad_html},
            ).json()
            self.assertFalse(rep_fail["published"])
            self.assertTrue(rep_fail["rolled_back"])

            # 7. Quality, Usage & Free Tools
            qual = client.get(f"/api/workspaces/{ws_id}/quality").json()
            self.assertEqual(qual["useful_change_events"], 1)

            usage = client.get(f"/api/organizations/{org_id}/usage").json()
            self.assertGreaterEqual(usage["current"]["successful_fetches"], 3)

            pc = client.post("/api/tools/price-change", json={"old_price": 39.90, "new_price": 34.90}).json()
            self.assertEqual(pc["delta_percent"], -12.53)
            dc = client.post(
                "/api/tools/discount-check",
                json={"original_price": 100.0, "sale_price": 75.0, "advertised_discount_pct": 25.0},
            ).json()
            self.assertTrue(dc["advertised_matches_actual"])
            sd = client.post("/api/tools/structured-data-test", json={"html": en_before}).json()
            self.assertTrue(sd["has_product_schema"])

            # 8. Dashboard & Compressed Snapshot round-trip
            dash = client.get("/")
            self.assertEqual(dash.status_code, 200)
            self.assertIn("ShelfSignal", dash.text)

            saved_snap = save_compressed_snapshot(snap_dir, "test_snap", en_before)
            self.assertIn("HydraGlow", read_compressed_snapshot(saved_snap))
            # close the app's SQLite connection so the temp dir can be removed (Windows)
            app.state.db.close()

    def test_cli_fetch_diff_match_and_schema(self) -> None:
        runner = CliRunner()
        r_fetch = runner.invoke(cli, ["fetch", str(FIXTURES_DIR / "en_product_before.html")])
        self.assertEqual(r_fetch.exit_code, 0)
        data = json.loads(r_fetch.output)
        self.assertEqual(data["price"], 39.90)

        r_diff = runner.invoke(
            cli,
            ["diff", str(FIXTURES_DIR / "en_product_before.html"), str(FIXTURES_DIR / "en_product_after.html")],
        )
        self.assertEqual(r_diff.exit_code, 0)
        events = json.loads(r_diff.output)
        self.assertTrue(any(e["event_type"] == "price_drop" for e in events))

        r_match = runner.invoke(
            cli,
            ["match", str(FIXTURES_DIR / "en_product_before.html"), str(FIXTURES_DIR / "ms_product.html")],
        )
        self.assertEqual(r_match.exit_code, 0)
        self.assertIn("level", json.loads(r_match.output))


if __name__ == "__main__":
    unittest.main()
