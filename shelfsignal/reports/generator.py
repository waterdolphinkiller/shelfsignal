"""Historical trends, CSV export, Agency weekly reports, and free SEO utility calculators."""

from __future__ import annotations

import csv
import html as html_lib
import io
import json
from collections import defaultdict
from typing import Any, Dict, List, Optional

from bs4 import BeautifulSoup

from shelfsignal.parser.landed_price import compute_landed_price
from shelfsignal.schema.models import utc_now_iso
from shelfsignal.storage.database import ShelfSignalDB


def build_price_history(db: ShelfSignalDB, workspace_id: str, monitor_id: str) -> List[Dict[str, Any]]:
    """Return chronological price & availability history for a monitored product."""
    rows = db.list_observations(workspace_id, monitor_id=monitor_id, limit=500)
    rows.reverse()
    return [
        {
            "collected_at": r["collected_at"],
            "price": r["price"],
            "original_price": r["original_price"],
            "currency": r["currency"],
            "availability": r["availability"],
            "promotion_text": r["promotion_text"],
            "confidence": r["confidence"],
        }
        for r in rows
    ]


def build_comparison_table(db: ShelfSignalDB, workspace_id: str) -> List[Dict[str, Any]]:
    """Return latest standardized observation per monitor for side-by-side competitor comparison."""
    monitors = db.list_monitors(workspace_id)
    table: List[Dict[str, Any]] = []
    for m in monitors:
        obs_list = db.list_observations(workspace_id, monitor_id=m["id"], limit=1)
        latest = obs_list[0] if obs_list else None
        table.append(
            {
                "monitor_id": m["id"],
                "site_domain": m["site_domain"],
                "source_url": m["url"],
                "is_own_store": bool(m["is_own_store"]),
                "title": latest["title"] if latest else None,
                "brand": latest["brand"] if latest else None,
                "sku": latest["sku"] if latest else None,
                "variant": latest["variant"] if latest else None,
                "price": latest["price"] if latest else None,
                "original_price": latest["original_price"] if latest else None,
                "discount_percent": latest["discount_percent"] if latest else None,
                "currency": latest["currency"] if latest else None,
                "availability": latest["availability"] if latest else "unknown",
                "promotion_text": latest["promotion_text"] if latest else None,
                "shipping_text": latest["shipping_text"] if latest else None,
                "effective_landed_price": (lp.effective_landed_price if (latest and (lp := compute_landed_price(latest["price"], latest["currency"], latest["promotion_text"], latest["shipping_text"]))) else None),
                "confidence": latest["confidence"] if latest else 0.0,
                "collected_at": latest["collected_at"] if latest else None,
            }
        )
    return table


def export_csv(rows: List[Dict[str, Any]], fieldnames: Optional[List[str]] = None) -> str:
    """Serialize structured rows into RFC-4180 UTF-8 CSV text."""
    if not rows:
        cols = fieldnames or ["monitor_id", "title", "price", "currency", "availability", "source_url"]
        buf = io.StringIO()
        writer = csv.DictWriter(buf, fieldnames=cols)
        writer.writeheader()
        return buf.getvalue()
    cols = fieldnames or list(rows[0].keys())
    buf = io.StringIO()
    writer = csv.DictWriter(buf, fieldnames=cols, extrasaction="ignore")
    writer.writeheader()
    for r in rows:
        writer.writerow(r)
    return buf.getvalue()


def generate_agency_weekly_report(
    db: ShelfSignalDB,
    workspace_id: str,
    fmt: str = "markdown",
) -> str:
    """Generate an evidence-backed Agency Client Weekly Competitive Report (Markdown or Branded HTML)."""
    ws = db.get_workspace(workspace_id) or {"name": workspace_id, "brand_name": "ShelfSignal Client", "brand_color": "#1f4e5f"}
    events = db.list_change_events(workspace_id, limit=200)
    comparison = build_comparison_table(db, workspace_id)
    quality = db.get_data_quality_metrics(workspace_id)

    drops = [e for e in events if e["event_type"] == "price_drop"]
    increases = [e for e in events if e["event_type"] == "price_increase"]
    oos = [e for e in events if e["event_type"] == "stock_out"]
    restocks = [e for e in events if e["event_type"] == "restocked"]
    new_items = [e for e in events if e["event_type"] == "product_added"]

    generated_at = utc_now_iso()
    brand = ws.get("brand_name") or ws.get("name")

    if fmt == "html":
        accent = ws.get("brand_color") or "#1f4e5f"
        svg_chart_html = ""
        for m in db.list_monitors(workspace_id):
            hist = build_price_history(db, workspace_id, m["id"])
            if len(hist) >= 2:
                svg_chart_html = render_price_trend_svg(hist, accent=accent, title=m.get("site_domain", ""))
                break
        event_rows_html = ""
        for e in events[:40]:
            event_rows_html += (
                f"<tr><td>{html_lib.escape(str(e['detected_at']))}</td>"
                f"<td><code>{html_lib.escape(str(e['event_type']))}</code></td>"
                f"<td>{html_lib.escape(str(e['product_title'] or e['source_url']))}</td>"
                f"<td>{html_lib.escape(str(e['site_domain']))}</td>"
                f"<td>{html_lib.escape(str(e['old_value'] or '-'))} → {html_lib.escape(str(e['new_value'] or '-'))}</td>"
                f"<td><a href='{html_lib.escape(str(e['source_url']))}'>Source</a></td></tr>"
            )
        comp_rows_html = ""
        for c in comparison:
            p_str = f"{c['currency'] or ''} {c['price']:.2f}" if c["price"] is not None else "N/A"
            comp_rows_html += (
                f"<tr><td>{html_lib.escape(str(c['title'] or c['source_url']))}</td>"
                f"<td>{html_lib.escape(str(c['site_domain']))}</td>"
                f"<td><strong>{html_lib.escape(p_str)}</strong></td>"
                f"<td>{html_lib.escape(str(c['availability']))}</td>"
                f"<td>{html_lib.escape(str(c['promotion_text'] or '-'))}</td>"
                f"<td><a href='{html_lib.escape(str(c['source_url']))}'>Link</a></td></tr>"
            )
        return f"""<!DOCTYPE html>
<html lang="en">
<head>
<meta charset="utf-8"/>
<title>{html_lib.escape(brand)} — Weekly Competitive Intelligence Report</title>
<style>
  body {{ font-family: -apple-system, BlinkMacSystemFont, 'Segoe UI', sans-serif; color: #1a202c; background: #faf9f6; margin: 0; padding: 32px; }}
  .wrap {{ max-width: 980px; margin: 0 auto; background: #fff; border: 1px solid #e2e0d8; border-radius: 10px; padding: 32px; }}
  h1 {{ margin: 0 0 6px; color: {accent}; font-size: 26px; }}
  .meta {{ color: #64748b; font-size: 13px; margin-bottom: 24px; }}
  .kpis {{ display: grid; grid-template-columns: repeat(4, 1fr); gap: 12px; margin-bottom: 24px; }}
  .kpi {{ background: #f8f7f3; border-left: 4px solid {accent}; padding: 14px; border-radius: 6px; }}
  .kpi .num {{ font-size: 24px; font-weight: 700; color: #0f172a; }}
  .kpi .lbl {{ font-size: 12px; color: #64748b; }}
  table {{ width: 100%; border-collapse: collapse; font-size: 13px; margin-top: 12px; margin-bottom: 24px; }}
  th, td {{ border-bottom: 1px solid #e2e8f0; padding: 9px 10px; text-align: left; }}
  th {{ background: #f1f5f9; font-weight: 600; }}
  a {{ color: {accent}; text-decoration: none; }}
  @media print {{ body {{ background:#fff; padding:0; }} .wrap {{ border:none; }} .no-print {{ display:none; }} }}
</style>
</head>
<body>
<div class="wrap">
  <h1>{html_lib.escape(brand)} — Weekly Competitive Intelligence Report</h1>
  <div class="meta">Workspace: {html_lib.escape(ws['name'])} | Generated: {generated_at} | Field Extraction Rate: {quality['field_extraction_success_rate']*100:.1f}%</div>
  <div class="kpis">
    <div class="kpi"><div class="num">{len(drops)}</div><div class="lbl">Price Drops</div></div>
    <div class="kpi"><div class="num">{len(oos)}</div><div class="lbl">Stock-Outs</div></div>
    <div class="kpi"><div class="num">{len(new_items)}</div><div class="lbl">New Products</div></div>
    <div class="kpi"><div class="num">{len(comparison)}</div><div class="lbl">Monitored SKUs</div></div>
  </div>
  {svg_chart_html}
  <div class='no-print' style='margin-bottom:16px;'><button onclick='window.print()' style='background:{accent};color:#fff;border:none;padding:8px 16px;border-radius:6px;cursor:pointer;font-weight:600;'>Print / Save as PDF</button></div>
  <h2>Verified Change Events</h2>
  <table><thead><tr><th>Detected At</th><th>Type</th><th>Product</th><th>Competitor</th><th>Before → After</th><th>Evidence</th></tr></thead>
  <tbody>{event_rows_html or '<tr><td colspan="6">No change events recorded yet.</td></tr>'}</tbody></table>
  <h2>Latest Competitor Price & Stock Matrix</h2>
  <table><thead><tr><th>Product</th><th>Store</th><th>Price</th><th>Availability</th><th>Promotion</th><th>Source</th></tr></thead>
  <tbody>{comp_rows_html or '<tr><td colspan="6">No products monitored yet.</td></tr>'}</tbody></table>
</div>
</body>
</html>"""

    # Markdown report
    lines = [
        f"# {brand} — Weekly Competitive Intelligence Report",
        f"- **Workspace:** {ws['name']} (`{workspace_id}`)",
        f"- **Generated At:** {generated_at}",
        f"- **Monitored SKUs:** {len(comparison)} | **Extraction Success Rate:** {quality['field_extraction_success_rate']*100:.1f}%",
        "",
        "## Executive Summary",
        f"- **Price Drops:** {len(drops)}",
        f"- **Price Increases:** {len(increases)}",
        f"- **Stock-Outs:** {len(oos)} | **Restocks:** {len(restocks)}",
        f"- **New SKUs Detected:** {len(new_items)}",
        "",
        "## Verified Change Events (With Evidence)",
        "| Detected At | Event | Product | Competitor | Change | Evidence |",
        "|---|---|---|---|---|---|",
    ]
    for e in events[:30]:
        delta = f"{e['delta_percent']:+.1f}%" if e["delta_percent"] is not None else f"{e['old_value']} -> {e['new_value']}"
        lines.append(
            f"| {e['detected_at']} | `{e['event_type']}` | {e['product_title'] or '-'} | {e['site_domain']} | {delta} | [Source]({e['source_url']}) |"
        )
    if not events:
        lines.append("| - | - | No events recorded yet | - | - | - |")

    lines.extend(
        [
            "",
            "## Current Competitor Price Matrix",
            "| Product | Domain | Price | Original | Availability | Promo | Source |",
            "|---|---|---|---|---|---|---|",
        ]
    )
    for c in comparison:
        p = f"{c['currency'] or ''} {c['price']:.2f}" if c["price"] is not None else "N/A"
        op = f"{c['currency'] or ''} {c['original_price']:.2f}" if c["original_price"] is not None else "-"
        lines.append(
            f"| {c['title'] or '-'} | {c['site_domain']} | {p} | {op} | {c['availability']} | {c['promotion_text'] or '-'} | [Link]({c['source_url']}) |"
        )
    return "\n".join(lines)


# ---------- Section 10.3 Free SEO Utility Tools ----------


def price_change_calculator(old_price: float, new_price: float, currency: str = "USD") -> Dict[str, Any]:
    """Free Tool 1: Calculate competitor price change delta & percentage."""
    if old_price <= 0:
        raise ValueError("old_price must be > 0")
    diff = round(new_price - old_price, 2)
    pct = round((diff / old_price) * 100.0, 2)
    direction = "decrease" if diff < 0 else ("increase" if diff > 0 else "unchanged")
    return {
        "old_price": old_price,
        "new_price": new_price,
        "currency": currency,
        "delta_amount": diff,
        "delta_percent": pct,
        "direction": direction,
    }


def discount_checker(original_price: float, sale_price: float, advertised_discount_pct: Optional[float] = None) -> Dict[str, Any]:
    """Free Tool 2: Verify whether original price, sale price, and advertised discount % are consistent."""
    if original_price <= 0 or sale_price < 0:
        raise ValueError("original_price must be > 0 and sale_price >= 0")
    actual_pct = round(((original_price - sale_price) / original_price) * 100.0, 2)
    is_valid_discount = sale_price <= original_price
    advertised_match = None
    if advertised_discount_pct is not None:
        advertised_match = abs(actual_pct - advertised_discount_pct) <= 1.0
    return {
        "original_price": original_price,
        "sale_price": sale_price,
        "savings_amount": round(original_price - sale_price, 2),
        "actual_discount_percent": actual_pct,
        "is_valid_discount": is_valid_discount,
        "advertised_discount_percent": advertised_discount_pct,
        "advertised_matches_actual": advertised_match,
    }


def structured_data_tester(html: str) -> Dict[str, Any]:
    """Free Tool 3: Inspect HTML for Schema.org Product / Offer JSON-LD structured data."""
    soup = BeautifulSoup(html, "lxml")
    found_types: List[str] = []
    products: List[Dict[str, Any]] = []
    errors: List[str] = []

    for idx, script in enumerate(soup.find_all("script", attrs={"type": "application/ld+json"})):
        raw = (script.string or script.get_text() or "").strip()
        if not raw:
            continue
        try:
            data = json.loads(raw)
        except Exception as exc:
            errors.append(f"script_{idx}_invalid_json:{exc}")
            continue
        nodes = data if isinstance(data, list) else (data.get("@graph", [data]) if isinstance(data, dict) else [])
        for node in nodes:
            if not isinstance(node, dict):
                continue
            t = str(node.get("@type") or "Unknown")
            found_types.append(t)
            if t.lower() in {"product", "productgroup"}:
                offers = node.get("offers")
                has_offer = bool(offers)
                products.append(
                    {
                        "name": node.get("name"),
                        "sku": node.get("sku"),
                        "gtin": node.get("gtin13") or node.get("gtin"),
                        "has_offers": has_offer,
                        "brand": node.get("brand"),
                    }
                )

    return {
        "has_json_ld": len(found_types) > 0,
        "has_product_schema": len(products) > 0,
        "detected_types": found_types,
        "products": products,
        "errors": errors,
    }


def render_price_trend_svg(history: List[Dict[str, Any]], accent: str = "#134652", title: str = "", width: int = 860, height: int = 195) -> str:
    """Render a clean, zero-dependency inline SVG price trend chart for Agency PDF/HTML reports."""
    pts = [h for h in history if h.get("price") is not None]
    if len(pts) < 2:
        return ""
    prices = [float(p["price"]) for p in pts]
    lo, hi = min(prices), max(prices)
    span = max(hi - lo, 1.0)
    pad_x, pad_y = 48, 24
    inner_w, inner_h = width - pad_x * 2, height - pad_y * 2

    coords = []
    for idx, p in enumerate(pts):
        x = pad_x + (inner_w * idx / max(len(pts) - 1, 1))
        y = pad_y + inner_h - ((float(p["price"]) - lo) / span) * inner_h
        coords.append((round(x, 1), round(y, 1), p))

    polyline = " ".join(f"{x},{y}" for x, y, _ in coords)
    dots = "".join(
        f'<circle cx="{x}" cy="{y}" r="4" fill="{accent}" />'
        f'<text x="{x}" y="{y - 9}" text-anchor="middle" font-size="10" fill="#334155">{float(p["price"]):.2f}</text>'
        f'<text x="{x}" y="{pad_y + inner_h + 16}" text-anchor="middle" font-size="9" fill="#64748b">{str(p.get("collected_at", ""))[5:10]}</text>'
        for x, y, p in coords
    )
    cur = pts[-1].get("currency") or ""
    return (
        f'<div style="margin:18px 0 22px;padding:14px;background:#faf8f4;border:1px solid #e2e0d8;border-radius:8px;">'
        f'<div style="font-size:12px;font-weight:600;color:#475569;margin-bottom:6px;">Price Trend{(" — " + html_lib.escape(title)) if title else ""} ({html_lib.escape(str(cur))})</div>'
        f'<svg viewBox="0 0 {width} {height}" width="100%" height="{height}" xmlns="http://www.w3.org/2000/svg">'
        f'<line x1="{pad_x}" y1="{pad_y + inner_h}" x2="{width - pad_x}" y2="{pad_y + inner_h}" stroke="#cbd5e1" stroke-width="1"/>'
        f'<polyline fill="none" stroke="{accent}" stroke-width="2.5" points="{polyline}" />'
        f'{dots}</svg></div>'
    )
