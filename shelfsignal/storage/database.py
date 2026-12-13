"""SQLite (PostgreSQL-compatible) storage implementing all 16 ShelfSignal core tables, RBAC, quotas & privacy."""

from __future__ import annotations

import hashlib
import hmac
import json
import os
import secrets
import sqlite3
import threading
from contextlib import closing
from pathlib import Path
from typing import Any, Dict, List, Optional, Tuple

from shelfsignal.schema.models import (
    PLAN_LIMITS,
    AlertRule,
    AvailabilityStatus,
    ChangeEvent,
    MatchLevel,
    MatchReviewStatus,
    PageType,
    ParserSelectorRule,
    PlanTier,
    ProductMatchResult,
    ProductObservation,
    TaskRunStatus,
    new_id,
    utc_now_iso,
)

SCHEMA_SQL = """
PRAGMA foreign_keys = ON;

CREATE TABLE IF NOT EXISTS users (
    id TEXT PRIMARY KEY,
    email TEXT UNIQUE NOT NULL,
    password_hash TEXT NOT NULL,
    full_name TEXT NOT NULL DEFAULT '',
    api_token TEXT UNIQUE NOT NULL,
    created_at TEXT NOT NULL
);

CREATE TABLE IF NOT EXISTS organizations (
    id TEXT PRIMARY KEY,
    name TEXT NOT NULL,
    owner_user_id TEXT NOT NULL,
    plan_tier TEXT NOT NULL DEFAULT 'free',
    created_at TEXT NOT NULL,
    FOREIGN KEY (owner_user_id) REFERENCES users(id) ON DELETE CASCADE
);

CREATE TABLE IF NOT EXISTS workspaces (
    id TEXT PRIMARY KEY,
    organization_id TEXT NOT NULL,
    name TEXT NOT NULL,
    brand_name TEXT DEFAULT '',
    brand_color TEXT DEFAULT '#1f4e5f',
    default_currency TEXT DEFAULT 'USD',
    created_at TEXT NOT NULL,
    FOREIGN KEY (organization_id) REFERENCES organizations(id) ON DELETE CASCADE
);

CREATE TABLE IF NOT EXISTS workspace_members (
    workspace_id TEXT NOT NULL,
    user_id TEXT NOT NULL,
    role TEXT NOT NULL DEFAULT 'member',
    PRIMARY KEY (workspace_id, user_id),
    FOREIGN KEY (workspace_id) REFERENCES workspaces(id) ON DELETE CASCADE,
    FOREIGN KEY (user_id) REFERENCES users(id) ON DELETE CASCADE
);

CREATE TABLE IF NOT EXISTS competitors (
    id TEXT PRIMARY KEY,
    workspace_id TEXT NOT NULL,
    name TEXT NOT NULL,
    domain TEXT NOT NULL,
    country TEXT DEFAULT 'US',
    notes TEXT DEFAULT '',
    created_at TEXT NOT NULL,
    FOREIGN KEY (workspace_id) REFERENCES workspaces(id) ON DELETE CASCADE
);

CREATE TABLE IF NOT EXISTS monitors (
    id TEXT PRIMARY KEY,
    workspace_id TEXT NOT NULL,
    competitor_id TEXT,
    url TEXT NOT NULL,
    site_domain TEXT NOT NULL,
    page_type TEXT NOT NULL DEFAULT 'product_detail',
    frequency_minutes INTEGER NOT NULL DEFAULT 1440,
    price_threshold_pct REAL NOT NULL DEFAULT 5.0,
    monitored_fields_json TEXT NOT NULL DEFAULT '["price","availability","title","promotion_text","shipping_text"]',
    is_own_store INTEGER NOT NULL DEFAULT 0,
    status TEXT NOT NULL DEFAULT 'active',
    last_etag TEXT,
    last_modified TEXT,
    last_checked_at TEXT,
    consecutive_failures INTEGER NOT NULL DEFAULT 0,
    consecutive_oos INTEGER NOT NULL DEFAULT 0,
    created_at TEXT NOT NULL,
    FOREIGN KEY (workspace_id) REFERENCES workspaces(id) ON DELETE CASCADE
);

CREATE TABLE IF NOT EXISTS products (
    id TEXT PRIMARY KEY,
    workspace_id TEXT NOT NULL,
    canonical_title TEXT NOT NULL,
    brand TEXT,
    sku TEXT,
    gtin TEXT,
    variant TEXT,
    category TEXT,
    is_own_product INTEGER NOT NULL DEFAULT 0,
    created_at TEXT NOT NULL,
    FOREIGN KEY (workspace_id) REFERENCES workspaces(id) ON DELETE CASCADE
);

CREATE TABLE IF NOT EXISTS product_sources (
    id TEXT PRIMARY KEY,
    product_id TEXT NOT NULL,
    monitor_id TEXT NOT NULL,
    competitor_id TEXT,
    source_url TEXT NOT NULL,
    site_domain TEXT NOT NULL,
    created_at TEXT NOT NULL,
    FOREIGN KEY (product_id) REFERENCES products(id) ON DELETE CASCADE,
    FOREIGN KEY (monitor_id) REFERENCES monitors(id) ON DELETE CASCADE
);

CREATE TABLE IF NOT EXISTS product_matches (
    id TEXT PRIMARY KEY,
    workspace_id TEXT NOT NULL,
    left_product_id TEXT NOT NULL,
    right_product_id TEXT NOT NULL,
    match_level TEXT NOT NULL,
    score REAL NOT NULL,
    signals_json TEXT NOT NULL DEFAULT '{}',
    review_status TEXT NOT NULL DEFAULT 'pending',
    auto_price_compare_allowed INTEGER NOT NULL DEFAULT 0,
    reason TEXT DEFAULT '',
    updated_at TEXT NOT NULL,
    FOREIGN KEY (workspace_id) REFERENCES workspaces(id) ON DELETE CASCADE
);

CREATE TABLE IF NOT EXISTS snapshots (
    id TEXT PRIMARY KEY,
    workspace_id TEXT NOT NULL,
    monitor_id TEXT NOT NULL,
    source_url TEXT NOT NULL,
    status_code INTEGER NOT NULL,
    content_hash TEXT,
    storage_path TEXT,
    used_browser_render INTEGER NOT NULL DEFAULT 0,
    run_status TEXT NOT NULL,
    error_reason TEXT,
    collected_at TEXT NOT NULL,
    FOREIGN KEY (monitor_id) REFERENCES monitors(id) ON DELETE CASCADE
);

CREATE TABLE IF NOT EXISTS product_observations (
    id TEXT PRIMARY KEY,
    workspace_id TEXT NOT NULL,
    monitor_id TEXT NOT NULL,
    product_id TEXT,
    snapshot_id TEXT,
    source_url TEXT NOT NULL,
    site_domain TEXT NOT NULL,
    title TEXT,
    brand TEXT,
    sku TEXT,
    gtin TEXT,
    variant TEXT,
    category TEXT,
    price REAL,
    currency TEXT,
    original_price REAL,
    discount_percent REAL,
    availability TEXT NOT NULL,
    promotion_text TEXT,
    shipping_text TEXT,
    image_url TEXT,
    language TEXT DEFAULT 'en',
    confidence REAL NOT NULL DEFAULT 0.0,
    parser_version TEXT NOT NULL DEFAULT 'builtin-v1',
    status TEXT NOT NULL DEFAULT 'success',
    raw_json TEXT NOT NULL,
    collected_at TEXT NOT NULL,
    FOREIGN KEY (monitor_id) REFERENCES monitors(id) ON DELETE CASCADE
);

CREATE TABLE IF NOT EXISTS change_events (
    id TEXT PRIMARY KEY,
    workspace_id TEXT NOT NULL,
    monitor_id TEXT,
    product_id TEXT,
    source_url TEXT NOT NULL,
    site_domain TEXT NOT NULL,
    product_title TEXT,
    event_type TEXT NOT NULL,
    field_name TEXT NOT NULL,
    old_value TEXT,
    new_value TEXT,
    delta_amount REAL,
    delta_percent REAL,
    currency TEXT,
    severity TEXT NOT NULL,
    business_summary TEXT NOT NULL,
    before_snapshot_id TEXT,
    after_snapshot_id TEXT,
    parser_version TEXT NOT NULL,
    confidence REAL NOT NULL DEFAULT 0.0,
    acknowledged INTEGER NOT NULL DEFAULT 0,
    useful_feedback INTEGER,
    detected_at TEXT NOT NULL,
    FOREIGN KEY (workspace_id) REFERENCES workspaces(id) ON DELETE CASCADE
);

CREATE TABLE IF NOT EXISTS parser_versions (
    id TEXT PRIMARY KEY,
    site_domain TEXT NOT NULL,
    version_tag TEXT NOT NULL,
    selectors_json TEXT NOT NULL,
    is_active INTEGER NOT NULL DEFAULT 0,
    created_by TEXT NOT NULL DEFAULT 'system',
    notes TEXT DEFAULT '',
    created_at TEXT NOT NULL
);

CREATE TABLE IF NOT EXISTS parser_test_runs (
    id TEXT PRIMARY KEY,
    parser_version_id TEXT NOT NULL,
    site_domain TEXT NOT NULL,
    total_cases INTEGER NOT NULL,
    passed_cases INTEGER NOT NULL,
    pass_rate REAL NOT NULL,
    can_publish INTEGER NOT NULL,
    details_json TEXT NOT NULL,
    ran_at TEXT NOT NULL,
    FOREIGN KEY (parser_version_id) REFERENCES parser_versions(id) ON DELETE CASCADE
);

CREATE TABLE IF NOT EXISTS alerts (
    id TEXT PRIMARY KEY,
    workspace_id TEXT NOT NULL,
    name TEXT NOT NULL,
    monitor_id TEXT,
    config_json TEXT NOT NULL,
    enabled INTEGER NOT NULL DEFAULT 1,
    created_at TEXT NOT NULL,
    FOREIGN KEY (workspace_id) REFERENCES workspaces(id) ON DELETE CASCADE
);

CREATE TABLE IF NOT EXISTS notification_deliveries (
    id TEXT PRIMARY KEY,
    alert_id TEXT NOT NULL,
    event_id TEXT NOT NULL,
    channel TEXT NOT NULL,
    target TEXT NOT NULL,
    status TEXT NOT NULL,
    payload_preview TEXT NOT NULL,
    error_message TEXT,
    sent_at TEXT NOT NULL
);

CREATE TABLE IF NOT EXISTS usage_records (
    id TEXT PRIMARY KEY,
    organization_id TEXT NOT NULL,
    workspace_id TEXT NOT NULL,
    metric TEXT NOT NULL,
    quantity INTEGER NOT NULL DEFAULT 1,
    recorded_at TEXT NOT NULL
);

CREATE TABLE IF NOT EXISTS product_economics (
    monitor_id TEXT PRIMARY KEY,
    workspace_id TEXT NOT NULL,
    cogs REAL NOT NULL,
    platform_fee_pct REAL NOT NULL DEFAULT 3.0,
    fulfillment_cost REAL NOT NULL DEFAULT 0.0,
    min_margin_pct REAL NOT NULL DEFAULT 20.0,
    currency TEXT NOT NULL DEFAULT 'USD',
    updated_at TEXT NOT NULL,
    FOREIGN KEY (monitor_id) REFERENCES monitors(id) ON DELETE CASCADE
);

CREATE TABLE IF NOT EXISTS catalog_items (
    workspace_id TEXT NOT NULL,
    catalog_url TEXT NOT NULL,
    item_url TEXT NOT NULL,
    title TEXT,
    last_price REAL,
    currency TEXT,
    first_seen_at TEXT NOT NULL,
    last_seen_at TEXT NOT NULL,
    is_active INTEGER NOT NULL DEFAULT 1,
    PRIMARY KEY (workspace_id, catalog_url, item_url)
);

CREATE INDEX IF NOT EXISTS idx_obs_monitor_time ON product_observations(monitor_id, collected_at DESC);
CREATE INDEX IF NOT EXISTS idx_events_ws_time ON change_events(workspace_id, detected_at DESC);
CREATE INDEX IF NOT EXISTS idx_usage_org_metric ON usage_records(organization_id, metric, recorded_at);
"""


def _hash_password(password: str, salt: Optional[str] = None) -> str:
    s = salt or secrets.token_hex(16)
    dk = hashlib.pbkdf2_hmac("sha256", password.encode("utf-8"), s.encode("utf-8"), 100_000)
    return f"{s}${dk.hex()}"


def _verify_password(password: str, stored: str) -> bool:
    try:
        salt, expected = stored.split("$", 1)
    except ValueError:
        return False
    candidate = _hash_password(password, salt=salt).split("$", 1)[1]
    return hmac.compare_digest(candidate, expected)



class _LockedSQLiteConnection:
    """Thread-safe RLock proxy around sqlite3.Connection preventing concurrent write collisions."""

    def __init__(self, raw_conn: sqlite3.Connection) -> None:
        self._raw = raw_conn
        self._lock = threading.RLock()

    def execute(self, sql: str, params=()):
        with self._lock:
            return self._raw.execute(sql, params)

    # Fetching steps the SQLite statement too. Keep the cursor inside the lock
    # until it is exhausted or closed, even when row conversion raises.
    def fetchone(self, sql: str, params=()) -> Optional[sqlite3.Row]:
        with self._lock, closing(self._raw.execute(sql, params)) as cursor:
            return cursor.fetchone()

    def fetchall(self, sql: str, params=()) -> List[sqlite3.Row]:
        with self._lock, closing(self._raw.execute(sql, params)) as cursor:
            return cursor.fetchall()

    def executescript(self, sql: str):
        with self._lock:
            return self._raw.executescript(sql)

    def commit(self) -> None:
        with self._lock:
            self._raw.commit()

    def close(self) -> None:
        with self._lock:
            self._raw.close()


class ShelfSignalDB:
    """Thread-safe SQLite database repository for ShelfSignal."""

    def __init__(self, db_path: str | Path = "shelfsignal.db") -> None:
        self.db_path = str(db_path)
        if self.db_path != ":memory:":
            Path(self.db_path).parent.mkdir(parents=True, exist_ok=True)
        raw_conn = sqlite3.connect(self.db_path, check_same_thread=False)
        raw_conn.row_factory = sqlite3.Row
        self._conn = _LockedSQLiteConnection(raw_conn)
        if self.db_path != ":memory:":
            self._conn.execute("PRAGMA journal_mode=WAL;")
            self._conn.execute("PRAGMA synchronous=NORMAL;")
            self._conn.execute("PRAGMA busy_timeout=5000;")
        self._conn.executescript(SCHEMA_SQL)
        self._conn.commit()

    def close(self) -> None:
        self._conn.close()

    # ---------- Auth, Organization & Workspaces ----------

    def register_user(
        self,
        email: str,
        password: str,
        full_name: str = "",
        org_name: Optional[str] = None,
        plan_tier: str = PlanTier.FREE.value,
    ) -> Dict[str, Any]:
        now = utc_now_iso()
        user_id = new_id("usr")
        token = f"ss_{secrets.token_urlsafe(24)}"
        pw_hash = _hash_password(password)
        self._conn.execute(
            "INSERT INTO users(id, email, password_hash, full_name, api_token, created_at) VALUES (?, ?, ?, ?, ?, ?)",
            (user_id, email.strip().lower(), pw_hash, full_name, token, now),
        )
        org_id = new_id("org")
        self._conn.execute(
            "INSERT INTO organizations(id, name, owner_user_id, plan_tier, created_at) VALUES (?, ?, ?, ?, ?)",
            (org_id, org_name or f"{full_name or email.split('@')[0]}'s Team", user_id, plan_tier, now),
        )
        ws = self.create_workspace(org_id, "Default Workspace", user_id=user_id, role="owner")
        self._conn.commit()
        return {
            "user_id": user_id,
            "email": email.strip().lower(),
            "full_name": full_name,
            "api_token": token,
            "organization_id": org_id,
            "default_workspace_id": ws["id"],
        }

    def authenticate_user(self, email: str, password: str) -> Optional[Dict[str, Any]]:
        row = self._conn.fetchone(
            "SELECT * FROM users WHERE email = ?", (email.strip().lower(),)
        )
        if not row or not _verify_password(password, row["password_hash"]):
            return None
        org = self._conn.fetchone(
            "SELECT id, name, plan_tier FROM organizations WHERE owner_user_id = ? LIMIT 1",
            (row["id"],),
        )
        return {
            "user_id": row["id"],
            "email": row["email"],
            "full_name": row["full_name"],
            "api_token": row["api_token"],
            "organization_id": org["id"] if org else None,
            "plan_tier": org["plan_tier"] if org else PlanTier.FREE.value,
        }

    def get_user_by_token(self, token: str) -> Optional[Dict[str, Any]]:
        row = self._conn.fetchone("SELECT * FROM users WHERE api_token = ?", (token,))
        return dict(row) if row else None

    def create_workspace(
        self,
        organization_id: str,
        name: str,
        brand_name: str = "",
        brand_color: str = "#1f4e5f",
        default_currency: str = "USD",
        user_id: Optional[str] = None,
        role: str = "owner",
    ) -> Dict[str, Any]:
        ws_id = new_id("ws")
        now = utc_now_iso()
        self._conn.execute(
            """INSERT INTO workspaces(id, organization_id, name, brand_name, brand_color, default_currency, created_at)
               VALUES (?, ?, ?, ?, ?, ?, ?)""",
            (ws_id, organization_id, name, brand_name or name, brand_color, default_currency, now),
        )
        if user_id:
            self._conn.execute(
                "INSERT OR REPLACE INTO workspace_members(workspace_id, user_id, role) VALUES (?, ?, ?)",
                (ws_id, user_id, role),
            )
        self._conn.commit()
        return {
            "id": ws_id,
            "organization_id": organization_id,
            "name": name,
            "brand_name": brand_name or name,
            "brand_color": brand_color,
            "default_currency": default_currency,
            "created_at": now,
        }

    def list_workspaces(self, organization_id: Optional[str] = None) -> List[Dict[str, Any]]:
        if organization_id:
            rows = self._conn.fetchall(
                "SELECT * FROM workspaces WHERE organization_id = ? ORDER BY created_at ASC",
                (organization_id,),
            )
        else:
            rows = self._conn.fetchall("SELECT * FROM workspaces ORDER BY created_at ASC")
        return [dict(r) for r in rows]

    def get_workspace(self, workspace_id: str) -> Optional[Dict[str, Any]]:
        row = self._conn.fetchone("SELECT * FROM workspaces WHERE id = ?", (workspace_id,))
        return dict(row) if row else None

    # ---------- Competitors & Monitors ----------

    def add_competitor(
        self, workspace_id: str, name: str, domain: str, country: str = "US", notes: str = ""
    ) -> Dict[str, Any]:
        cid = new_id("cmp")
        now = utc_now_iso()
        self._conn.execute(
            "INSERT INTO competitors(id, workspace_id, name, domain, country, notes, created_at) VALUES (?, ?, ?, ?, ?, ?, ?)",
            (cid, workspace_id, name, domain.lower().removeprefix("www."), country, notes, now),
        )
        self._conn.commit()
        return {"id": cid, "workspace_id": workspace_id, "name": name, "domain": domain, "country": country}

    def list_competitors(self, workspace_id: str) -> List[Dict[str, Any]]:
        rows = self._conn.fetchall(
            "SELECT * FROM competitors WHERE workspace_id = ? ORDER BY created_at DESC",
            (workspace_id,),
        )
        return [dict(r) for r in rows]

    def create_monitor(
        self,
        workspace_id: str,
        url: str,
        site_domain: str,
        competitor_id: Optional[str] = None,
        page_type: str = PageType.PRODUCT_DETAIL.value,
        frequency_minutes: int = 1440,
        price_threshold_pct: float = 5.0,
        is_own_store: bool = False,
    ) -> Dict[str, Any]:
        mid = new_id("mon")
        now = utc_now_iso()
        self._conn.execute(
            """INSERT INTO monitors(
                id, workspace_id, competitor_id, url, site_domain, page_type,
                frequency_minutes, price_threshold_pct, is_own_store, created_at
            ) VALUES (?, ?, ?, ?, ?, ?, ?, ?, ?, ?)""",
            (
                mid,
                workspace_id,
                competitor_id,
                url,
                site_domain,
                page_type,
                frequency_minutes,
                price_threshold_pct,
                1 if is_own_store else 0,
                now,
            ),
        )
        self._conn.commit()
        return self.get_monitor(mid)  # type: ignore[return-value]

    def get_monitor(self, monitor_id: str) -> Optional[Dict[str, Any]]:
        row = self._conn.fetchone("SELECT * FROM monitors WHERE id = ?", (monitor_id,))
        return dict(row) if row else None

    def list_monitors(self, workspace_id: str) -> List[Dict[str, Any]]:
        rows = self._conn.fetchall(
            "SELECT * FROM monitors WHERE workspace_id = ? ORDER BY created_at DESC",
            (workspace_id,),
        )
        return [dict(r) for r in rows]

    def delete_monitor(self, monitor_id: str) -> bool:
        """Delete a monitor and cascade its snapshots/observations (privacy compliance)."""
        # Remove compressed snapshot files if present
        snap_rows = self._conn.fetchall(
            "SELECT storage_path FROM snapshots WHERE monitor_id = ? AND storage_path IS NOT NULL",
            (monitor_id,),
        )
        for sr in snap_rows:
            try:
                p = Path(sr["storage_path"])
                if p.exists():
                    p.unlink()
            except Exception:
                pass
        cur = self._conn.execute("DELETE FROM monitors WHERE id = ?", (monitor_id,))
        self._conn.commit()
        return cur.rowcount > 0

    def update_monitor_state(
        self,
        monitor_id: str,
        etag: Optional[str] = None,
        last_modified: Optional[str] = None,
        consecutive_failures: int = 0,
        consecutive_oos: int = 0,
    ) -> None:
        self._conn.execute(
            """UPDATE monitors
               SET last_etag = COALESCE(?, last_etag),
                   last_modified = COALESCE(?, last_modified),
                   last_checked_at = ?,
                   consecutive_failures = ?,
                   consecutive_oos = ?
               WHERE id = ?""",
            (etag, last_modified, utc_now_iso(), consecutive_failures, consecutive_oos, monitor_id),
        )
        self._conn.commit()

    # ---------- Products, Snapshots & Observations ----------

    def upsert_product_for_monitor(
        self, workspace_id: str, monitor_id: str, obs: ProductObservation, is_own_product: bool = False
    ) -> str:
        existing = self._conn.fetchone(
            "SELECT product_id FROM product_sources WHERE monitor_id = ? LIMIT 1", (monitor_id,)
        )
        if existing:
            pid = existing["product_id"]
            self._conn.execute(
                """UPDATE products SET canonical_title = COALESCE(?, canonical_title),
                   brand = COALESCE(?, brand), sku = COALESCE(?, sku),
                   gtin = COALESCE(?, gtin), variant = COALESCE(?, variant),
                   category = COALESCE(?, category)
                   WHERE id = ?""",
                (obs.title, obs.brand, obs.sku, obs.gtin, obs.variant, obs.category, pid),
            )
            self._conn.commit()
            return pid

        pid = new_id("prd")
        now = utc_now_iso()
        self._conn.execute(
            """INSERT INTO products(id, workspace_id, canonical_title, brand, sku, gtin, variant, category, is_own_product, created_at)
               VALUES (?, ?, ?, ?, ?, ?, ?, ?, ?, ?)""",
            (
                pid,
                workspace_id,
                obs.title or obs.source_url,
                obs.brand,
                obs.sku,
                obs.gtin,
                obs.variant,
                obs.category,
                1 if is_own_product else 0,
                now,
            ),
        )
        self._conn.execute(
            """INSERT INTO product_sources(id, product_id, monitor_id, source_url, site_domain, created_at)
               VALUES (?, ?, ?, ?, ?, ?)""",
            (new_id("src"), pid, monitor_id, obs.source_url, obs.site_domain, now),
        )
        self._conn.commit()
        return pid

    def save_snapshot(
        self,
        workspace_id: str,
        monitor_id: str,
        source_url: str,
        status_code: int,
        content_hash: Optional[str],
        storage_path: Optional[str],
        used_browser_render: bool,
        run_status: TaskRunStatus,
        error_reason: Optional[str] = None,
    ) -> str:
        sid = new_id("snp")
        self._conn.execute(
            """INSERT INTO snapshots(
                id, workspace_id, monitor_id, source_url, status_code, content_hash,
                storage_path, used_browser_render, run_status, error_reason, collected_at
            ) VALUES (?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?)""",
            (
                sid,
                workspace_id,
                monitor_id,
                source_url,
                status_code,
                content_hash,
                storage_path,
                1 if used_browser_render else 0,
                run_status.value,
                error_reason,
                utc_now_iso(),
            ),
        )
        self._conn.commit()
        return sid

    def save_observation(
        self,
        workspace_id: str,
        monitor_id: str,
        obs: ProductObservation,
        product_id: Optional[str] = None,
        snapshot_id: Optional[str] = None,
    ) -> str:
        self._conn.execute(
            """INSERT INTO product_observations(
                id, workspace_id, monitor_id, product_id, snapshot_id, source_url, site_domain,
                title, brand, sku, gtin, variant, category, price, currency, original_price,
                discount_percent, availability, promotion_text, shipping_text, image_url,
                language, confidence, parser_version, status, raw_json, collected_at
            ) VALUES (?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?)""",
            (
                obs.observation_id,
                workspace_id,
                monitor_id,
                product_id,
                snapshot_id,
                obs.source_url,
                obs.site_domain,
                obs.title,
                obs.brand,
                obs.sku,
                obs.gtin,
                obs.variant,
                obs.category,
                obs.price,
                obs.currency,
                obs.original_price,
                obs.discount_percent,
                obs.availability.value,
                obs.promotion_text,
                obs.shipping_text,
                obs.image_url,
                obs.language,
                obs.confidence,
                obs.parser_version,
                obs.status.value,
                obs.json(),
                obs.collected_at,
            ),
        )
        self._conn.commit()
        return obs.observation_id

    def get_latest_valid_observation(self, monitor_id: str) -> Tuple[Optional[ProductObservation], Optional[str]]:
        row = self._conn.fetchone(
            """SELECT raw_json, snapshot_id FROM product_observations
               WHERE monitor_id = ? AND status IN ('success', 'partial_success')
               ORDER BY collected_at DESC LIMIT 1""",
            (monitor_id,),
        )
        if not row:
            return None, None
        return ProductObservation.parse_raw(row["raw_json"]), row["snapshot_id"]

    def list_observations(
        self, workspace_id: str, monitor_id: Optional[str] = None, limit: int = 200
    ) -> List[Dict[str, Any]]:
        if monitor_id:
            rows = self._conn.fetchall(
                "SELECT * FROM product_observations WHERE workspace_id = ? AND monitor_id = ? ORDER BY collected_at DESC LIMIT ?",
                (workspace_id, monitor_id, limit),
            )
        else:
            rows = self._conn.fetchall(
                "SELECT * FROM product_observations WHERE workspace_id = ? ORDER BY collected_at DESC LIMIT ?",
                (workspace_id, limit),
            )
        return [dict(r) for r in rows]

    # ---------- Change Events & North Star Feedback ----------

    def save_change_event(self, event: ChangeEvent) -> str:
        self._conn.execute(
            """INSERT INTO change_events(
                id, workspace_id, monitor_id, product_id, source_url, site_domain, product_title,
                event_type, field_name, old_value, new_value, delta_amount, delta_percent,
                currency, severity, business_summary, before_snapshot_id, after_snapshot_id,
                parser_version, confidence, acknowledged, useful_feedback, detected_at
            ) VALUES (?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?)""",
            (
                event.event_id,
                event.workspace_id,
                event.monitor_id,
                event.product_id,
                event.source_url,
                event.site_domain,
                event.product_title,
                event.event_type.value,
                event.field_name,
                json.dumps(event.old_value, ensure_ascii=False) if isinstance(event.old_value, (list, dict)) else (str(event.old_value) if event.old_value is not None else None),
                json.dumps(event.new_value, ensure_ascii=False) if isinstance(event.new_value, (list, dict)) else (str(event.new_value) if event.new_value is not None else None),
                event.delta_amount,
                event.delta_percent,
                event.currency,
                event.severity.value,
                event.business_summary,
                event.before_snapshot_id,
                event.after_snapshot_id,
                event.parser_version,
                event.confidence,
                1 if event.acknowledged else 0,
                None if event.useful_feedback is None else (1 if event.useful_feedback else 0),
                event.detected_at,
            ),
        )
        self._conn.commit()
        return event.event_id

    def list_change_events(
        self,
        workspace_id: str,
        event_type: Optional[str] = None,
        since_iso: Optional[str] = None,
        limit: int = 200,
    ) -> List[Dict[str, Any]]:
        query = "SELECT * FROM change_events WHERE workspace_id = ?"
        params: List[Any] = [workspace_id]
        if event_type:
            query += " AND event_type = ?"
            params.append(event_type)
        if since_iso:
            query += " AND detected_at >= ?"
            params.append(since_iso)
        query += " ORDER BY detected_at DESC LIMIT ?"
        params.append(limit)
        rows = self._conn.fetchall(query, params)
        return [dict(r) for r in rows]

    def set_event_feedback(self, event_id: str, useful: bool, acknowledged: bool = True) -> bool:
        """Record North Star metric feedback (Weekly Useful Change Events)."""
        cur = self._conn.execute(
            "UPDATE change_events SET useful_feedback = ?, acknowledged = ? WHERE id = ?",
            (1 if useful else 0, 1 if acknowledged else 0, event_id),
        )
        self._conn.commit()
        return cur.rowcount > 0

    # ---------- Product Matches (Human-in-the-Loop) ----------

    def save_product_match(self, workspace_id: str, match: ProductMatchResult) -> str:
        self._conn.execute(
            """INSERT OR REPLACE INTO product_matches(
                id, workspace_id, left_product_id, right_product_id, match_level,
                score, signals_json, review_status, auto_price_compare_allowed, reason, updated_at
            ) VALUES (?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?)""",
            (
                match.match_id,
                workspace_id,
                match.left_product_id,
                match.right_product_id,
                match.level.value,
                match.score,
                json.dumps(match.signals, ensure_ascii=False),
                match.review_status.value,
                1 if match.auto_price_compare_allowed else 0,
                match.reason,
                utc_now_iso(),
            ),
        )
        self._conn.commit()
        return match.match_id

    def review_product_match(self, match_id: str, status: MatchReviewStatus) -> bool:
        auto_ok = 1 if status in {MatchReviewStatus.CONFIRMED, MatchReviewStatus.MERGED} else 0
        cur = self._conn.execute(
            "UPDATE product_matches SET review_status = ?, auto_price_compare_allowed = ?, updated_at = ? WHERE id = ?",
            (status.value, auto_ok, utc_now_iso(), match_id),
        )
        self._conn.commit()
        return cur.rowcount > 0

    def list_product_matches(self, workspace_id: str) -> List[Dict[str, Any]]:
        rows = self._conn.fetchall(
            "SELECT * FROM product_matches WHERE workspace_id = ? ORDER BY score DESC",
            (workspace_id,),
        )
        return [dict(r) for r in rows]

    # ---------- Parser Versions, Test Runs & Rollback ----------

    def save_parser_version(self, rule: ParserSelectorRule) -> str:
        self._conn.execute(
            """INSERT INTO parser_versions(id, site_domain, version_tag, selectors_json, is_active, created_by, notes, created_at)
               VALUES (?, ?, ?, ?, ?, ?, ?, ?)""",
            (
                rule.version_id,
                rule.site_domain,
                rule.version_tag,
                json.dumps(rule.selectors, ensure_ascii=False),
                1 if rule.is_active else 0,
                rule.created_by,
                rule.notes,
                rule.created_at,
            ),
        )
        self._conn.commit()
        return rule.version_id

    def save_parser_test_run(
        self,
        parser_version_id: str,
        site_domain: str,
        total_cases: int,
        passed_cases: int,
        pass_rate: float,
        can_publish: bool,
        details: List[Dict[str, Any]],
    ) -> str:
        rid = new_id("ptr")
        self._conn.execute(
            """INSERT INTO parser_test_runs(
                id, parser_version_id, site_domain, total_cases, passed_cases, pass_rate, can_publish, details_json, ran_at
            ) VALUES (?, ?, ?, ?, ?, ?, ?, ?, ?)""",
            (
                rid,
                parser_version_id,
                site_domain,
                total_cases,
                passed_cases,
                pass_rate,
                1 if can_publish else 0,
                json.dumps(details, ensure_ascii=False),
                utc_now_iso(),
            ),
        )
        self._conn.commit()
        return rid

    def activate_parser_version(self, version_id: str) -> bool:
        row = self._conn.fetchone(
            "SELECT site_domain FROM parser_versions WHERE id = ?", (version_id,)
        )
        if not row:
            return False
        self._conn.execute(
            "UPDATE parser_versions SET is_active = 0 WHERE site_domain = ?", (row["site_domain"],)
        )
        self._conn.execute("UPDATE parser_versions SET is_active = 1 WHERE id = ?", (version_id,))
        self._conn.commit()
        return True

    def get_active_parser(self, site_domain: str) -> Optional[ParserSelectorRule]:
        row = self._conn.fetchone(
            "SELECT * FROM parser_versions WHERE site_domain = ? AND is_active = 1 ORDER BY created_at DESC LIMIT 1",
            (site_domain,),
        )
        if not row:
            return None
        return ParserSelectorRule(
            version_id=row["id"],
            site_domain=row["site_domain"],
            version_tag=row["version_tag"],
            selectors=json.loads(row["selectors_json"]),
            is_active=True,
            created_by=row["created_by"],
            created_at=row["created_at"],
            notes=row["notes"],
        )

    # ---------- Alerts & Notification Deliveries ----------

    def save_alert_rule(self, rule: AlertRule) -> str:
        self._conn.execute(
            """INSERT OR REPLACE INTO alerts(id, workspace_id, name, monitor_id, config_json, enabled, created_at)
               VALUES (?, ?, ?, ?, ?, ?, ?)""",
            (rule.alert_id, rule.workspace_id, rule.name, rule.monitor_id, rule.json(), 1 if rule.enabled else 0, utc_now_iso()),
        )
        self._conn.commit()
        return rule.alert_id

    def list_alert_rules(self, workspace_id: str) -> List[AlertRule]:
        rows = self._conn.fetchall(
            "SELECT config_json FROM alerts WHERE workspace_id = ? AND enabled = 1", (workspace_id,)
        )
        return [AlertRule.parse_raw(r["config_json"]) for r in rows]

    def save_notification_delivery(
        self,
        delivery_id: str,
        alert_id: str,
        event_id: str,
        channel: str,
        target: str,
        status: str,
        payload_preview: str,
        error_message: Optional[str] = None,
    ) -> None:
        self._conn.execute(
            """INSERT INTO notification_deliveries(
                id, alert_id, event_id, channel, target, status, payload_preview, error_message, sent_at
            ) VALUES (?, ?, ?, ?, ?, ?, ?, ?, ?)""",
            (delivery_id, alert_id, event_id, channel, target, status, payload_preview, error_message, utc_now_iso()),
        )
        self._conn.commit()

    # ---------- Usage, Quotas & Data Quality Metrics ----------

    def record_usage(self, organization_id: str, workspace_id: str, metric: str, quantity: int = 1) -> None:
        self._conn.execute(
            "INSERT INTO usage_records(id, organization_id, workspace_id, metric, quantity, recorded_at) VALUES (?, ?, ?, ?, ?, ?)",
            (new_id("usg"), organization_id, workspace_id, metric, quantity, utc_now_iso()),
        )
        self._conn.commit()

    def get_usage_summary(self, organization_id: str) -> Dict[str, Any]:
        org = self._conn.fetchone("SELECT plan_tier FROM organizations WHERE id = ?", (organization_id,))
        tier = org["plan_tier"] if org else PlanTier.FREE.value
        limits = PLAN_LIMITS.get(tier, PLAN_LIMITS[PlanTier.FREE.value])

        ws_count = self._conn.fetchone(
            "SELECT COUNT(*) AS c FROM workspaces WHERE organization_id = ?", (organization_id,)
        )["c"]
        mon_count = self._conn.fetchone(
            """SELECT COUNT(*) AS c FROM monitors m
               JOIN workspaces w ON m.workspace_id = w.id
               WHERE w.organization_id = ? AND m.status = 'active'""",
            (organization_id,),
        )["c"]

        rows = self._conn.fetchall(
            "SELECT metric, SUM(quantity) AS total FROM usage_records WHERE organization_id = ? GROUP BY metric",
            (organization_id,),
        )
        metrics = {r["metric"]: int(r["total"]) for r in rows}

        return {
            "organization_id": organization_id,
            "plan_tier": tier,
            "limits": limits,
            "current": {
                "workspaces": ws_count,
                "active_monitors": mon_count,
                "successful_fetches": metrics.get("successful_fetch", 0),
                "browser_renders": metrics.get("browser_render", 0),
                "webhook_calls": metrics.get("webhook_call", 0),
            },
        }

    def get_data_quality_metrics(self, workspace_id: str) -> Dict[str, Any]:
        """Compute Section 6.5 & 15.2 operational data quality and North Star metrics."""
        obs_total = self._conn.fetchone(
            "SELECT COUNT(*) AS c FROM product_observations WHERE workspace_id = ?", (workspace_id,)
        )["c"]
        obs_ok = self._conn.fetchone(
            "SELECT COUNT(*) AS c FROM product_observations WHERE workspace_id = ? AND status = 'success'",
            (workspace_id,),
        )["c"]
        price_valid = self._conn.fetchone(
            "SELECT COUNT(*) AS c FROM product_observations WHERE workspace_id = ? AND price IS NOT NULL AND price > 0",
            (workspace_id,),
        )["c"]
        matches_total = self._conn.fetchone(
            "SELECT COUNT(*) AS c FROM product_matches WHERE workspace_id = ?", (workspace_id,)
        )["c"]
        matches_confirmed = self._conn.fetchone(
            "SELECT COUNT(*) AS c FROM product_matches WHERE workspace_id = ? AND review_status IN ('confirmed','merged')",
            (workspace_id,),
        )["c"]
        useful_events = self._conn.fetchone(
            "SELECT COUNT(*) AS c FROM change_events WHERE workspace_id = ? AND useful_feedback = 1",
            (workspace_id,),
        )["c"]
        false_positives = self._conn.fetchone(
            "SELECT COUNT(*) AS c FROM change_events WHERE workspace_id = ? AND useful_feedback = 0",
            (workspace_id,),
        )["c"]
        rated_events = useful_events + false_positives

        return {
            "workspace_id": workspace_id,
            "total_observations": obs_total,
            "field_extraction_success_rate": round(obs_ok / obs_total, 3) if obs_total else 0.0,
            "price_sanity_pass_rate": round(price_valid / obs_total, 3) if obs_total else 0.0,
            "match_manual_confirmation_rate": round(matches_confirmed / matches_total, 3) if matches_total else 0.0,
            "useful_change_events": useful_events,
            "false_positive_rate": round(false_positives / rated_events, 3) if rated_events else 0.0,
        }


    # ---------- Product Unit Economics (v0.5.0 Margin Defense) ----------

    def set_product_economics(
        self,
        workspace_id: str,
        monitor_id: str,
        cogs: float,
        platform_fee_pct: float = 3.0,
        fulfillment_cost: float = 0.0,
        min_margin_pct: float = 20.0,
        currency: str = "USD",
    ) -> Dict[str, Any]:
        now = utc_now_iso()
        self._conn.execute(
            """INSERT OR REPLACE INTO product_economics(
                monitor_id, workspace_id, cogs, platform_fee_pct, fulfillment_cost, min_margin_pct, currency, updated_at
            ) VALUES (?, ?, ?, ?, ?, ?, ?, ?)""",
            (monitor_id, workspace_id, cogs, platform_fee_pct, fulfillment_cost, min_margin_pct, currency, now),
        )
        self._conn.commit()
        return {
            "monitor_id": monitor_id,
            "workspace_id": workspace_id,
            "cogs": cogs,
            "platform_fee_pct": platform_fee_pct,
            "fulfillment_cost": fulfillment_cost,
            "min_margin_pct": min_margin_pct,
            "currency": currency,
            "updated_at": now,
        }

    def list_product_economics(self, workspace_id: str) -> List[Dict[str, Any]]:
        rows = self._conn.fetchall(
            "SELECT * FROM product_economics WHERE workspace_id = ?", (workspace_id,)
        )
        return [dict(r) for r in rows]

    def export_workspace_data(self, workspace_id: str) -> Dict[str, Any]:
        """Export all workspace data in JSON format (Section 12 data portability)."""
        return {
            "workspace": self.get_workspace(workspace_id),
            "competitors": self.list_competitors(workspace_id),
            "monitors": self.list_monitors(workspace_id),
            "observations": self.list_observations(workspace_id, limit=5000),
            "change_events": self.list_change_events(workspace_id, limit=5000),
            "product_matches": self.list_product_matches(workspace_id),
        }
