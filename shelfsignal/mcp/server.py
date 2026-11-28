"""Native JSON-RPC 2.0 stdio MCP Server for ShelfSignal (Claude Code / Cursor / AI Agent ready)."""

from __future__ import annotations

import json
import sys
from pathlib import Path
from typing import Any, Dict, List, Optional

from shelfsignal import __version__
from shelfsignal.adapters.registry import AdapterRegistry
from shelfsignal.ai.assistant import natural_language_query, summarize_changes_with_evidence
from shelfsignal.detector.engine import detect_changes
from shelfsignal.matcher.engine import match_products
from shelfsignal.parser.validator import validate_observation
from shelfsignal.storage.database import ShelfSignalDB
from shelfsignal.worker.fetcher import HttpFirstFetcher

MCP_TOOLS: List[Dict[str, Any]] = [
    {
        "name": "shelfsignal_fetch_product",
        "description": "Fetch or parse a public product URL or local HTML fixture into standardized ShelfSignal JSON.",
        "inputSchema": {
            "type": "object",
            "properties": {
                "target": {"type": "string", "description": "Public HTTP(S) URL or local HTML file path."},
                "html": {"type": "string", "description": "Optional raw HTML string to parse directly."},
            },
            "required": ["target"],
        },
    },
    {
        "name": "shelfsignal_diff_products",
        "description": "Compare two product snapshots (HTML files or raw HTML) and return verified ChangeEvents.",
        "inputSchema": {
            "type": "object",
            "properties": {
                "before_target": {"type": "string"},
                "after_target": {"type": "string"},
            },
            "required": ["before_target", "after_target"],
        },
    },
    {
        "name": "shelfsignal_match_products",
        "description": "Run spec-aware cross-site product matching between two product pages (blocks size/pack mismatches).",
        "inputSchema": {
            "type": "object",
            "properties": {
                "left_target": {"type": "string"},
                "right_target": {"type": "string"},
            },
            "required": ["left_target", "right_target"],
        },
    },
    {
        "name": "shelfsignal_query_changes",
        "description": "Run an English or Chinese natural language query against a ShelfSignal workspace database.",
        "inputSchema": {
            "type": "object",
            "properties": {
                "question": {"type": "string", "description": "e.g. '过去 7 天哪些竞品降价超过 5%？'"},
                "workspace_id": {"type": "string"},
                "db_path": {"type": "string", "default": "shelfsignal.db"},
            },
            "required": ["question"],
        },
    },
    {
        "name": "shelfsignal_workspace_summary",
        "description": "Return an evidence-grounded competitive change summary and data quality metrics for a workspace.",
        "inputSchema": {
            "type": "object",
            "properties": {
                "workspace_id": {"type": "string"},
                "db_path": {"type": "string", "default": "shelfsignal.db"},
                "period": {"type": "string", "default": "past 7 days"},
            },
        },
    },
    {
        "name": "shelfsignal_list_adapters",
        "description": "List all registered built-in and community site adapters in ShelfSignal.",
        "inputSchema": {"type": "object", "properties": {}},
    },
    {
        "name": "shelfsignal_landed_price",
        "description": "Compute US & international effective landed price (list price minus vouchers + shipping threshold / BOGO unit cost).",
        "inputSchema": {
            "type": "object",
            "properties": {
                "price": {"type": "number"},
                "currency": {"type": "string", "default": "USD"},
                "promotion_text": {"type": "string"},
                "shipping_text": {"type": "string"},
            },
            "required": ["price"],
        },
    },
    {
        "name": "shelfsignal_discover_catalog",
        "description": "Scan a competitor category/collection HTML page to detect newly added or removed SKUs.",
        "inputSchema": {
            "type": "object",
            "properties": {
                "catalog_url": {"type": "string"},
                "html": {"type": "string"},
                "workspace_id": {"type": "string"},
                "db_path": {"type": "string", "default": "shelfsignal.db"},
                "auto_enroll": {"type": "boolean", "default": False},
            },
            "required": ["catalog_url", "html"],
        },
    },
    {
        "name": "shelfsignal_margin_defense",
        "description": "Compute deterministic profit margin, floor price, max safe voucher, and recommended pricing action against a competitor signal.",
        "inputSchema": {
            "type": "object",
            "properties": {
                "own_price": {"type": "number"},
                "cogs": {"type": "number"},
                "platform_fee_pct": {"type": "number", "default": 3.0},
                "fulfillment_cost": {"type": "number", "default": 0.0},
                "min_margin_pct": {"type": "number", "default": 20.0},
                "competitor_price": {"type": "number"},
                "competitor_availability": {"type": "string", "default": "in_stock"},
                "currency": {"type": "string", "default": "USD"},
            },
            "required": ["own_price", "cogs"],
        },
    },
]


class ShelfSignalMCPServer:
    """Compact, token-efficient JSON-RPC 2.0 MCP Server over stdio."""

    def __init__(self, default_db_path: str = "shelfsignal.db") -> None:
        self.default_db_path = default_db_path
        self.adapters = AdapterRegistry()

    def _parse_target(self, target: str, html: Optional[str] = None):
        if html is not None:
            obs = self.adapters.parse(target, html)
            validate_observation(obs)
            return obs
        p = Path(target)
        if p.exists():
            obs = self.adapters.parse(f"https://fixture.local/{p.name}", p.read_text(encoding="utf-8"))
            validate_observation(obs)
            return obs
        fetcher = HttpFirstFetcher()
        res, obs = fetcher.fetch_and_extract(target)
        if obs is None:
            raise RuntimeError(f"Fetch failed ({res.run_status.value}): {res.error_reason}")
        return obs

    def call_tool(self, name: str, arguments: Dict[str, Any]) -> Dict[str, Any]:
        if name == "shelfsignal_fetch_product":
            obs = self._parse_target(arguments["target"], html=arguments.get("html"))
            return obs.to_public_dict()

        if name == "shelfsignal_diff_products":
            before = self._parse_target(arguments["before_target"])
            after = self._parse_target(arguments["after_target"])
            events = detect_changes(before, after)
            return {"count": len(events), "events": [json.loads(e.json()) for e in events]}

        if name == "shelfsignal_match_products":
            left = self._parse_target(arguments["left_target"])
            right = self._parse_target(arguments["right_target"])
            return match_products(left, right).dict()

        if name == "shelfsignal_query_changes":
            db = ShelfSignalDB(arguments.get("db_path") or self.default_db_path)
            try:
                ws_id = arguments.get("workspace_id")
                if not ws_id:
                    wss = db.list_workspaces()
                    if not wss:
                        return {"error": "No workspaces found in database."}
                    ws_id = wss[0]["id"]
                return natural_language_query(db, ws_id, arguments["question"])
            finally:
                db.close()

        if name == "shelfsignal_workspace_summary":
            db = ShelfSignalDB(arguments.get("db_path") or self.default_db_path)
            try:
                ws_id = arguments.get("workspace_id")
                if not ws_id:
                    wss = db.list_workspaces()
                    if not wss:
                        return {"error": "No workspaces found in database."}
                    ws_id = wss[0]["id"]
                events = db.list_change_events(ws_id, limit=200)
                return {
                    "summary": summarize_changes_with_evidence(events, period_label=arguments.get("period", "past 7 days")),
                    "quality": db.get_data_quality_metrics(ws_id),
                }
            finally:
                db.close()

        if name == "shelfsignal_list_adapters":
            return {"adapters": self.adapters.list_adapters()}

        if name == "shelfsignal_landed_price":
            from shelfsignal.parser.landed_price import compute_landed_price

            res = compute_landed_price(
                arguments["price"],
                arguments.get("currency", "USD"),
                arguments.get("promotion_text"),
                arguments.get("shipping_text"),
            )
            return res.to_dict() if res else {"error": "Invalid price"}

        if name == "shelfsignal_discover_catalog":
            from shelfsignal.worker.catalog import CatalogDiscoveryEngine

            db = ShelfSignalDB(arguments.get("db_path") or self.default_db_path)
            try:
                ws_id = arguments.get("workspace_id")
                if not ws_id:
                    wss = db.list_workspaces()
                    if not wss:
                        return {"error": "No workspaces found in database."}
                    ws_id = wss[0]["id"]
                eng = CatalogDiscoveryEngine(db)
                return eng.scan_catalog_html(
                    ws_id,
                    arguments["catalog_url"],
                    arguments["html"],
                    auto_enroll=bool(arguments.get("auto_enroll", False)),
                ).to_dict()
            finally:
                db.close()

        if name == "shelfsignal_margin_defense":
            from shelfsignal.strategy.margin import SkuEconomics, evaluate_margin_defense

            econ = SkuEconomics(
                own_price=float(arguments["own_price"]),
                cogs=float(arguments["cogs"]),
                platform_fee_pct=float(arguments.get("platform_fee_pct", 3.0)),
                fulfillment_cost=float(arguments.get("fulfillment_cost", 0.0)),
                min_margin_pct=float(arguments.get("min_margin_pct", 20.0)),
                currency=str(arguments.get("currency", "USD")),
            )
            dec = evaluate_margin_defense(
                econ,
                competitor_price=arguments.get("competitor_price"),
                competitor_availability=str(arguments.get("competitor_availability", "in_stock")),
            )
            return dec.to_dict()

        raise ValueError(f"Unknown MCP tool: {name}")

    def handle_request(self, request: Dict[str, Any]) -> Optional[Dict[str, Any]]:
        """Process a single JSON-RPC 2.0 MCP message and return response dict (None for notifications)."""
        req_id = request.get("id")
        method = request.get("method")
        params = request.get("params") or {}

        if method == "notifications/initialized":
            return None

        if method == "initialize":
            return {
                "jsonrpc": "2.0",
                "id": req_id,
                "result": {
                    "protocolVersion": "2024-11-05",
                    "serverInfo": {"name": "shelfsignal-mcp", "version": __version__},
                    "capabilities": {"tools": {}},
                },
            }

        if method == "tools/list":
            return {"jsonrpc": "2.0", "id": req_id, "result": {"tools": MCP_TOOLS}}

        if method == "tools/call":
            tool_name = params.get("name", "")
            tool_args = params.get("arguments") or {}
            try:
                output = self.call_tool(tool_name, tool_args)
                return {
                    "jsonrpc": "2.0",
                    "id": req_id,
                    "result": {
                        "content": [{"type": "text", "text": json.dumps(output, ensure_ascii=False)}],
                        "isError": False,
                    },
                }
            except Exception as exc:
                return {
                    "jsonrpc": "2.0",
                    "id": req_id,
                    "result": {
                        "content": [{"type": "text", "text": json.dumps({"error": str(exc)}, ensure_ascii=False)}],
                        "isError": True,
                    },
                }

        return {
            "jsonrpc": "2.0",
            "id": req_id,
            "error": {"code": -32601, "message": f"Method not found: {method}"},
        }

    def serve_stdio(self) -> None:
        """Run blocking JSON-RPC 2.0 loop over stdin/stdout."""
        for line in sys.stdin:
            line = line.strip()
            if not line:
                continue
            try:
                req = json.loads(line)
            except Exception:
                continue
            resp = self.handle_request(req)
            if resp is not None:
                sys.stdout.write(json.dumps(resp, ensure_ascii=False) + "\n")
                sys.stdout.flush()


def main() -> None:
    ShelfSignalMCPServer().serve_stdio()


if __name__ == "__main__":
    main()
