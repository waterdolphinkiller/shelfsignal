"""Catalog Discovery Pipeline: monitors competitor category pages to detect new/removed SKUs and auto-enroll."""

from __future__ import annotations

from dataclasses import dataclass, field
from typing import Any, Dict, List, Optional
from urllib.parse import urlparse

from shelfsignal.parser.extractor import extract_listing_items
from shelfsignal.schema.models import (
    ChangeEvent,
    ChangeEventType,
    ListPageItem,
    Severity,
    utc_now_iso,
)
from shelfsignal.storage.database import ShelfSignalDB


@dataclass
class CatalogDiscoveryOutcome:
    catalog_url: str
    total_found: int
    added_items: List[ListPageItem] = field(default_factory=list)
    removed_urls: List[str] = field(default_factory=list)
    enrolled_monitor_ids: List[str] = field(default_factory=list)
    events: List[ChangeEvent] = field(default_factory=list)
    next_page_url: Optional[str] = None
    warning: Optional[str] = None

    def to_dict(self) -> Dict[str, Any]:
        return {
            "catalog_url": self.catalog_url,
            "total_found": self.total_found,
            "added_count": len(self.added_items),
            "removed_count": len(self.removed_urls),
            "added_items": [i.dict() for i in self.added_items],
            "removed_urls": self.removed_urls,
            "enrolled_monitor_ids": self.enrolled_monitor_ids,
            "events_count": len(self.events),
            "next_page_url": self.next_page_url,
            "warning": self.warning,
        }


class CatalogDiscoveryEngine:
    """Compares category/collection snapshots to detect newly launched or delisted competitor SKUs."""

    def __init__(self, db: ShelfSignalDB) -> None:
        self.db = db
        self._ensure_table()

    def _ensure_table(self) -> None:
        self.db._conn.execute(
            """CREATE TABLE IF NOT EXISTS catalog_items (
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
            )"""
        )
        self.db._conn.commit()

    def scan_catalog_html(
        self,
        workspace_id: str,
        catalog_url: str,
        html: str,
        auto_enroll: bool = False,
        max_auto_enroll: int = 20,
    ) -> CatalogDiscoveryOutcome:
        self._ensure_table()
        items, next_url = extract_listing_items(html, catalog_url)
        now = utc_now_iso()
        domain = (urlparse(catalog_url).hostname or "local.fixture").lower().removeprefix("www.")

        prev_rows = self.db._conn.execute(
            "SELECT item_url, title FROM catalog_items WHERE workspace_id = ? AND catalog_url = ? AND is_active = 1",
            (workspace_id, catalog_url),
        ).fetchall()
        prev_map = {r["item_url"]: r["title"] for r in prev_rows}
        # Safety guard: never mass-delist existing SKUs if a transient blank/error page returns 0 items
        if not items and prev_map:
            return CatalogDiscoveryOutcome(
                catalog_url=catalog_url,
                total_found=0,
                next_page_url=next_url,
                warning="empty_catalog_page_aborted_delist",
            )
        curr_urls = {i.url for i in items}

        added: List[ListPageItem] = []
        removed: List[str] = []
        events: List[ChangeEvent] = []
        enrolled: List[str] = []

        existing_monitors = {m["url"] for m in self.db.list_monitors(workspace_id)}

        for item in items:
            if item.url not in prev_map:
                added.append(item)
                self.db._conn.execute(
                    """INSERT OR REPLACE INTO catalog_items(
                        workspace_id, catalog_url, item_url, title, last_price, currency, first_seen_at, last_seen_at, is_active
                    ) VALUES (?, ?, ?, ?, ?, ?, ?, ?, 1)""",
                    (workspace_id, catalog_url, item.url, item.title, item.price, item.currency, now, now),
                )
                # Only emit product_added change event if this catalog was already seeded before (avoid baseline noise)
                if prev_map:
                    ev = ChangeEvent(
                        workspace_id=workspace_id,
                        source_url=item.url,
                        site_domain=domain,
                        product_title=item.title or item.url,
                        event_type=ChangeEventType.PRODUCT_ADDED,
                        field_name="catalog_listing",
                        old_value=None,
                        new_value=item.title or item.url,
                        currency=item.currency,
                        severity=Severity.MEDIUM,
                        business_summary=f"New competitor SKU discovered in {domain} catalog: {item.title or item.url}.",
                        confidence=0.9,
                    )
                    self.db.save_change_event(ev)
                    events.append(ev)

                if auto_enroll and item.url not in existing_monitors and len(enrolled) < max_auto_enroll:
                    mon = self.db.create_monitor(
                        workspace_id=workspace_id,
                        url=item.url,
                        site_domain=(urlparse(item.url).hostname or domain).lower().removeprefix("www."),
                    )
                    enrolled.append(mon["id"])
                    existing_monitors.add(item.url)
            else:
                self.db._conn.execute(
                    """UPDATE catalog_items SET title = COALESCE(?, title), last_price = COALESCE(?, last_price),
                       currency = COALESCE(?, currency), last_seen_at = ?, is_active = 1
                       WHERE workspace_id = ? AND catalog_url = ? AND item_url = ?""",
                    (item.title, item.price, item.currency, now, workspace_id, catalog_url, item.url),
                )

        # Detect delisted/removed SKUs
        for old_url, old_title in prev_map.items():
            if old_url not in curr_urls:
                removed.append(old_url)
                self.db._conn.execute(
                    "UPDATE catalog_items SET is_active = 0, last_seen_at = ? WHERE workspace_id = ? AND catalog_url = ? AND item_url = ?",
                    (now, workspace_id, catalog_url, old_url),
                )
                ev = ChangeEvent(
                    workspace_id=workspace_id,
                    source_url=old_url,
                    site_domain=domain,
                    product_title=old_title or old_url,
                    event_type=ChangeEventType.PRODUCT_REMOVED,
                    field_name="catalog_listing",
                    old_value=old_title or old_url,
                    new_value=None,
                    severity=Severity.MEDIUM,
                    business_summary=f"Competitor SKU removed from {domain} catalog: {old_title or old_url}.",
                    confidence=0.88,
                )
                self.db.save_change_event(ev)
                events.append(ev)

        self.db._conn.commit()
        return CatalogDiscoveryOutcome(
            catalog_url=catalog_url,
            total_found=len(items),
            added_items=added,
            removed_urls=removed,
            enrolled_monitor_ids=enrolled,
            events=events,
            next_page_url=next_url,
        )
