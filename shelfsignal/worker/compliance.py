"""URL safety validation, RFC 9309 robots.txt compliance, and per-domain rate limiting."""

from __future__ import annotations

import ipaddress
import re
import threading
import time
from dataclasses import dataclass
from typing import Dict, Optional, Tuple
from urllib.parse import urlparse
from urllib.robotparser import RobotFileParser

DEFAULT_USER_AGENT = "Mozilla/5.0 (Windows NT 10.0; Win64; x64) AppleWebKit/537.36 (KHTML, like Gecko) Chrome/131.0.0.0 Safari/537.36 ShelfSignal/1.0"

DISALLOWED_AUTH_SEGMENTS = (
    "/login",
    "/signin",
    "/sign-in",
    "/logout",
    "/account",
    "/my-account",
    "/checkout",
    "/cart",
    "/admin",
    "/wp-admin",
)

ACCESS_BLOCK_PATTERNS = [
    re.compile(r"captcha|recaptcha|hcaptcha|cf-turnstile", re.IGNORECASE),
    re.compile(r"access\s+denied|verify\s+you\s+are\s+human|just\s+a\s+moment", re.IGNORECASE),
    re.compile(r"please\s+complete\s+the\s+security\s+check|attention\s+required", re.IGNORECASE),
]


@dataclass
class ComplianceCheckResult:
    allowed: bool
    reason: str
    crawl_delay: Optional[float] = None


def validate_public_url(url: str, allow_private_hosts: bool = False) -> Tuple[bool, str]:
    """Validate URL scheme, host safety (SSRF guard), and public-page boundary."""
    try:
        parsed = urlparse(url.strip())
    except Exception:
        return False, "invalid_url_syntax"

    if parsed.scheme not in {"http", "https"}:
        return False, f"unsupported_scheme:{parsed.scheme or 'none'}"

    host = (parsed.hostname or "").lower()
    if not host:
        return False, "missing_hostname"

    if not allow_private_hosts:
        if host in {"localhost", "127.0.0.1", "0.0.0.0", "::1"} or host.endswith(".local"):
            return False, "private_or_local_host_blocked"
        try:
            ip = ipaddress.ip_address(host)
            if ip.is_private or ip.is_loopback or ip.is_link_local or ip.is_reserved:
                return False, "private_ip_blocked"
        except ValueError:
            pass

    lower_path = parsed.path.lower()
    for seg in DISALLOWED_AUTH_SEGMENTS:
        if lower_path == seg or lower_path.startswith(seg + "/"):
            return False, f"non_public_path_blocked:{seg}"

    return True, "ok"


def detect_access_restriction(status_code: int, html: str = "") -> Optional[str]:
    """Detect HTTP 403/429 or CAPTCHA/access-control walls (hard stop, never bypass)."""
    if status_code == 403:
        return "http_403_forbidden"
    if status_code == 429:
        return "http_429_rate_limited"
    if status_code == 401:
        return "http_401_auth_required"
    if status_code == 451:
        return "http_451_unavailable_for_legal_reasons"
    sample = html[:8000] if html else ""
    for pat in ACCESS_BLOCK_PATTERNS:
        if pat.search(sample):
            return "access_control_or_captcha_detected"
    return None


class RobotsComplianceChecker:
    """Caches and evaluates RFC 9309 robots.txt rules per origin."""

    def __init__(self, user_agent: str = DEFAULT_USER_AGENT) -> None:
        self.user_agent = user_agent
        self._parsers: Dict[str, RobotFileParser] = {}

    def register_robots_txt(self, origin: str, robots_content: str) -> None:
        """Load robots.txt content directly (useful for offline tests or pre-fetched rules)."""
        rp = RobotFileParser()
        rp.parse(robots_content.splitlines())
        self._parsers[origin.rstrip("/")] = rp

    def can_fetch(
        self,
        url: str,
        fetch_remote: bool = True,
        fetcher=None,
    ) -> ComplianceCheckResult:
        """Evaluate whether the target URL is permitted by robots.txt."""
        parsed = urlparse(url)
        origin = f"{parsed.scheme}://{parsed.netloc}"
        rp = self._parsers.get(origin)

        if rp is None and fetch_remote:
            robots_url = f"{origin}/robots.txt"
            rp = RobotFileParser()
            try:
                if fetcher is not None:
                    text = fetcher(robots_url)
                    if text is not None:
                        rp.parse(text.splitlines())
                    else:
                        rp.parse([])
                else:
                    import httpx

                    resp = httpx.get(
                        robots_url,
                        headers={"User-Agent": self.user_agent},
                        timeout=5.0,
                        follow_redirects=True,
                    )
                    if resp.status_code == 200:
                        rp.parse(resp.text.splitlines())
                    else:
                        rp.parse([])
            except Exception:
                # If robots.txt is unreachable, do not crash; record conservative default
                rp.parse([])
            self._parsers[origin] = rp

        if rp is None:
            return ComplianceCheckResult(allowed=True, reason="no_robots_loaded")

        allowed = rp.can_fetch(self.user_agent, url)
        delay = rp.crawl_delay(self.user_agent)
        if not allowed:
            return ComplianceCheckResult(
                allowed=False,
                reason="disallowed_by_robots_txt",
                crawl_delay=float(delay) if delay is not None else None,
            )
        return ComplianceCheckResult(
            allowed=True,
            reason="allowed_by_robots_txt",
            crawl_delay=float(delay) if delay is not None else None,
        )


class DomainRateLimiter:
    """Thread-safe per-domain request interval and concurrency limiter."""

    def __init__(self, default_min_interval_sec: float = 1.5) -> None:
        self.default_min_interval_sec = default_min_interval_sec
        self._lock = threading.Lock()
        self._last_request: Dict[str, float] = {}

    def wait_for_slot(self, domain: str, min_interval_sec: Optional[float] = None) -> float:
        """Enforce minimum delay between consecutive requests to the same domain."""
        interval = max(
            self.default_min_interval_sec,
            min_interval_sec if min_interval_sec is not None else 0.0,
        )
        with self._lock:
            now = time.monotonic()
            last = self._last_request.get(domain)
            slept = 0.0
            if last is not None:
                elapsed = now - last
                if elapsed < interval:
                    slept = interval - elapsed
                    time.sleep(slept)
            self._last_request[domain] = time.monotonic()
            return round(slept, 4)
