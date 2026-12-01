"""FastAPI backend API and built-in editorial Web Dashboard for ShelfSignal."""

from __future__ import annotations

from pathlib import Path
from typing import Any, Dict, List, Optional
from urllib.parse import urlparse

from fastapi import FastAPI, HTTPException, Query
from fastapi.responses import HTMLResponse, PlainTextResponse
from pydantic import BaseModel, Field

from shelfsignal import __version__
from shelfsignal.ai.assistant import (
    propose_page_selectors,
    natural_language_query,
    repair_parser_with_gate,
    summarize_changes_with_evidence,
)
from shelfsignal.parser.extractor import extract_product
from shelfsignal.parser.validator import validate_observation
from shelfsignal.reports.generator import (
    build_comparison_table,
    build_price_history,
    discount_checker,
    export_csv,
    generate_agency_weekly_report,
    price_change_calculator,
    structured_data_tester,
)
from shelfsignal.schema.models import (
    AlertRule,
    MatchReviewStatus,
    PlanTier,
    export_json_schemas,
)
from shelfsignal.storage.database import ShelfSignalDB
from shelfsignal.worker.fetcher import HttpFirstFetcher
from shelfsignal.adapters.registry import AdapterRegistry
from shelfsignal.storage.backends import LocalGzipSnapshotStore
from shelfsignal.worker.async_fetcher import AsyncHttpFirstFetcher
import yaml
from shelfsignal.adapters.declarative import DeclarativeSiteAdapter
from shelfsignal.parser.landed_price import compute_landed_price
from shelfsignal.strategy.margin import SkuEconomics, evaluate_margin_defense
from shelfsignal.worker.async_runner import AsyncShelfSignalWorker
from shelfsignal.worker.catalog import CatalogDiscoveryEngine
from shelfsignal.worker.scheduler import ShelfSignalScheduler
from shelfsignal.worker.runner import ShelfSignalWorker


class RegisterRequest(BaseModel):
    email: str
    password: str
    full_name: str = ""
    org_name: Optional[str] = None
    plan_tier: str = PlanTier.FREE.value


class LoginRequest(BaseModel):
    email: str
    password: str


class WorkspaceCreateRequest(BaseModel):
    organization_id: str
    name: str
    brand_name: str = ""
    brand_color: str = "#133c47"
    default_currency: str = "USD"


class CompetitorCreateRequest(BaseModel):
    name: str
    domain: str
    country: str = "US"
    notes: str = ""


class MonitorCreateRequest(BaseModel):
    url: str
    competitor_id: Optional[str] = None
    frequency_minutes: int = 1440
    price_threshold_pct: float = 5.0
    is_own_store: bool = False


class ParseHtmlRequest(BaseModel):
    url: str
    html: str


class MatchReviewRequest(BaseModel):
    status: MatchReviewStatus


class FeedbackRequest(BaseModel):
    useful: bool
    acknowledged: bool = True


class AlertRuleRequest(BaseModel):
    name: str
    monitor_id: Optional[str] = None
    price_drop_percent_threshold: float = 5.0
    price_increase_percent_threshold: float = 10.0
    alert_on_stock_out: bool = True
    alert_on_restock: bool = True
    alert_on_new_product: bool = True
    alert_on_promotion_change: bool = True
    cooldown_minutes: int = 360
    channels: List[str] = Field(default_factory=lambda: ["email"])
    webhook_url: Optional[str] = None
    webhook_secret: Optional[str] = None
    email_recipients: List[str] = Field(default_factory=list)


class NLQueryRequest(BaseModel):
    question: str


class ParserRepairRequest(BaseModel):
    site_domain: str
    failed_url: str
    failed_html: str


class PriceCalcRequest(BaseModel):
    old_price: float
    new_price: float
    currency: str = "USD"


class DiscountCheckRequest(BaseModel):
    original_price: float
    sale_price: float
    advertised_discount_pct: Optional[float] = None


class StructuredDataTestRequest(BaseModel):
    html: str




class LandedPriceRequest(BaseModel):
    price: float
    currency: str = "USD"
    promotion_text: Optional[str] = None
    shipping_text: Optional[str] = None


class CatalogDiscoverRequest(BaseModel):
    catalog_url: str
    html: str
    auto_enroll: bool = False


class YamlAdapterRequest(BaseModel):
    name: str
    domains: List[str]
    currency_hint: str = "USD"
    selectors: Dict[str, str]
    sample_url: str = "https://example.com/product/sample"
    sample_html: str = ""




class MarginDefenseRequest(BaseModel):
    own_price: float
    cogs: float
    platform_fee_pct: float = 3.0
    fulfillment_cost: float = 0.0
    min_margin_pct: float = 20.0
    currency: str = "USD"
    competitor_price: Optional[float] = None
    competitor_landed_price: Optional[float] = None
    competitor_availability: str = "in_stock"
    competitor_domain: str = "competitor"
    product_title: str = "SKU"


class EconomicsUpdateRequest(BaseModel):
    workspace_id: str
    cogs: float
    platform_fee_pct: float = 3.0
    fulfillment_cost: float = 0.0
    min_margin_pct: float = 20.0
    currency: str = "USD"




class BulkMonitorsRequest(BaseModel):
    urls: List[str]


class AutoDetectRequest(BaseModel):
    site_domain: str = "custom.example"
    html: str


def create_app(
    db_path: str = "shelfsignal.db",
    snapshot_dir: str = ".shelfsignal_snapshots",
    fetcher: Optional[HttpFirstFetcher] = None,
    enable_scheduler: bool = False,
) -> FastAPI:
    """Create and configure the ShelfSignal FastAPI application."""
    app = FastAPI(
        title="ShelfSignal API",
        version=__version__,
        description="Open-source competitive product intelligence API for SME e-commerce teams and agencies.",
    )
    db = ShelfSignalDB(db_path)
    adapters = AdapterRegistry(declarative_dir=Path('adapters'))
    async_fetcher = AsyncHttpFirstFetcher(adapters=adapters)
    async_worker = AsyncShelfSignalWorker(
        db=db, fetcher=async_fetcher, adapters=adapters, snapshot_store=LocalGzipSnapshotStore(snapshot_dir)
    )
    worker = ShelfSignalWorker(db, fetcher=fetcher or HttpFirstFetcher(), snapshot_dir=snapshot_dir)
    app.state.db = db
    app.state.worker = worker
    app.state.async_worker = async_worker
    scheduler = ShelfSignalScheduler(db=db, worker=async_worker)
    catalog_engine = CatalogDiscoveryEngine(db=db)
    app.state.adapters = adapters
    app.state.scheduler = scheduler
    app.state.catalog_engine = catalog_engine

    @app.on_event("startup")
    async def _on_startup() -> None:
        if enable_scheduler:
            scheduler.start()

    @app.on_event("shutdown")
    async def _on_shutdown() -> None:
        await scheduler.stop()
        db.close()

    dashboard_path = Path(__file__).parent / "dashboard.html"

    @app.get("/", response_class=HTMLResponse)
    def serve_dashboard() -> str:
        if dashboard_path.exists():
            return dashboard_path.read_text(encoding="utf-8")
        return "<h1>ShelfSignal API Running</h1><p>Visit <a href='/docs'>/docs</a> for OpenAPI reference.</p>"

    @app.get("/api/health")
    def health() -> Dict[str, Any]:
        return {"status": "ok", "version": __version__, "service": "shelfsignal"}

    @app.get("/api/metrics")
    def get_metrics() -> Dict[str, Any]:
        return {
            "engine": async_fetcher.metrics.to_dict(),
            "circuits": async_fetcher.circuit_breaker.snapshot(),
            "plugin_errors": adapters.plugin_errors,
        }

    @app.get("/api/metrics/prometheus", response_class=PlainTextResponse)
    def get_metrics_prometheus() -> str:
        return async_fetcher.metrics.to_prometheus_text()

    @app.get("/api/adapters")
    def list_adapters() -> Dict[str, Any]:
        from shelfsignal.adapters.registry import AdapterRegistry
        reg = AdapterRegistry(declarative_dir=Path("adapters"))
        return {"adapters": reg.list_adapter_metadata(), "plugin_errors": reg.plugin_errors}

    @app.get("/api/schemas")
    def get_schemas() -> Dict[str, Any]:
        return export_json_schemas()

    # ---------- Auth ----------

    @app.post("/api/auth/register")
    def register(req: RegisterRequest) -> Dict[str, Any]:
        try:
            return db.register_user(
                email=req.email,
                password=req.password,
                full_name=req.full_name,
                org_name=req.org_name,
                plan_tier=req.plan_tier,
            )
        except Exception as exc:
            raise HTTPException(status_code=400, detail=f"Registration failed: {exc}")

    @app.post("/api/auth/login")
    def login(req: LoginRequest) -> Dict[str, Any]:
        user = db.authenticate_user(req.email, req.password)
        if not user:
            raise HTTPException(status_code=401, detail="Invalid email or password")
        return user

    # ---------- Workspaces & Competitors ----------

    @app.get("/api/workspaces")
    def list_workspaces(organization_id: Optional[str] = None) -> List[Dict[str, Any]]:
        return db.list_workspaces(organization_id=organization_id)

    @app.post("/api/workspaces")
    def create_workspace(req: WorkspaceCreateRequest) -> Dict[str, Any]:
        return db.create_workspace(
            organization_id=req.organization_id,
            name=req.name,
            brand_name=req.brand_name,
            brand_color=req.brand_color,
            default_currency=req.default_currency,
        )

    @app.get("/api/workspaces/{workspace_id}/competitors")
    def list_competitors(workspace_id: str) -> List[Dict[str, Any]]:
        return db.list_competitors(workspace_id)

    @app.post("/api/workspaces/{workspace_id}/competitors")
    def add_competitor(workspace_id: str, req: CompetitorCreateRequest) -> Dict[str, Any]:
        return db.add_competitor(workspace_id, req.name, req.domain, req.country, req.notes)

    # ---------- Monitors & Collection ----------

    @app.get("/api/workspaces/{workspace_id}/monitors")
    def list_monitors(workspace_id: str) -> List[Dict[str, Any]]:
        return db.list_monitors(workspace_id)

    @app.post("/api/workspaces/{workspace_id}/monitors")
    def create_monitor(workspace_id: str, req: MonitorCreateRequest) -> Dict[str, Any]:
        domain = (urlparse(req.url).hostname or "local.fixture").lower().removeprefix("www.")
        return db.create_monitor(
            workspace_id=workspace_id,
            url=req.url,
            site_domain=domain,
            competitor_id=req.competitor_id,
            frequency_minutes=req.frequency_minutes,
            price_threshold_pct=req.price_threshold_pct,
            is_own_store=req.is_own_store,
        )

    @app.delete("/api/monitors/{monitor_id}")
    def delete_monitor(monitor_id: str) -> Dict[str, Any]:
        deleted = db.delete_monitor(monitor_id)
        if not deleted:
            raise HTTPException(status_code=404, detail="Monitor not found")
        return {"deleted": True, "monitor_id": monitor_id}

    @app.post("/api/monitors/{monitor_id}/run")
    def run_monitor(monitor_id: str, use_browser: bool = False) -> Dict[str, Any]:
        try:
            out = worker.run_monitor(monitor_id, use_browser=use_browser)
        except ValueError as exc:
            raise HTTPException(status_code=404, detail=str(exc))
        return {
            "monitor_id": out.monitor_id,
            "url": out.url,
            "run_status": out.run_status.value,
            "not_modified": out.not_modified,
            "snapshot_id": out.snapshot_id,
            "observation": out.observation.to_public_dict() if out.observation else None,
            "events": [e.dict() for e in out.events],
            "deliveries_count": len(out.deliveries),
            "error_reason": out.error_reason,
        }

    @app.post("/api/workspaces/{workspace_id}/run-async")
    async def run_workspace_async(workspace_id: str, max_concurrency: int = 16) -> List[Dict[str, Any]]:
        outcomes = await async_worker.run_workspace(workspace_id, max_concurrency=max_concurrency)
        return [
            {
                "monitor_id": o.monitor_id,
                "url": o.url,
                "run_status": o.run_status.value,
                "events_count": len(o.events),
                "price": o.observation.price if o.observation else None,
                "currency": o.observation.currency if o.observation else None,
                "error_reason": o.error_reason,
            }
            for o in outcomes
        ]

    @app.post("/api/workspaces/{workspace_id}/run")
    def run_workspace(workspace_id: str) -> List[Dict[str, Any]]:
        outcomes = worker.run_workspace(workspace_id)
        return [
            {
                "monitor_id": o.monitor_id,
                "url": o.url,
                "run_status": o.run_status.value,
                "events_count": len(o.events),
                "price": o.observation.price if o.observation else None,
                "currency": o.observation.currency if o.observation else None,
                "error_reason": o.error_reason,
            }
            for o in outcomes
        ]

    @app.post("/api/parse-html")
    def parse_html_direct(req: ParseHtmlRequest) -> Dict[str, Any]:
        """Parse supplied HTML directly into a standardized ProductObservation (useful for testing & integrations)."""
        obs = extract_product(req.html, req.url)
        val = validate_observation(obs)
        return {"observation": obs.to_public_dict(), "validation": {"passed": val.passed, "errors": val.errors, "warnings": val.warnings}}

    # ---------- Observations, History, Comparison & CSV ----------

    @app.get("/api/workspaces/{workspace_id}/comparison")
    def get_comparison(workspace_id: str) -> List[Dict[str, Any]]:
        return build_comparison_table(db, workspace_id)

    @app.get("/api/workspaces/{workspace_id}/monitors/{monitor_id}/history")
    def get_history(workspace_id: str, monitor_id: str) -> List[Dict[str, Any]]:
        return build_price_history(db, workspace_id, monitor_id)

    @app.get("/api/workspaces/{workspace_id}/export.csv", response_class=PlainTextResponse)
    def download_csv(workspace_id: str) -> str:
        rows = build_comparison_table(db, workspace_id)
        return export_csv(rows)

    @app.get("/api/workspaces/{workspace_id}/export.json")
    def download_workspace_json(workspace_id: str) -> Dict[str, Any]:
        return db.export_workspace_data(workspace_id)

    # ---------- Change Events & North Star Feedback ----------

    @app.get("/api/workspaces/{workspace_id}/events")
    def list_events(
        workspace_id: str,
        event_type: Optional[str] = None,
        limit: int = Query(100, ge=1, le=500),
    ) -> List[Dict[str, Any]]:
        return db.list_change_events(workspace_id, event_type=event_type, limit=limit)

    @app.post("/api/events/{event_id}/feedback")
    def rate_event(event_id: str, req: FeedbackRequest) -> Dict[str, Any]:
        ok = db.set_event_feedback(event_id, useful=req.useful, acknowledged=req.acknowledged)
        if not ok:
            raise HTTPException(status_code=404, detail="Change event not found")
        return {"event_id": event_id, "useful": req.useful, "acknowledged": req.acknowledged}

    # ---------- Product Matching ----------

    @app.post("/api/workspaces/{workspace_id}/matches/run")
    def run_matching(workspace_id: str) -> List[Dict[str, Any]]:
        return worker.auto_match_workspace_products(workspace_id)

    @app.get("/api/workspaces/{workspace_id}/matches")
    def list_matches(workspace_id: str) -> List[Dict[str, Any]]:
        return db.list_product_matches(workspace_id)

    @app.post("/api/matches/{match_id}/review")
    def review_match(match_id: str, req: MatchReviewRequest) -> Dict[str, Any]:
        ok = db.review_product_match(match_id, req.status)
        if not ok:
            raise HTTPException(status_code=404, detail="Match not found")
        return {"match_id": match_id, "review_status": req.status.value}

    # ---------- Alerts ----------

    @app.post("/api/workspaces/{workspace_id}/alerts")
    def create_alert(workspace_id: str, req: AlertRuleRequest) -> Dict[str, Any]:
        rule = AlertRule(workspace_id=workspace_id, **req.dict())
        db.save_alert_rule(rule)
        return rule.dict()

    @app.get("/api/workspaces/{workspace_id}/alerts")
    def list_alerts(workspace_id: str) -> List[Dict[str, Any]]:
        return [r.dict() for r in db.list_alert_rules(workspace_id)]

    # ---------- AI Summary, NL Query, Parser Repair & Agency Reports ----------

    @app.get("/api/workspaces/{workspace_id}/summary")
    def get_ai_summary(workspace_id: str, period: str = "past 7 days") -> Dict[str, Any]:
        events = db.list_change_events(workspace_id, limit=200)
        return summarize_changes_with_evidence(events, period_label=period)

    @app.post("/api/workspaces/{workspace_id}/query")
    def run_nl_query(workspace_id: str, req: NLQueryRequest) -> Dict[str, Any]:
        return natural_language_query(db, workspace_id, req.question)

    @app.post("/api/parsers/repair")
    def repair_parser(req: ParserRepairRequest) -> Dict[str, Any]:
        outcome = repair_parser_with_gate(
            db, site_domain=req.site_domain, failed_url=req.failed_url, failed_html=req.failed_html
        )
        return {
            "published": outcome.published,
            "rolled_back": outcome.rolled_back,
            "message": outcome.message,
            "version_tag": outcome.proposed_rule.version_tag,
            "selectors": outcome.proposed_rule.selectors,
            "pass_rate": outcome.test_summary.pass_rate,
        }

    @app.get("/api/workspaces/{workspace_id}/report")
    def get_report(workspace_id: str, fmt: str = Query("markdown", regex="^(markdown|html)$")):
        content = generate_agency_weekly_report(db, workspace_id, fmt=fmt)
        if fmt == "html":
            return HTMLResponse(content=content)
        return PlainTextResponse(content=content)

    # ---------- Quality & Usage Metrics ----------

    @app.get("/api/workspaces/{workspace_id}/quality")
    def get_quality(workspace_id: str) -> Dict[str, Any]:
        return db.get_data_quality_metrics(workspace_id)

    @app.get("/api/organizations/{organization_id}/usage")
    def get_usage(organization_id: str) -> Dict[str, Any]:
        return db.get_usage_summary(organization_id)

    # ---------- Section 10.3 Free SEO Utility Endpoints ----------

    @app.post("/api/tools/price-change")
    def tool_price_change(req: PriceCalcRequest) -> Dict[str, Any]:
        try:
            return price_change_calculator(req.old_price, req.new_price, req.currency)
        except ValueError as exc:
            raise HTTPException(status_code=400, detail=str(exc))

    @app.post("/api/tools/discount-check")
    def tool_discount_check(req: DiscountCheckRequest) -> Dict[str, Any]:
        try:
            return discount_checker(req.original_price, req.sale_price, req.advertised_discount_pct)
        except ValueError as exc:
            raise HTTPException(status_code=400, detail=str(exc))

    @app.post("/api/tools/structured-data-test")
    def tool_structured_data(req: StructuredDataTestRequest) -> Dict[str, Any]:
        return structured_data_tester(req.html)


    @app.get("/api/scheduler/status")
    def scheduler_status() -> Dict[str, Any]:
        return scheduler.status()

    @app.post("/api/scheduler/tick")
    async def scheduler_tick() -> Dict[str, Any]:
        return await scheduler.tick()

    @app.post("/api/workspaces/{workspace_id}/catalog/discover")
    def discover_catalog(workspace_id: str, req: CatalogDiscoverRequest) -> Dict[str, Any]:
        out = catalog_engine.scan_catalog_html(
            workspace_id=workspace_id,
            catalog_url=req.catalog_url,
            html=req.html,
            auto_enroll=req.auto_enroll,
        )
        return out.to_dict()

    @app.post("/api/adapters/preview-yaml")
    def preview_yaml_adapter(req: YamlAdapterRequest) -> Dict[str, Any]:
        cfg = {
            "name": req.name,
            "version": "1.0.0",
            "priority": 12,
            "domains": req.domains,
            "currency_hint": req.currency_hint,
            "selectors": req.selectors,
        }
        adapter = DeclarativeSiteAdapter(cfg)
        obs = adapter.parse(req.sample_url, req.sample_html) if req.sample_html else None
        lp = compute_landed_price(obs.price, obs.currency, obs.promotion_text, obs.shipping_text) if obs else None
        return {
            "yaml": yaml.safe_dump(cfg, sort_keys=False, allow_unicode=True),
            "extracted": obs.to_public_dict() if obs else None,
            "landed_price": lp.to_dict() if lp else None,
        }

    @app.post("/api/adapters/save-yaml")
    def save_yaml_adapter(req: YamlAdapterRequest) -> Dict[str, Any]:
        safe_name = "".join(c for c in req.name if c.isalnum() or c in {"_", "-"}) or "custom_store"
        cfg = {
            "name": safe_name,
            "version": "1.0.0",
            "priority": 12,
            "domains": req.domains,
            "currency_hint": req.currency_hint,
            "selectors": req.selectors,
        }
        ad_dir = Path("adapters")
        ad_dir.mkdir(parents=True, exist_ok=True)
        out_path = ad_dir / f"{safe_name}.yaml"
        yaml_text = yaml.safe_dump(cfg, sort_keys=False, allow_unicode=True)
        out_path.write_text(yaml_text, encoding="utf-8")
        adapters.register(DeclarativeSiteAdapter(cfg))
        return {"saved": True, "path": str(out_path), "active_adapters": adapters.list_adapters(), "yaml": yaml_text}

    @app.post("/api/tools/landed-price")
    def tool_landed_price(req: LandedPriceRequest) -> Dict[str, Any]:
        lp = compute_landed_price(req.price, req.currency, req.promotion_text, req.shipping_text)
        if lp is None:
            raise HTTPException(status_code=400, detail="price must be > 0")
        return lp.to_dict()


    @app.post("/api/strategy/margin-defense")
    def strategy_margin_defense(req: MarginDefenseRequest) -> Dict[str, Any]:
        try:
            econ = SkuEconomics(
                own_price=req.own_price,
                cogs=req.cogs,
                platform_fee_pct=req.platform_fee_pct,
                fulfillment_cost=req.fulfillment_cost,
                min_margin_pct=req.min_margin_pct,
                currency=req.currency,
            )
            dec = evaluate_margin_defense(
                econ,
                competitor_price=req.competitor_price,
                competitor_availability=req.competitor_availability,
                competitor_landed_price=req.competitor_landed_price,
                competitor_domain=req.competitor_domain,
                product_title=req.product_title,
            )
            return dec.to_dict()
        except ValueError as exc:
            raise HTTPException(status_code=400, detail=str(exc))

    @app.put("/api/monitors/{monitor_id}/economics")
    def update_monitor_economics(monitor_id: str, req: EconomicsUpdateRequest) -> Dict[str, Any]:
        return db.set_product_economics(
            workspace_id=req.workspace_id,
            monitor_id=monitor_id,
            cogs=req.cogs,
            platform_fee_pct=req.platform_fee_pct,
            fulfillment_cost=req.fulfillment_cost,
            min_margin_pct=req.min_margin_pct,
            currency=req.currency,
        )

    @app.get("/api/workspaces/{workspace_id}/strategy/recommendations")
    def workspace_strategy_recommendations(workspace_id: str) -> List[Dict[str, Any]]:
        comp = build_comparison_table(db, workspace_id)
        comp_by_id = {c["monitor_id"]: c for c in comp}
        econs = db.list_product_economics(workspace_id)
        matches = db.list_product_matches(workspace_id)
        recs: List[Dict[str, Any]] = []
        for ec in econs:
            own_row = comp_by_id.get(ec["monitor_id"])
            if not own_row or own_row.get("price") is None:
                continue
            # Find matched competitor rows (fallback to any non-own same-currency competitor)
            matched_ids = [
                m["right_product_id"] if m["left_product_id"] == ec["monitor_id"] else m["left_product_id"]
                for m in matches
                if ec["monitor_id"] in {m["left_product_id"], m["right_product_id"]}
                and m.get("review_status") != "excluded"
            ]
            rival_rows = [comp_by_id[mid] for mid in matched_ids if mid in comp_by_id]
            if not rival_rows:
                rival_rows = [c for c in comp if not c["is_own_store"] and c["currency"] == own_row["currency"]]
            for rival in rival_rows:
                if rival.get("price") is None:
                    continue
                econ = SkuEconomics(
                    own_price=float(own_row["price"]),
                    cogs=float(ec["cogs"]),
                    platform_fee_pct=float(ec["platform_fee_pct"]),
                    fulfillment_cost=float(ec["fulfillment_cost"]),
                    min_margin_pct=float(ec["min_margin_pct"]),
                    currency=own_row["currency"] or ec["currency"],
                )
                dec = evaluate_margin_defense(
                    econ,
                    competitor_price=float(rival["price"]),
                    competitor_availability=rival["availability"],
                    competitor_landed_price=rival.get("effective_landed_price"),
                    competitor_domain=rival["site_domain"],
                    product_title=own_row["title"] or own_row["source_url"],
                )
                recs.append(dec.to_dict())
        return recs


    @app.post("/api/demo/seed")
    def seed_demo_endpoint() -> Dict[str, Any]:
        from shelfsignal.demo.seeder import seed_demo_workspace
        # The seeder deletes and recreates the database file. Close our connection first:
        # Windows refuses to delete an open file, and elsewhere the old connection (and its
        # WAL files) would keep pointing at the deleted database.
        if db_path != ":memory:":
            db.close()
            try:
                info = seed_demo_workspace(db_path)
            finally:
                # Re-open a fresh connection on app.state.db, even if seeding failed
                db._conn = ShelfSignalDB(db_path)._conn
            return info
        return {"db_path": ":memory:", "monitors_seeded": 0, "events_seeded": 0}

    @app.post("/api/workspaces/{workspace_id}/monitors/bulk")
    def bulk_create_monitors(workspace_id: str, req: BulkMonitorsRequest) -> Dict[str, Any]:
        existing = {m["url"] for m in db.list_monitors(workspace_id)}
        created = []
        for raw_url in req.urls:
            u = raw_url.strip()
            if not u.startswith(("http://", "https://")) or u in existing:
                continue
            domain = (urlparse(u).hostname or "local.fixture").lower().removeprefix("www.")
            mon = db.create_monitor(workspace_id=workspace_id, url=u, site_domain=domain)
            created.append(mon["id"])
            existing.add(u)
        return {"created_count": len(created), "monitor_ids": created}

    @app.post("/api/adapters/auto-detect")
    def auto_detect_selectors(req: AutoDetectRequest) -> Dict[str, Any]:
        rule = propose_page_selectors(req.html, site_domain=req.site_domain or "custom.example")
        return {"site_domain": rule.site_domain, "selectors": rule.selectors}

    return app
