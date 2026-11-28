"""Production-grade AsyncIO engine primitives: CircuitBreaker, Single-Flight AsyncRobotsCache, Jitter Retry & Telemetry."""

from __future__ import annotations

import asyncio
import random
import time
from collections import defaultdict
from dataclasses import dataclass, field
from enum import Enum
from typing import Any, Awaitable, Callable, Dict, List, Optional, Tuple
from urllib.parse import urlparse
from urllib.robotparser import RobotFileParser

import httpx

from shelfsignal.worker.compliance import DEFAULT_USER_AGENT, ComplianceCheckResult


class CircuitState(str, Enum):
    CLOSED = "closed"
    OPEN = "open"
    HALF_OPEN = "half_open"


@dataclass
class _DomainCircuit:
    state: CircuitState = CircuitState.CLOSED
    consecutive_failures: int = 0
    opened_until: float = 0.0
    last_reason: str = ""
    trips: int = 0


class DomainCircuitBreaker:
    """Adaptive per-domain circuit breaker preventing wasted sockets or bans on failing/rate-limited hosts."""

    def __init__(
        self,
        failure_threshold: int = 3,
        cooldown_sec: float = 60.0,
    ) -> None:
        self.failure_threshold = failure_threshold
        self.cooldown_sec = cooldown_sec
        self._circuits: Dict[str, _DomainCircuit] = defaultdict(_DomainCircuit)

    def allow_request(self, domain: str, now: Optional[float] = None) -> Tuple[bool, str]:
        ts = now if now is not None else time.monotonic()
        c = self._circuits[domain]
        if c.state == CircuitState.OPEN:
            if ts >= c.opened_until:
                c.state = CircuitState.HALF_OPEN
                return True, "half_open_probe"
            remaining = round(c.opened_until - ts, 1)
            return False, f"circuit_open:{domain}:retry_in_{remaining}s"
        return True, c.state.value

    def record_success(self, domain: str) -> None:
        c = self._circuits[domain]
        c.state = CircuitState.CLOSED
        c.consecutive_failures = 0
        c.opened_until = 0.0
        c.last_reason = ""

    def record_failure(
        self,
        domain: str,
        reason: str,
        immediate_open: bool = False,
        retry_after_sec: Optional[float] = None,
        now: Optional[float] = None,
    ) -> CircuitState:
        ts = now if now is not None else time.monotonic()
        c = self._circuits[domain]
        c.consecutive_failures += 1
        c.last_reason = reason
        if immediate_open or c.consecutive_failures >= self.failure_threshold or c.state == CircuitState.HALF_OPEN:
            c.state = CircuitState.OPEN
            wait = max(self.cooldown_sec, retry_after_sec or 0.0)
            c.opened_until = ts + wait
            c.trips += 1
        return c.state

    def snapshot(self) -> Dict[str, Dict[str, Any]]:
        return {
            d: {
                "state": c.state.value,
                "consecutive_failures": c.consecutive_failures,
                "trips": c.trips,
                "last_reason": c.last_reason,
            }
            for d, c in self._circuits.items()
        }


class AsyncRobotsCache:
    """Single-flight, TTL-cached async RFC 9309 robots.txt evaluator."""

    def __init__(self, user_agent: str = DEFAULT_USER_AGENT, ttl_sec: float = 21600.0) -> None:
        self.user_agent = user_agent
        self.ttl_sec = ttl_sec
        self._cache: Dict[str, Tuple[float, RobotFileParser]] = {}
        self._locks: Dict[str, asyncio.Lock] = {}
        self.remote_fetches: int = 0

    def register_robots_txt(self, origin: str, content: str) -> None:
        rp = RobotFileParser()
        rp.parse(content.splitlines())
        self._cache[origin.rstrip("/")] = (time.monotonic() + self.ttl_sec, rp)

    async def can_fetch(
        self,
        url: str,
        async_get_fn: Optional[Callable[..., Awaitable[Any]]] = None,
        client: Optional[httpx.AsyncClient] = None,
    ) -> ComplianceCheckResult:
        parsed = urlparse(url)
        origin = f"{parsed.scheme}://{parsed.netloc}"
        now = time.monotonic()

        cached = self._cache.get(origin)
        if cached and now < cached[0]:
            rp = cached[1]
        else:
            lock = self._locks.setdefault(origin, asyncio.Lock())
            async with lock:
                cached = self._cache.get(origin)
                if cached and time.monotonic() < cached[0]:
                    rp = cached[1]
                else:
                    rp = RobotFileParser()
                    robots_url = f"{origin}/robots.txt"
                    try:
                        self.remote_fetches += 1
                        if async_get_fn is not None:
                            resp = await async_get_fn(
                                robots_url, headers={"User-Agent": self.user_agent}, timeout=5.0
                            )
                        elif client is not None:
                            resp = await client.get(robots_url, headers={"User-Agent": self.user_agent})
                        else:
                            async with httpx.AsyncClient(timeout=5.0, follow_redirects=True) as tmp_c:
                                resp = await tmp_c.get(robots_url, headers={"User-Agent": self.user_agent})
                        if resp.status_code == 200:
                            rp.parse(resp.text.splitlines())
                        else:
                            rp.parse([])
                    except Exception:
                        rp.parse([])
                    self._cache[origin] = (time.monotonic() + self.ttl_sec, rp)

        allowed = rp.can_fetch(self.user_agent, url)
        delay = rp.crawl_delay(self.user_agent)
        return ComplianceCheckResult(
            allowed=allowed,
            reason="allowed_by_robots_txt" if allowed else "disallowed_by_robots_txt",
            crawl_delay=float(delay) if delay is not None else None,
        )


@dataclass
class EngineMetrics:
    """In-memory engine telemetry with p50/p95 latency and Prometheus exposition."""

    requests_total: int = 0
    requests_success: int = 0
    requests_not_modified: int = 0
    requests_restricted: int = 0
    requests_failed: int = 0
    retries_total: int = 0
    circuit_short_circuits: int = 0
    adapter_fallbacks: int = 0
    adapter_hits: Dict[str, int] = field(default_factory=lambda: defaultdict(int))
    latencies_ms: List[float] = field(default_factory=list)

    def record_latency(self, ms: float) -> None:
        self.latencies_ms.append(round(ms, 2))
        if len(self.latencies_ms) > 2000:
            self.latencies_ms = self.latencies_ms[-1000:]

    def _percentile(self, p: float) -> float:
        if not self.latencies_ms:
            return 0.0
        s = sorted(self.latencies_ms)
        idx = min(len(s) - 1, max(0, int(round((p / 100.0) * (len(s) - 1)))))
        return s[idx]

    def to_dict(self) -> Dict[str, Any]:
        return {
            "requests_total": self.requests_total,
            "requests_success": self.requests_success,
            "requests_not_modified": self.requests_not_modified,
            "requests_restricted": self.requests_restricted,
            "requests_failed": self.requests_failed,
            "retries_total": self.retries_total,
            "circuit_short_circuits": self.circuit_short_circuits,
            "adapter_fallbacks": self.adapter_fallbacks,
            "adapter_hits": dict(self.adapter_hits),
            "latency_p50_ms": self._percentile(50),
            "latency_p95_ms": self._percentile(95),
        }

    def to_prometheus_text(self) -> str:
        lines = [
            "# HELP shelfsignal_requests_total Total fetch requests processed",
            "# TYPE shelfsignal_requests_total counter",
            f"shelfsignal_requests_total {self.requests_total}",
            f"shelfsignal_requests_success_total {self.requests_success}",
            f"shelfsignal_requests_restricted_total {self.requests_restricted}",
            f"shelfsignal_requests_failed_total {self.requests_failed}",
            f"shelfsignal_retries_total {self.retries_total}",
            f"shelfsignal_circuit_short_circuits_total {self.circuit_short_circuits}",
            f"shelfsignal_adapter_fallbacks_total {self.adapter_fallbacks}",
            f"shelfsignal_latency_p50_ms {self._percentile(50)}",
            f"shelfsignal_latency_p95_ms {self._percentile(95)}",
        ]
        return "\n".join(lines) + "\n"


def compute_jitter_backoff(attempt: int, base_sec: float = 0.25, max_sec: float = 4.0) -> float:
    """Compute bounded exponential backoff with decorrelated jitter."""
    exp = min(max_sec, base_sec * (2 ** attempt))
    return round(exp * (0.5 + random.random() * 0.5), 4)
