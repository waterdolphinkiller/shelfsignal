"""AsyncIO ShelfSignal Worker integrating AsyncHttpFirstFetcher, AdapterRegistry, SnapshotStore, EventBus & BlockingIndex."""

from __future__ import annotations

import asyncio
from typing import Any, Dict, List, Optional

from shelfsignal.adapters.registry import AdapterRegistry
from shelfsignal.alerts.engine import AlertDeliveryRecord, AlertEngine
from shelfsignal.detector.engine import detect_changes
from shelfsignal.events.bus import EventBus
from shelfsignal.matcher.blocking import BlockingStats, ProductBlockingIndex
from shelfsignal.schema.models import (
    AvailabilityStatus,
    ChangeEvent,
    MatchLevel,
    ProductObservation,
    TaskRunStatus,
    new_id,
)
from shelfsignal.storage.backends import LocalGzipSnapshotStore, SnapshotStore
from shelfsignal.storage.database import ShelfSignalDB
from shelfsignal.worker.async_fetcher import AsyncHttpFirstFetcher
from shelfsignal.worker.runner import MonitorRunOutcome


class AsyncShelfSignalWorker:
    """High-concurrency AsyncIO worker for 2026-2027 production workloads."""

    def __init__(
        self,
        db: ShelfSignalDB,
        fetcher: Optional[AsyncHttpFirstFetcher] = None,
        adapters: Optional[AdapterRegistry] = None,
        snapshot_store: Optional[SnapshotStore] = None,
        event_bus: Optional[EventBus] = None,
        alert_engine: Optional[AlertEngine] = None,
        blocking_index: Optional[ProductBlockingIndex] = None,
        dry_run_alerts: bool = True,
        require_consecutive_oos: int = 1,
    ) -> None:
        self.db = db
        self.fetcher = fetcher or AsyncHttpFirstFetcher()
        self.adapters = adapters or AdapterRegistry()
        self.snapshot_store = snapshot_store or LocalGzipSnapshotStore()
        self.event_bus = event_bus or EventBus()
        self.alert_engine = alert_engine or AlertEngine()
        self.blocking_index = blocking_index or ProductBlockingIndex()
        self.dry_run_alerts = dry_run_alerts
        self.require_consecutive_oos = require_consecutive_oos

    async def run_monitor(self, monitor_id: str) -> MonitorRunOutcome:
        mon = self.db.get_monitor(monitor_id)
        if not mon:
            raise ValueError(f"Monitor not found: {monitor_id}")

        ws_id = mon["workspace_id"]
        ws = self.db.get_workspace(ws_id)
        org_id = ws["organization_id"] if ws else "org_default"

        previous_obs, previous_snapshot_id = self.db.get_latest_valid_observation(monitor_id)
        active_rule = self.db.get_active_parser(mon["site_domain"])

        fetch_res = await self.fetcher.fetch_html(
            url=mon["url"],
            etag=mon.get("last_etag"),
            last_modified=mon.get("last_modified"),
        )

        if fetch_res.not_modified:
            self.db.update_monitor_state(
                monitor_id,
                etag=fetch_res.etag,
                last_modified=fetch_res.last_modified,
                consecutive_failures=0,
                consecutive_oos=int(mon.get("consecutive_oos", 0)),
            )
            return MonitorRunOutcome(
                monitor_id=monitor_id,
                url=mon["url"],
                run_status=TaskRunStatus.SUCCESS,
                observation=previous_obs,
                not_modified=True,
            )

        snap_id_preview = new_id("snp")
        storage_uri = self.snapshot_store.put(snap_id_preview, fetch_res.html) if fetch_res.html else None

        if fetch_res.run_status in {TaskRunStatus.RESTRICTED, TaskRunStatus.FAILED}:
            snapshot_id = self.db.save_snapshot(
                workspace_id=ws_id,
                monitor_id=monitor_id,
                source_url=mon["url"],
                status_code=fetch_res.status_code,
                content_hash=fetch_res.content_hash,
                storage_path=storage_uri,
                used_browser_render=fetch_res.used_browser_render,
                run_status=fetch_res.run_status,
                error_reason=fetch_res.error_reason,
            )
            failures = int(mon.get("consecutive_failures", 0)) + 1
            self.db.update_monitor_state(
                monitor_id,
                consecutive_failures=failures,
                consecutive_oos=int(mon.get("consecutive_oos", 0)),
            )
            await self.event_bus.publish_async(
                "monitor.restricted" if fetch_res.run_status == TaskRunStatus.RESTRICTED else "monitor.failed",
                {"monitor_id": monitor_id, "url": mon["url"], "reason": fetch_res.error_reason},
            )
            return MonitorRunOutcome(
                monitor_id=monitor_id,
                url=mon["url"],
                run_status=fetch_res.run_status,
                snapshot_id=snapshot_id,
                error_reason=fetch_res.error_reason,
            )

        # Parse via pluggable AdapterRegistry (Shopify / WooCommerce / Community / Generic)
        obs = self.adapters.parse(mon["url"], fetch_res.html, selector_rule=active_rule)
        from shelfsignal.parser.validator import validate_observation

        validate_observation(obs, previous=previous_obs)
        fetch_res.run_status = obs.status

        snapshot_id = self.db.save_snapshot(
            workspace_id=ws_id,
            monitor_id=monitor_id,
            source_url=mon["url"],
            status_code=fetch_res.status_code,
            content_hash=fetch_res.content_hash,
            storage_path=storage_uri,
            used_browser_render=fetch_res.used_browser_render,
            run_status=obs.status,
            error_reason=fetch_res.error_reason,
        )

        self.db.record_usage(org_id, ws_id, "successful_fetch", 1)
        if fetch_res.used_browser_render:
            self.db.record_usage(org_id, ws_id, "browser_render", 1)

        product_id = self.db.upsert_product_for_monitor(
            ws_id, monitor_id, obs, is_own_product=bool(mon["is_own_store"])
        )
        self.db.save_observation(ws_id, monitor_id, obs, product_id=product_id, snapshot_id=snapshot_id)

        oos_count = int(mon.get("consecutive_oos", 0)) + 1 if obs.availability == AvailabilityStatus.OUT_OF_STOCK else 0
        self.db.update_monitor_state(
            monitor_id,
            etag=fetch_res.etag,
            last_modified=fetch_res.last_modified,
            consecutive_failures=0,
            consecutive_oos=oos_count,
        )

        events: List[ChangeEvent] = detect_changes(
            previous=previous_obs,
            current=obs,
            workspace_id=ws_id,
            monitor_id=monitor_id,
            product_id=product_id,
            before_snapshot_id=previous_snapshot_id,
            after_snapshot_id=snapshot_id,
            consecutive_out_of_stock_count=oos_count,
            require_consecutive_oos=self.require_consecutive_oos,
        )

        deliveries: List[AlertDeliveryRecord] = []
        rules = self.db.list_alert_rules(ws_id)
        for ev in events:
            self.db.save_change_event(ev)
            await self.event_bus.publish_async(f"change.{ev.event_type.value}", ev)
            for rule in rules:
                if self.alert_engine.should_trigger(rule, ev):
                    recs = self.alert_engine.dispatch(rule, ev, dry_run=self.dry_run_alerts)
                    for r in recs:
                        self.db.save_notification_delivery(
                            delivery_id=r.delivery_id,
                            alert_id=r.alert_id,
                            event_id=r.event_id,
                            channel=r.channel,
                            target=r.target,
                            status=r.status,
                            payload_preview=r.payload_preview,
                            error_message=r.error_message,
                        )
                    deliveries.extend(recs)

        return MonitorRunOutcome(
            monitor_id=monitor_id,
            url=mon["url"],
            run_status=obs.status,
            snapshot_id=snapshot_id,
            observation=obs,
            events=events,
            deliveries=deliveries,
        )

    async def run_workspace(self, workspace_id: str, max_concurrency: int = 16) -> List[MonitorRunOutcome]:
        """Concurrently run all active monitors in a workspace using asyncio.Semaphore."""
        monitors = [m for m in self.db.list_monitors(workspace_id) if m["status"] == "active"]
        sem = asyncio.Semaphore(max_concurrency)

        async def _guarded(mid: str) -> MonitorRunOutcome:
            async with sem:
                return await self.run_monitor(mid)

        async with self.fetcher:
            return list(await asyncio.gather(*(_guarded(m["id"]) for m in monitors)))

    def auto_match_workspace_products(
        self, workspace_id: str, min_level: MatchLevel = MatchLevel.POSSIBLE
    ) -> tuple[List[Dict[str, Any]], BlockingStats]:
        """Run O(N) inverted-index blocking matching across workspace products."""
        monitors = self.db.list_monitors(workspace_id)
        latest_pairs: List[tuple[str, ProductObservation]] = []
        for m in monitors:
            obs, _ = self.db.get_latest_valid_observation(m["id"])
            if obs is not None:
                latest_pairs.append((m["id"], obs))

        matches, stats = self.blocking_index.find_matches(latest_pairs, min_level=min_level, cross_domain_only=True)
        for mres in matches:
            self.db.save_product_match(workspace_id, mres)
        return [mres.dict() for mres in matches], stats
