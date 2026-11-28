"""Self-hosted ShelfSignal Worker orchestrator: collect -> snapshot -> parse -> detect -> alert -> record usage."""

from __future__ import annotations

from dataclasses import dataclass, field
from pathlib import Path
from typing import Any, Dict, List, Optional

from shelfsignal.alerts.engine import AlertDeliveryRecord, AlertEngine
from shelfsignal.detector.engine import detect_changes
from shelfsignal.matcher.engine import match_products
from shelfsignal.schema.models import (
    AvailabilityStatus,
    ChangeEvent,
    ProductObservation,
    TaskRunStatus,
    new_id,
)
from shelfsignal.storage.database import ShelfSignalDB
from shelfsignal.worker.fetcher import HttpFirstFetcher, save_compressed_snapshot


@dataclass
class MonitorRunOutcome:
    monitor_id: str
    url: str
    run_status: TaskRunStatus
    snapshot_id: Optional[str] = None
    observation: Optional[ProductObservation] = None
    events: List[ChangeEvent] = field(default_factory=list)
    deliveries: List[AlertDeliveryRecord] = field(default_factory=list)
    error_reason: Optional[str] = None
    not_modified: bool = False


class ShelfSignalWorker:
    """Executes single-monitor or workspace-wide collection pipelines cleanly and compliantly."""

    def __init__(
        self,
        db: ShelfSignalDB,
        fetcher: Optional[HttpFirstFetcher] = None,
        alert_engine: Optional[AlertEngine] = None,
        snapshot_dir: str | Path = ".shelfsignal_snapshots",
        dry_run_alerts: bool = True,
        require_consecutive_oos: int = 1,
    ) -> None:
        self.db = db
        self.fetcher = fetcher or HttpFirstFetcher()
        self.alert_engine = alert_engine or AlertEngine()
        self.snapshot_dir = Path(snapshot_dir)
        self.dry_run_alerts = dry_run_alerts
        self.require_consecutive_oos = require_consecutive_oos

    def run_monitor(self, monitor_id: str, use_browser: bool = False) -> MonitorRunOutcome:
        mon = self.db.get_monitor(monitor_id)
        if not mon:
            raise ValueError(f"Monitor not found: {monitor_id}")

        ws_id = mon["workspace_id"]
        ws = self.db.get_workspace(ws_id)
        org_id = ws["organization_id"] if ws else "org_default"

        previous_obs, previous_snapshot_id = self.db.get_latest_valid_observation(monitor_id)
        active_rule = self.db.get_active_parser(mon["site_domain"])

        fetch_res, obs = self.fetcher.fetch_and_extract(
            url=mon["url"],
            selector_rule=active_rule,
            previous=previous_obs,
            etag=mon.get("last_etag"),
            last_modified=mon.get("last_modified"),
            force_browser=use_browser,
        )

        # Conditional cache hit (304 Not Modified)
        if fetch_res.not_modified:
            self.db.update_monitor_state(
                monitor_id,
                etag=fetch_res.etag,
                last_modified=fetch_res.last_modified,
                consecutive_failures=0,
                consecutive_oos=mon.get("consecutive_oos", 0),
            )
            return MonitorRunOutcome(
                monitor_id=monitor_id,
                url=mon["url"],
                run_status=TaskRunStatus.SUCCESS,
                observation=previous_obs,
                not_modified=True,
            )

        # Save compressed snapshot evidence
        snap_id_preview = new_id("snp")
        storage_path = None
        if fetch_res.html:
            storage_path = save_compressed_snapshot(self.snapshot_dir, snap_id_preview, fetch_res.html)

        snapshot_id = self.db.save_snapshot(
            workspace_id=ws_id,
            monitor_id=monitor_id,
            source_url=mon["url"],
            status_code=fetch_res.status_code,
            content_hash=fetch_res.content_hash,
            storage_path=storage_path,
            used_browser_render=fetch_res.used_browser_render,
            run_status=fetch_res.run_status,
            error_reason=fetch_res.error_reason,
        )

        # Track usage metrics (browser renders tracked separately per Section 9.1)
        if fetch_res.used_browser_render:
            self.db.record_usage(org_id, ws_id, "browser_render", 1)

        # Handle restricted or failed fetches without fabricating data
        if obs is None or fetch_res.run_status in {TaskRunStatus.RESTRICTED, TaskRunStatus.FAILED}:
            failures = int(mon.get("consecutive_failures", 0)) + 1
            self.db.update_monitor_state(
                monitor_id,
                consecutive_failures=failures,
                consecutive_oos=int(mon.get("consecutive_oos", 0)),
            )
            events: List[ChangeEvent] = []
            if obs is not None:
                self.db.save_observation(ws_id, monitor_id, obs, snapshot_id=snapshot_id)
                events = detect_changes(
                    previous=previous_obs,
                    current=obs,
                    workspace_id=ws_id,
                    monitor_id=monitor_id,
                    before_snapshot_id=previous_snapshot_id,
                    after_snapshot_id=snapshot_id,
                    consecutive_failure_count=failures,
                )
                for ev in events:
                    self.db.save_change_event(ev)
            return MonitorRunOutcome(
                monitor_id=monitor_id,
                url=mon["url"],
                run_status=fetch_res.run_status,
                snapshot_id=snapshot_id,
                observation=obs,
                events=events,
                error_reason=fetch_res.error_reason,
            )

        # Successful or partial extraction
        self.db.record_usage(org_id, ws_id, "successful_fetch", 1)
        product_id = self.db.upsert_product_for_monitor(
            ws_id, monitor_id, obs, is_own_product=bool(mon["is_own_store"])
        )
        self.db.save_observation(ws_id, monitor_id, obs, product_id=product_id, snapshot_id=snapshot_id)

        oos_count = int(mon.get("consecutive_oos", 0))
        if obs.availability == AvailabilityStatus.OUT_OF_STOCK:
            oos_count += 1
        else:
            oos_count = 0

        self.db.update_monitor_state(
            monitor_id,
            etag=fetch_res.etag,
            last_modified=fetch_res.last_modified,
            consecutive_failures=0,
            consecutive_oos=oos_count,
        )

        events = detect_changes(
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
                        if r.channel == "webhook":
                            self.db.record_usage(org_id, ws_id, "webhook_call", 1)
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

    def run_workspace(self, workspace_id: str) -> List[MonitorRunOutcome]:
        """Run all active monitors in a workspace."""
        outcomes: List[MonitorRunOutcome] = []
        for mon in self.db.list_monitors(workspace_id):
            if mon["status"] == "active":
                outcomes.append(self.run_monitor(mon["id"]))
        return outcomes

    def auto_match_workspace_products(self, workspace_id: str) -> List[Dict[str, Any]]:
        """Run cross-site product matching across latest observations in a workspace."""
        monitors = self.db.list_monitors(workspace_id)
        latest_pairs: List[tuple[str, ProductObservation]] = []
        for m in monitors:
            obs, _ = self.db.get_latest_valid_observation(m["id"])
            if obs is not None:
                latest_pairs.append((m["id"], obs))

        results: List[Dict[str, Any]] = []
        for i in range(len(latest_pairs)):
            for j in range(i + 1, len(latest_pairs)):
                lid, lobs = latest_pairs[i]
                rid, robs = latest_pairs[j]
                if lobs.site_domain == robs.site_domain:
                    continue
                res = match_products(lobs, robs, left_id=lid, right_id=rid)
                self.db.save_product_match(workspace_id, res)
                results.append(res.dict())
        return results
