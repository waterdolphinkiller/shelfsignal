"""MAP (Minimum Advertised Price) compliance: matching, violations, escalation, notices, alerts and CLI."""

import json
import tempfile
import unittest
from datetime import datetime, timezone
from pathlib import Path

from click.testing import CliRunner

from shelfsignal.alerts.engine import AlertEngine, format_alert_message
from shelfsignal.cli.main import cli
from shelfsignal.schema.models import AlertRule, ChangeEventType, ProductObservation
from shelfsignal.storage.database import ShelfSignalDB
from shelfsignal.strategy.map_policy import (
    MapPolicy,
    current_violations,
    evaluate_observation,
    evaluate_observations,
    render_notice,
    seller_report,
    violation_to_event,
)

POLICY = MapPolicy.from_dict({
    "brand": "Acme Outdoor",
    "contact": "channel@acme.example",
    "authorized_sellers": ["rei.com", "https://www.backcountry.com/"],
    "items": [
        {"name": "TrailPro 2 Tent", "sku": "ACM-TP2", "gtin": "0012345678905", "map_price": 249.0},
        {"name": "Summit 30L Pack", "title_contains": "summit 30l", "map_price": 129.0},
    ],
})


def obs(site, price, *, sku=None, gtin=None, title="", promo=None, at="2026-11-20T10:00:00+00:00", currency="USD", url=None):
    return {
        "source_url": url or f"https://{site}/p/{sku or gtin or title.replace(' ', '-')}",
        "site_domain": site, "sku": sku, "gtin": gtin, "title": title, "price": price, "currency": currency,
        "promotion_text": promo, "collected_at": at, "snapshot_id": "snp_1", "monitor_id": "mon_1",
    }


class TestMapPolicy(unittest.TestCase):
    def test_matching_by_gtin_sku_and_title(self) -> None:
        self.assertEqual(POLICY.match({"gtin": "0012345678905"}).name, "TrailPro 2 Tent")
        self.assertEqual(POLICY.match({"sku": "acm-tp2"}).name, "TrailPro 2 Tent")
        self.assertEqual(POLICY.match({"title": "Acme Summit 30L Daypack - Blue"}).name, "Summit 30L Pack")
        self.assertIsNone(POLICY.match({"title": "Other brand tent"}))

    def test_advertised_and_promotion_violations(self) -> None:
        v = evaluate_observation(obs("rei.com", 229.0, sku="ACM-TP2"), POLICY)
        self.assertEqual((v.kind, v.gap_amount, v.gap_pct, v.authorized), ("advertised", 20.0, 8.03, True))
        self.assertIsNone(evaluate_observation(obs("rei.com", 249.0, sku="ACM-TP2"), POLICY), "at MAP is fine")
        p = evaluate_observation(obs("rei.com", 249.0, sku="ACM-TP2", promo="Extra 20% off at checkout"), POLICY)
        self.assertEqual((p.kind, p.effective_price), ("promotion", 199.2))
        self.assertIsNone(evaluate_observation(obs("rei.com", 200.0, sku="ACM-TP2", currency="EUR"), POLICY), "other currency is skipped")

    def test_tolerance_and_promotion_switch(self) -> None:
        lenient = MapPolicy.from_dict({"brand": "A", "tolerance_pct": 5, "check_promotions": False, "items": [{"sku": "X", "map_price": 100}]})
        self.assertIsNone(evaluate_observation(obs("shop.example", 96.0, sku="X"), lenient))
        self.assertIsNotNone(evaluate_observation(obs("shop.example", 94.0, sku="X"), lenient))
        self.assertIsNone(evaluate_observation(obs("shop.example", 100.0, sku="X", promo="$30 off with code"), lenient))

    def test_current_violations_only_uses_latest_observation_per_listing(self) -> None:
        url = "https://deals.example/tent"
        rows = [obs("deals.example", 199.0, sku="ACM-TP2", url=url, at="2026-11-01T00:00:00+00:00"),
                obs("deals.example", 249.0, sku="ACM-TP2", url=url, at="2026-11-02T00:00:00+00:00")]
        self.assertEqual(current_violations(rows, POLICY), [], "seller fixed the price")
        self.assertEqual(len(evaluate_observations(rows, POLICY)), 1, "history keeps the old violation")

    def test_escalation_by_distinct_days_and_unauthorized_sellers(self) -> None:
        history = evaluate_observations([
            obs("rei.com", 230.0, sku="ACM-TP2", at="2026-11-01T09:00:00+00:00"),
            obs("rei.com", 230.0, sku="ACM-TP2", at="2026-11-01T18:00:00+00:00"),
            obs("rei.com", 225.0, sku="ACM-TP2", at="2026-11-05T09:00:00+00:00"),
            obs("backcountry.com", 120.0, title="Summit 30L Pack", at="2026-11-06T09:00:00+00:00"),
            obs("cheap-gear.example", 99.0, title="Summit 30L Pack", at="2026-11-07T09:00:00+00:00"),
        ], POLICY)
        report = {r["seller"]: r for r in seller_report(history, POLICY, now=datetime(2026, 11, 30, tzinfo=timezone.utc))}
        self.assertEqual(report["rei.com"]["violation_days"], 2)
        self.assertEqual(report["rei.com"]["escalation"], "second_notice")
        self.assertEqual(report["backcountry.com"]["escalation"], "first_notice", "www. and URL forms of authorised sellers match")
        self.assertEqual(report["cheap-gear.example"]["escalation"], "unauthorized_seller")

        notice = render_notice(report["rei.com"], history, POLICY)
        self.assertIn("Subject: Acme Outdoor MAP policy: second notice for rei.com", notice)
        self.assertIn("TrailPro 2 Tent: MAP USD 249.00, advertised at USD 225.00", notice)
        self.assertIn("evidence snapshot snp_1", notice)
        self.assertIn("within 24 hours", notice)

    def test_violation_events_reach_alert_rules(self) -> None:
        v = evaluate_observation(obs("cheap-gear.example", 99.0, title="Summit 30L Pack"), POLICY)
        event = violation_to_event(v, "ws_1")
        self.assertEqual(event.event_type, ChangeEventType.MAP_VIOLATION)
        self.assertEqual(event.severity.value, "high")
        self.assertIn("Seller: cheap-gear.example", format_alert_message(event))
        rule = AlertRule(workspace_id="ws_1", name="MAP", channels=["slack"], webhook_url="https://hooks.slack.example/x")
        engine = AlertEngine()
        self.assertTrue(engine.should_trigger(rule, event))
        self.assertFalse(engine.should_trigger(AlertRule(workspace_id="ws_1", name="off", alert_on_map_violation=False), event))
        records = engine.dispatch(rule, event, dry_run=True)
        self.assertEqual(records[0].channel, "slack")

    def test_bad_policies_are_rejected(self) -> None:
        with self.assertRaises(ValueError):
            MapPolicy.from_dict({"items": [{"sku": "X"}]})
        with self.assertRaises(ValueError):
            MapPolicy.from_dict({"items": [{"map_price": 10}]})


class TestMapCli(unittest.TestCase):
    def test_init_check_notices_and_alerts(self) -> None:
        with tempfile.TemporaryDirectory() as tmp:
            db_path = str(Path(tmp) / "map.db")
            db = ShelfSignalDB(db_path)
            try:
                user = db.register_user("brand@acme.example", "pw-123456", org_name="Acme")
                ws = user["default_workspace_id"]
                for site, price, promo in [("rei.com", 229.0, None), ("cheap-gear.example", 249.0, "Extra 20% off at checkout"), ("backcountry.com", 249.0, None)]:
                    url = f"https://{site}/tent"
                    monitor = db.create_monitor(ws, url, site)
                    db.save_observation(ws, monitor["id"], ProductObservation(
                        source_url=url, site_domain=site, title="TrailPro 2 Tent", sku="ACM-TP2",
                        price=price, currency="USD", availability="in_stock", promotion_text=promo, confidence=0.9))
                db.save_alert_rule(AlertRule(workspace_id=ws, name="MAP to Slack", channels=["slack"], webhook_url="https://hooks.slack.example/x"))
            finally:
                db.close()

            runner = CliRunner()
            policy_path = str(Path(tmp) / "map-policy.yaml")
            self.assertEqual(runner.invoke(cli, ["map", "init", "--out", policy_path]).exit_code, 0)
            notices = Path(tmp) / "notices"
            res = runner.invoke(cli, ["map", "check", "--policy", policy_path, "--db", db_path, "--notices", str(notices), "--alert"])
            self.assertEqual(res.exit_code, 0, res.output)
            out = json.loads(res.output)
            kinds = {v["seller"]: v["kind"] for v in out["current_violations"]}
            self.assertEqual(kinds, {"rei.com": "advertised", "cheap-gear.example": "promotion"})
            self.assertEqual(out["listings_checked"], 3)
            self.assertEqual(len(out["alert_deliveries"]), 2)
            self.assertTrue(all(d["status"] == "simulated" or d["channel"] == "slack" for d in out["alert_deliveries"]))
            self.assertEqual(sorted(p.name for p in notices.iterdir()), ["cheap-gear.example-unauthorized_seller.txt", "rei.com-first_notice.txt"])

            db = ShelfSignalDB(db_path)
            events = db.list_change_events(ws)
            db.close()
            self.assertEqual(sum(1 for e in events if (e["event_type"] if isinstance(e, dict) else e.event_type.value) == "map_violation"), 2)


if __name__ == "__main__":
    unittest.main()
