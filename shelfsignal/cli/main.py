"""ShelfSignal CLI (`shelfsignal-cli`) for fetching, diffing, matching, monitoring, reporting & serving."""

from __future__ import annotations

import json
from pathlib import Path
from typing import Optional
from urllib.parse import urlparse

import click

from shelfsignal import __version__
from shelfsignal.ai.assistant import natural_language_query
from shelfsignal.detector.engine import detect_changes
from shelfsignal.matcher.engine import match_products
from shelfsignal.parser.extractor import extract_product
from shelfsignal.parser.validator import validate_observation
from shelfsignal.reports.generator import (
    build_comparison_table,
    export_csv,
    generate_agency_weekly_report,
)
from shelfsignal.schema.models import export_json_schemas
from shelfsignal.storage.database import ShelfSignalDB
from shelfsignal.worker.fetcher import HttpFirstFetcher
from shelfsignal.worker.runner import ShelfSignalWorker


def _load_observation_from_target(target: str, use_browser: bool = False) -> tuple[str, object]:
    p = Path(target)
    if p.exists():
        html = p.read_text(encoding="utf-8")
        url = f"https://fixture.local/{p.name}"
        obs = extract_product(html, url)
        validate_observation(obs)
        return url, obs
    fetcher = HttpFirstFetcher()
    if use_browser:
        if not fetcher.browser_renderer.is_available():
            raise click.ClickException('Playwright not installed. Run: pip install playwright && playwright install chromium')
        status, html = fetcher.browser_renderer.render(target)
        obs = extract_product(html, target)
        validate_observation(obs)
        return target, obs
    res, obs = fetcher.fetch_and_extract(target)
    if obs is None:
        raise click.ClickException(f"Failed to fetch {target}: {res.error_reason or res.run_status.value}")
    return target, obs


@click.group()
@click.version_option(version=__version__, prog_name="shelfsignal")
def cli() -> None:
    """ShelfSignal — Open-source competitive product intelligence CLI."""


@cli.command()
@click.argument("target")
@click.option("--pretty/--compact", default=True, help="Pretty-print JSON output.")
@click.option("--browser", is_flag=True, default=False, help="Render public page with local Playwright Chromium.")
def fetch(target: str, pretty: bool, browser: bool) -> None:
    """Fetch and parse a public product URL or local HTML file into standardized JSON."""
    _, obs = _load_observation_from_target(target, use_browser=browser)
    indent = 2 if pretty else None
    click.echo(json.dumps(obs.to_public_dict(), ensure_ascii=False, indent=indent))


@cli.command()
@click.argument("before_target")
@click.argument("after_target")
def diff(before_target: str, after_target: str) -> None:
    """Detect structured competitive changes between two product snapshots (URLs or HTML files)."""
    _, obs_before = _load_observation_from_target(before_target)
    _, obs_after = _load_observation_from_target(after_target)
    events = detect_changes(obs_before, obs_after)
    click.echo(json.dumps([json.loads(e.json()) for e in events], ensure_ascii=False, indent=2))


@cli.command()
@click.argument("left_target")
@click.argument("right_target")
def match(left_target: str, right_target: str) -> None:
    """Evaluate cross-site product matching between two product pages."""
    _, left_obs = _load_observation_from_target(left_target)
    _, right_obs = _load_observation_from_target(right_target)
    result = match_products(left_obs, right_obs)
    click.echo(json.dumps(result.dict(), ensure_ascii=False, indent=2))


@cli.group()
def monitor() -> None:
    """Manage local product monitors in SQLite."""


@monitor.command("add")
@click.argument("url")
@click.option("--db", "db_path", default="shelfsignal.db", help="SQLite database path.")
@click.option("--workspace", "workspace_id", default=None, help="Workspace ID (creates default if omitted).")
@click.option("--own/--competitor", default=False, help="Mark URL as your own store.")
def monitor_add(url: str, db_path: str, workspace_id: Optional[str], own: bool) -> None:
    """Add a product URL to monitoring."""
    db = ShelfSignalDB(db_path)
    ws_id = workspace_id
    if not ws_id:
        workspaces = db.list_workspaces()
        if workspaces:
            ws_id = workspaces[0]["id"]
        else:
            reg = db.register_user("local@shelfsignal.dev", "local-dev-pass", "Local Operator")
            ws_id = reg["default_workspace_id"]
    domain = (urlparse(url).hostname or "local.fixture").lower().removeprefix("www.")
    mon = db.create_monitor(ws_id, url=url, site_domain=domain, is_own_store=own)
    db.close()
    click.echo(json.dumps(mon, ensure_ascii=False, indent=2))


@monitor.command("run")
@click.option("--db", "db_path", default="shelfsignal.db", help="SQLite database path.")
@click.option("--workspace", "workspace_id", default=None, help="Workspace ID.")
def monitor_run(db_path: str, workspace_id: Optional[str]) -> None:
    """Run all active monitors in the workspace."""
    db = ShelfSignalDB(db_path)
    workspaces = db.list_workspaces()
    if not workspaces:
        db.close()
        raise click.ClickException("No workspaces found. Add a monitor first with `shelfsignal monitor add <url>`.")
    ws_id = workspace_id or workspaces[0]["id"]
    worker = ShelfSignalWorker(db)
    outcomes = worker.run_workspace(ws_id)
    summary = [
        {
            "monitor_id": o.monitor_id,
            "url": o.url,
            "status": o.run_status.value,
            "events": len(o.events),
            "price": o.observation.price if o.observation else None,
            "currency": o.observation.currency if o.observation else None,
            "error": o.error_reason,
        }
        for o in outcomes
    ]
    db.close()
    click.echo(json.dumps(summary, ensure_ascii=False, indent=2))


@cli.command("export")
@click.option("--db", "db_path", default="shelfsignal.db", help="SQLite database path.")
@click.option("--workspace", "workspace_id", default=None, help="Workspace ID.")
@click.option("--format", "fmt", type=click.Choice(["csv", "json"]), default="csv")
@click.option("--out", "out_path", default=None, help="Output file path (prints to stdout if omitted).")
def export_cmd(db_path: str, workspace_id: Optional[str], fmt: str, out_path: Optional[str]) -> None:
    """Export latest competitor price comparison table to CSV or JSON."""
    db = ShelfSignalDB(db_path)
    workspaces = db.list_workspaces()
    if not workspaces:
        db.close()
        raise click.ClickException("No workspaces found in database.")
    ws_id = workspace_id or workspaces[0]["id"]
    rows = build_comparison_table(db, ws_id)
    db.close()
    content = export_csv(rows) if fmt == "csv" else json.dumps(rows, ensure_ascii=False, indent=2)
    if out_path:
        Path(out_path).write_text(content, encoding="utf-8")
        click.echo(f"Exported {len(rows)} rows to {out_path}")
    else:
        click.echo(content)


@cli.command()
@click.option("--db", "db_path", default="shelfsignal.db", help="SQLite database path.")
@click.option("--workspace", "workspace_id", default=None, help="Workspace ID.")
@click.option("--format", "fmt", type=click.Choice(["markdown", "html"]), default="markdown")
@click.option("--out", "out_path", default=None, help="Write report to file.")
def report(db_path: str, workspace_id: Optional[str], fmt: str, out_path: Optional[str]) -> None:
    """Generate a weekly client competitive intelligence report."""
    db = ShelfSignalDB(db_path)
    workspaces = db.list_workspaces()
    if not workspaces:
        db.close()
        raise click.ClickException("No workspaces found in database.")
    ws_id = workspace_id or workspaces[0]["id"]
    output = generate_agency_weekly_report(db, ws_id, fmt=fmt)
    db.close()
    if out_path:
        Path(out_path).write_text(output, encoding="utf-8")
        click.echo(f"Report written to {out_path}")
    else:
        click.echo(output)


@cli.command()
@click.argument("question")
@click.option("--db", "db_path", default="shelfsignal.db", help="SQLite database path.")
@click.option("--workspace", "workspace_id", default=None, help="Workspace ID.")
def query(question: str, db_path: str, workspace_id: Optional[str]) -> None:
    """Ask a natural language question (EN or ZH) against structured ShelfSignal data."""
    db = ShelfSignalDB(db_path)
    workspaces = db.list_workspaces()
    if not workspaces:
        db.close()
        raise click.ClickException("No workspaces found in database.")
    ws_id = workspace_id or workspaces[0]["id"]
    ans = natural_language_query(db, ws_id, question)
    db.close()
    click.echo(json.dumps(ans, ensure_ascii=False, indent=2))


@cli.command("schema")
@click.option("--out", "out_path", default=None, help="Write JSON Schemas to file.")
def schema_cmd(out_path: Optional[str]) -> None:
    """Export ShelfSignal JSON Schema specifications."""
    payload = json.dumps(export_json_schemas(), ensure_ascii=False, indent=2)
    if out_path:
        Path(out_path).write_text(payload, encoding="utf-8")
        click.echo(f"Schemas written to {out_path}")
    else:
        click.echo(payload)


@cli.command()
@click.option("--host", default="127.0.0.1", help="Bind host.")
@click.option("--port", default=8000, type=int, help="Bind port.")
@click.option("--db", "db_path", default="shelfsignal.db", help="SQLite database path.")
def serve(host: str, port: int, db_path: str) -> None:
    """Start the ShelfSignal FastAPI server and interactive Web Dashboard."""
    import uvicorn

    from shelfsignal.api.app import create_app

    app = create_app(db_path=db_path, enable_scheduler=True)
    uvicorn.run(app, host=host, port=port)



@cli.command("mcp")
@click.option("--db", "db_path", default="shelfsignal.db", help="Default SQLite database path.")
def mcp_cmd(db_path: str) -> None:
    """Start the native JSON-RPC 2.0 stdio MCP Server for Claude Code / Cursor / AI agents."""
    from shelfsignal.mcp.server import ShelfSignalMCPServer

    ShelfSignalMCPServer(default_db_path=db_path).serve_stdio()


@cli.command("adapters")
def adapters_cmd() -> None:
    """List all registered built-in and plugin site adapters."""
    from shelfsignal.adapters.registry import AdapterRegistry

    click.echo(json.dumps({"adapters": AdapterRegistry().list_adapters()}, indent=2))



@cli.command("demo")
@click.option("--db", "db_path", default="shelfsignal_demo.db", help="Demo SQLite DB path.")
@click.option("--serve/--no-serve", default=False, help="Immediately start the Web Console on port 8000.")
@click.option("--port", default=8000, type=int, help="Port when --serve is enabled.")
def demo_cmd(db_path: str, serve: bool, port: int) -> None:
    """Seed a realistic 14-day Southeast Asia demo workspace (and optionally launch the console)."""
    from shelfsignal.demo.seeder import seed_demo_workspace

    info = seed_demo_workspace(db_path=db_path)
    click.echo(json.dumps(info, ensure_ascii=False, indent=2))
    if serve:
        import uvicorn
        from shelfsignal.api.app import create_app

        uvicorn.run(create_app(db_path=db_path, enable_scheduler=True), host="127.0.0.1", port=port)


@cli.command("landed-price")
@click.argument("price", type=float)
@click.option("--currency", default="USD")
@click.option("--promo", default="")
@click.option("--shipping", default="")
def landed_price_cmd(price: float, currency: str, promo: str, shipping: str) -> None:
    """Calculate US & international effective landed price including vouchers, BOGO & shipping thresholds."""
    from shelfsignal.parser.landed_price import compute_landed_price

    res = compute_landed_price(price, currency, promo, shipping)
    click.echo(json.dumps(res.to_dict() if res else {"error": "invalid price"}, ensure_ascii=False, indent=2))



@cli.command("margin")
@click.option("--own-price", required=True, type=float)
@click.option("--cogs", required=True, type=float)
@click.option("--comp-price", required=True, type=float)
@click.option("--fee-pct", default=3.0, type=float)
@click.option("--fulfillment", default=0.0, type=float)
@click.option("--min-margin", default=20.0, type=float)
@click.option("--comp-avail", default="in_stock")
@click.option("--currency", default="USD")
def margin_cmd(
    own_price: float,
    cogs: float,
    comp_price: float,
    fee_pct: float,
    fulfillment: float,
    min_margin: float,
    comp_avail: str,
    currency: str,
) -> None:
    """Evaluate deterministic Margin Defense pricing action against a competitor signal."""
    from shelfsignal.strategy.margin import SkuEconomics, evaluate_margin_defense

    econ = SkuEconomics(
        own_price=own_price,
        cogs=cogs,
        platform_fee_pct=fee_pct,
        fulfillment_cost=fulfillment,
        min_margin_pct=min_margin,
        currency=currency,
    )
    dec = evaluate_margin_defense(econ, competitor_price=comp_price, competitor_availability=comp_avail)
    click.echo(json.dumps(dec.to_dict(), ensure_ascii=False, indent=2))


if __name__ == "__main__":
    cli()
