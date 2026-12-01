"""Smart alert rule engine with deduplication, cooldown, Email, Webhook (HMAC), Slack, and Telegram formatting."""

from __future__ import annotations

import hashlib
import hmac
import json
import smtplib
from dataclasses import dataclass, field
from datetime import datetime, timedelta, timezone
from email.message import EmailMessage
from typing import Any, Dict, List, Optional

import httpx

from shelfsignal.schema.models import AlertRule, ChangeEvent, ChangeEventType, new_id, utc_now_iso


@dataclass
class AlertDeliveryRecord:
    delivery_id: str = field(default_factory=lambda: new_id("dlv"))
    alert_id: str = ""
    event_id: str = ""
    channel: str = "email"
    target: str = ""
    status: str = "queued"
    payload_preview: str = ""
    error_message: Optional[str] = None
    sent_at: str = field(default_factory=utc_now_iso)


def format_alert_message(event: ChangeEvent) -> str:
    """Format a structured, evidence-backed business alert message."""
    lines = [
        f"[ShelfSignal] {event.event_type.value.replace('_', ' ').title()}",
        f"Product: {event.product_title or event.source_url}",
        f"{'Seller' if event.event_type == ChangeEventType.MAP_VIOLATION else 'Competitor'}: {event.site_domain}",
        f"Field: {event.field_name}",
        f"Old Value: {event.old_value}",
        f"New Value: {event.new_value}",
    ]
    if event.delta_percent is not None:
        lines.append(f"Change: {event.delta_percent:+.1f}%")
    lines.extend(
        [
            f"Summary: {event.business_summary}",
            f"Collected At: {event.detected_at}",
            f"Evidence URL: {event.source_url}",
        ]
    )
    if event.before_snapshot_id or event.after_snapshot_id:
        lines.append(
            f"Snapshots: before={event.before_snapshot_id or 'none'} / after={event.after_snapshot_id or 'none'}"
        )
    return "\n".join(lines)


def sign_webhook_payload(payload_bytes: bytes, secret: str) -> str:
    """Compute HMAC-SHA256 signature for webhook payload verification."""
    return "sha256=" + hmac.new(secret.encode("utf-8"), payload_bytes, hashlib.sha256).hexdigest()


class AlertEngine:
    """Evaluates alert rules against ChangeEvents with deduplication and cooldown windows."""

    def __init__(self, smtp_config: Optional[Dict[str, Any]] = None) -> None:
        self.smtp_config = smtp_config or {}
        # Maps (alert_id, monitor_or_url, event_type) -> last_sent_datetime
        self._cooldown_cache: Dict[tuple[str, str, str], datetime] = {}

    def should_trigger(self, rule: AlertRule, event: ChangeEvent, now: Optional[datetime] = None) -> bool:
        """Check whether an event satisfies rule thresholds and is outside cooldown."""
        if not rule.enabled:
            return False
        if rule.monitor_id and event.monitor_id and rule.monitor_id != event.monitor_id:
            return False

        matched = False
        et = event.event_type
        if et == ChangeEventType.PRICE_DROP:
            if event.delta_percent is not None and abs(event.delta_percent) >= rule.price_drop_percent_threshold:
                matched = True
        elif et == ChangeEventType.PRICE_INCREASE:
            if event.delta_percent is not None and abs(event.delta_percent) >= rule.price_increase_percent_threshold:
                matched = True
        elif et == ChangeEventType.STOCK_OUT and rule.alert_on_stock_out:
            matched = True
        elif et == ChangeEventType.RESTOCKED and rule.alert_on_restock:
            matched = True
        elif et == ChangeEventType.PRODUCT_ADDED and rule.alert_on_new_product:
            matched = True
        elif et == ChangeEventType.PROMOTION_CHANGE and rule.alert_on_promotion_change:
            matched = True
        elif et == ChangeEventType.LAYOUT_CHANGED and rule.alert_on_layout_change:
            matched = True
        elif et == ChangeEventType.MAP_VIOLATION and getattr(rule, "alert_on_map_violation", True):
            matched = True
        elif et == ChangeEventType.CURRENCY_CHANGE:
            matched = True

        if not matched:
            return False

        # Cooldown / deduplication check
        ts = now or datetime.now(timezone.utc)
        dedup_key = (rule.alert_id, event.monitor_id or event.source_url, et.value)
        last_sent = self._cooldown_cache.get(dedup_key)
        if last_sent is not None and (ts - last_sent) < timedelta(minutes=rule.cooldown_minutes):
            return False

        self._cooldown_cache[dedup_key] = ts
        return True

    def dispatch(
        self,
        rule: AlertRule,
        event: ChangeEvent,
        dry_run: bool = True,
    ) -> List[AlertDeliveryRecord]:
        """Deliver alert across configured channels (dry_run=True logs payloads without network calls)."""
        records: List[AlertDeliveryRecord] = []
        message_text = format_alert_message(event)

        for channel in rule.channels:
            ch = channel.lower()
            if ch == "email":
                recipients = rule.email_recipients or ["alerts@local.shelfsignal"]
                target = ", ".join(recipients)
                if dry_run or not self.smtp_config.get("host"):
                    records.append(
                        AlertDeliveryRecord(
                            alert_id=rule.alert_id,
                            event_id=event.event_id,
                            channel="email",
                            target=target,
                            status="simulated" if dry_run else "queued_no_smtp",
                            payload_preview=message_text,
                        )
                    )
                else:
                    try:
                        msg = EmailMessage()
                        msg["Subject"] = f"[ShelfSignal] {event.event_type.value}: {event.product_title or event.site_domain}"
                        msg["From"] = self.smtp_config.get("from_addr", "noreply@shelfsignal.local")
                        msg["To"] = target
                        msg.set_content(message_text)
                        with smtplib.SMTP(self.smtp_config["host"], int(self.smtp_config.get("port", 587)), timeout=10) as s:
                            if self.smtp_config.get("starttls", True):
                                s.starttls()
                            if self.smtp_config.get("username"):
                                s.login(self.smtp_config["username"], self.smtp_config.get("password", ""))
                            s.send_message(msg)
                        records.append(
                            AlertDeliveryRecord(
                                alert_id=rule.alert_id,
                                event_id=event.event_id,
                                channel="email",
                                target=target,
                                status="sent",
                                payload_preview=message_text,
                            )
                        )
                    except Exception as exc:
                        records.append(
                            AlertDeliveryRecord(
                                alert_id=rule.alert_id,
                                event_id=event.event_id,
                                channel="email",
                                target=target,
                                status="failed",
                                payload_preview=message_text,
                                error_message=str(exc),
                            )
                        )
            elif ch in {"webhook", "slack", "telegram"}:
                payload = self._build_channel_payload(ch, event, message_text)
                payload_bytes = json.dumps(payload, ensure_ascii=False).encode("utf-8")
                target = rule.webhook_url or f"{ch}://unconfigured"
                if dry_run or not rule.webhook_url:
                    records.append(
                        AlertDeliveryRecord(
                            alert_id=rule.alert_id,
                            event_id=event.event_id,
                            channel=ch,
                            target=target,
                            status="simulated" if dry_run else "skipped_no_url",
                            payload_preview=payload_bytes.decode("utf-8"),
                        )
                    )
                else:
                    headers = {"Content-Type": "application/json"}
                    if rule.webhook_secret:
                        headers["X-ShelfSignal-Signature"] = sign_webhook_payload(payload_bytes, rule.webhook_secret)
                    try:
                        resp = httpx.post(rule.webhook_url, content=payload_bytes, headers=headers, timeout=10.0)
                        status = "sent" if resp.status_code < 300 else f"failed_http_{resp.status_code}"
                        records.append(
                            AlertDeliveryRecord(
                                alert_id=rule.alert_id,
                                event_id=event.event_id,
                                channel=ch,
                                target=target,
                                status=status,
                                payload_preview=payload_bytes.decode("utf-8"),
                            )
                        )
                    except Exception as exc:
                        records.append(
                            AlertDeliveryRecord(
                                alert_id=rule.alert_id,
                                event_id=event.event_id,
                                channel=ch,
                                target=target,
                                status="failed",
                                payload_preview=payload_bytes.decode("utf-8"),
                                error_message=str(exc),
                            )
                        )
        return records

    @staticmethod
    def _build_channel_payload(channel: str, event: ChangeEvent, text: str) -> Dict[str, Any]:
        if channel == "slack":
            return {
                "text": text,
                "blocks": [
                    {"type": "header", "text": {"type": "plain_text", "text": f"ShelfSignal: {event.event_type.value}"}},
                    {"type": "section", "text": {"type": "mrkdwn", "text": f"*{event.product_title or event.source_url}*\n{event.business_summary}\n<{event.source_url}|View Source Page>"}},
                ],
            }
        if channel == "telegram":
            return {"text": text, "disable_web_page_preview": False}
        return {"event": json.loads(event.json()), "formatted_message": text}
