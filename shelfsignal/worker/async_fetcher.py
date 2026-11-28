"""v0.3.0 AsyncIO HTTP-first fetcher: CircuitBreaker, Single-Flight AsyncRobotsCache, Jitter Retry & Telemetry."""

from __future__ import annotations

import asyncio
import hashlib
import time
from typing import Any, Awaitable, Callable, Dict, List, Optional, Tuple
from urllib.parse import urlparse

import httpx

from shelfsignal.adapters.registry import AdapterRegistry
from shelfsignal.parser.extractor import detect_js_spa_shell
from shelfsignal.parser.validator import validate_observation
from shelfsignal.schema.models import ParserSelectorRule, ProductObservation, TaskRunStatus, utc_now_iso
from shelfsignal.worker.async_engine import (
    AsyncRobotsCache,
    DomainCircuitBreaker,
    EngineMetrics,
    compute_jitter_backoff,
)
from shelfsignal.worker.compliance import (
    DEFAULT_USER_AGENT,
    detect_access_restriction,
    validate_public_url,
)
from shelfsignal.worker.fetcher import FetchResult

TRANSIENT_HTTP_STATUSES = {500, 502, 503, 504}


class AsyncDomainRateLimiter:
    """Non-blocking per-domain interval limiter and concurrency semaphore for AsyncIO."""

    def __init__(self, default_min_interval_sec: float = 0.5, max_per_domain_concurrency: int = 2) -> None:
        self.default_min_interval_sec = default_min_interval_sec
        self.max_per_domain_concurrency = max_per_domain_concurrency
        self._locks: Dict[str, asyncio.Lock] = {}
        self._semaphores: Dict[str, asyncio.Semaphore] = {}
        self._last_request: Dict[str, float] = {}

    def _get_lock(self, domain: str) -> asyncio.Lock:
        if domain not in self._locks:
            self._locks[domain] = asyncio.Lock()
        return self._locks[domain]

    def semaphore(self, domain: str) -> asyncio.Semaphore:
        if domain not in self._semaphores:
            self._semaphores[domain] = asyncio.Semaphore(self.max_per_domain_concurrency)
        return self._semaphores[domain]

    async def wait_for_slot(self, domain: str, min_interval_sec: Optional[float] = None) -> float:
        interval = max(
            self.default_min_interval_sec,
            min_interval_sec if min_interval_sec is not None else 0.0,
        )
        lock = self._get_lock(domain)
        async with lock:
            now = time.monotonic()
            last = self._last_request.get(domain)
            slept = 0.0
            if last is not None:
                elapsed = now - last
                if elapsed < interval:
                    slept = interval - elapsed
                    await asyncio.sleep(slept)
            self._last_request[domain] = time.monotonic()
            return round(slept, 4)


class AsyncPlaywrightPool:
    """Persistent Playwright browser pool reusing contexts and blocking heavy media/font assets."""

    def __init__(self, max_contexts: int = 3) -> None:
        self.max_contexts = max_contexts
        self._playwright = None
        self._browser = None
        self._sem = asyncio.Semaphore(max_contexts)

    def is_available(self) -> bool:
        try:
            import playwright.async_api  # noqa: F401
            return True
        except Exception:
            return False

    async def start(self) -> None:
        if self._browser is not None:
            return
        from playwright.async_api import async_playwright

        self._playwright = await async_playwright().start()
        self._browser = await self._playwright.chromium.launch(headless=True)

    async def close(self) -> None:
        if self._browser is not None:
            await self._browser.close()
            self._browser = None
        if self._playwright is not None:
            await self._playwright.stop()
            self._playwright = None

    async def render(self, url: str, timeout_ms: int = 15000, user_agent: str = DEFAULT_USER_AGENT) -> Tuple[int, str]:
        await self.start()
        async with self._sem:
            context = await self._browser.new_context(user_agent=user_agent)
            page = await context.new_page()
            await page.route(
                "**/*",
                lambda route: route.abort()
                if route.request.resource_type in {"image", "media", "font", "stylesheet"}
                else route.continue_(),
            )
            try:
                resp = await page.goto(url, wait_until="domcontentloaded", timeout=timeout_ms)
                status = resp.status if resp else 200
                html = await page.content()
                return status, html
            finally:
                await context.close()


class AsyncHttpFirstFetcher:
    """v0.3.0 production AsyncIO fetcher with circuit breaker, single-flight robots, jitter retry & metrics."""

    def __init__(
        self,
        user_agent: str = DEFAULT_USER_AGENT,
        timeout_sec: float = 15.0,
        max_connections: int = 50,
        max_retries: int = 2,
        retry_base_sec: float = 0.05,
        rate_limiter: Optional[AsyncDomainRateLimiter] = None,
        robots_cache: Optional[AsyncRobotsCache] = None,
        circuit_breaker: Optional[DomainCircuitBreaker] = None,
        metrics: Optional[EngineMetrics] = None,
        adapters: Optional[AdapterRegistry] = None,
        browser_pool: Optional[AsyncPlaywrightPool] = None,
        allow_private_hosts: bool = False,
        respect_robots: bool = True,
        async_get_fn: Optional[Callable[..., Awaitable[Any]]] = None,
    ) -> None:
        self.user_agent = user_agent
        self.timeout_sec = timeout_sec
        self.max_connections = max_connections
        self.max_retries = max_retries
        self.retry_base_sec = retry_base_sec
        self.rate_limiter = rate_limiter or AsyncDomainRateLimiter()
        self.robots_cache = robots_cache or AsyncRobotsCache(user_agent=user_agent)
        self.circuit_breaker = circuit_breaker or DomainCircuitBreaker()
        self.metrics = metrics or EngineMetrics()
        self.adapters = adapters or AdapterRegistry()
        self.browser_pool = browser_pool or AsyncPlaywrightPool()
        self.allow_private_hosts = allow_private_hosts
        self.respect_robots = respect_robots
        self._async_get_fn = async_get_fn
        self._client: Optional[httpx.AsyncClient] = None

    async def __aenter__(self) -> "AsyncHttpFirstFetcher":
        if self._async_get_fn is None and self._client is None:
            limits = httpx.Limits(max_connections=self.max_connections, max_keepalive_connections=20)
            self._client = httpx.AsyncClient(
                timeout=self.timeout_sec,
                limits=limits,
                follow_redirects=True,
            )
        return self

    async def __aexit__(self, exc_type, exc, tb) -> None:
        if self._client is not None:
            await self._client.aclose()
            self._client = None
        await self.browser_pool.close()

    async def fetch_html(
        self,
        url: str,
        etag: Optional[str] = None,
        last_modified: Optional[str] = None,
    ) -> FetchResult:
        t0 = time.perf_counter()
        now = utc_now_iso()
        self.metrics.requests_total += 1

        ok, reason = validate_public_url(url, allow_private_hosts=self.allow_private_hosts)
        if not ok:
            self.metrics.requests_restricted += 1
            return FetchResult(url=url, status_code=0, run_status=TaskRunStatus.RESTRICTED, error_reason=reason, fetched_at=now)

        domain = (urlparse(url).hostname or "").lower()

        # 1. Per-domain circuit breaker check
        cb_allowed, cb_reason = self.circuit_breaker.allow_request(domain)
        if not cb_allowed:
            self.metrics.circuit_short_circuits += 1
            self.metrics.requests_restricted += 1
            return FetchResult(
                url=url,
                status_code=0,
                run_status=TaskRunStatus.RESTRICTED,
                error_reason=cb_reason,
                fetched_at=now,
            )

        # 2. Single-flight async robots.txt compliance check
        crawl_delay: Optional[float] = None
        if self.respect_robots:
            robots_res = await self.robots_cache.can_fetch(
                url, async_get_fn=self._async_get_fn, client=self._client
            )
            if not robots_res.allowed:
                self.metrics.requests_restricted += 1
                return FetchResult(
                    url=url,
                    status_code=0,
                    run_status=TaskRunStatus.RESTRICTED,
                    error_reason=robots_res.reason,
                    fetched_at=now,
                )
            crawl_delay = robots_res.crawl_delay

        headers = {
            "User-Agent": self.user_agent,
            "Accept": "text/html,application/xhtml+xml,application/xml;q=0.9,*/*;q=0.8",
            "Accept-Language": "en-US,en;q=0.9,zh-CN;q=0.7",
        }
        if etag:
            headers["If-None-Match"] = etag
        if last_modified:
            headers["If-Modified-Since"] = last_modified

        # Invoke fault-isolated pre_fetch() lifecycle hooks on domain-matching adapters
        for adapter in getattr(self.adapters, "_adapters", []):
            if adapter.supported_domains and any(domain == d or domain.endswith("." + d) for d in adapter.supported_domains):
                try:
                    headers = adapter.pre_fetch(url, dict(headers))
                except Exception as exc:
                    self.adapters.plugin_errors.append({"adapter": adapter.name, "stage": "pre_fetch", "error": str(exc)})

        # 3. Bounded per-domain concurrency + transient-only jittered exponential backoff
        resp = None
        last_exc: Optional[Exception] = None
        async with self.rate_limiter.semaphore(domain):
            for attempt in range(self.max_retries + 1):
                await self.rate_limiter.wait_for_slot(domain, min_interval_sec=crawl_delay)
                try:
                    if self._async_get_fn is not None:
                        resp = await self._async_get_fn(url, headers=headers, timeout=self.timeout_sec)
                    else:
                        if self._client is None:
                            self._client = httpx.AsyncClient(timeout=self.timeout_sec, follow_redirects=True)
                        resp = await self._client.get(url, headers=headers)
                    last_exc = None
                except Exception as exc:
                    last_exc = exc
                    if attempt < self.max_retries:
                        self.metrics.retries_total += 1
                        await asyncio.sleep(compute_jitter_backoff(attempt, base_sec=self.retry_base_sec))
                        continue
                    break

                # Retry ONLY transient 5xx responses; NEVER retry 401/403/429/CAPTCHA
                if resp.status_code in TRANSIENT_HTTP_STATUSES and attempt < self.max_retries:
                    self.metrics.retries_total += 1
                    await asyncio.sleep(compute_jitter_backoff(attempt, base_sec=self.retry_base_sec))
                    continue
                break

        self.metrics.record_latency((time.perf_counter() - t0) * 1000.0)

        if last_exc is not None or resp is None:
            err_name = f"network_error:{type(last_exc).__name__}" if last_exc else "network_error:no_response"
            self.circuit_breaker.record_failure(domain, err_name)
            self.metrics.requests_failed += 1
            return FetchResult(
                url=url,
                status_code=0,
                run_status=TaskRunStatus.FAILED,
                error_reason=err_name,
                fetched_at=now,
            )

        if resp.status_code == 304:
            self.circuit_breaker.record_success(domain)
            self.metrics.requests_not_modified += 1
            self.metrics.requests_success += 1
            return FetchResult(
                url=url,
                status_code=304,
                etag=resp.headers.get("ETag") or etag,
                last_modified=resp.headers.get("Last-Modified") or last_modified,
                not_modified=True,
                run_status=TaskRunStatus.SUCCESS,
                fetched_at=now,
            )

        html = resp.text
        restriction = detect_access_restriction(resp.status_code, html)
        if restriction:
            retry_after = None
            raw_ra = resp.headers.get("Retry-After") if hasattr(resp, "headers") else None
            if raw_ra and str(raw_ra).isdigit():
                retry_after = float(raw_ra)
            self.circuit_breaker.record_failure(
                domain,
                restriction,
                immediate_open=(resp.status_code in {403, 429}),
                retry_after_sec=retry_after,
            )
            self.metrics.requests_restricted += 1
            return FetchResult(
                url=url,
                status_code=resp.status_code,
                html=html,
                content_hash=hashlib.sha256(html.encode("utf-8", errors="ignore")).hexdigest(),
                run_status=TaskRunStatus.RESTRICTED,
                error_reason=restriction,
                fetched_at=now,
            )

        if resp.status_code >= 400:
            self.circuit_breaker.record_failure(domain, f"http_{resp.status_code}")
            self.metrics.requests_failed += 1
            return FetchResult(
                url=url,
                status_code=resp.status_code,
                html=html,
                run_status=TaskRunStatus.FAILED,
                error_reason=f"http_{resp.status_code}",
                fetched_at=now,
            )

        self.circuit_breaker.record_success(domain)
        self.metrics.requests_success += 1
        return FetchResult(
            url=url,
            status_code=resp.status_code,
            html=html,
            etag=resp.headers.get("ETag"),
            last_modified=resp.headers.get("Last-Modified"),
            content_hash=hashlib.sha256(html.encode("utf-8", errors="ignore")).hexdigest(),
            used_browser_render=False,
            run_status=TaskRunStatus.SUCCESS,
            fetched_at=now,
        )

    async def fetch_and_extract(
        self,
        url: str,
        selector_rule: Optional[ParserSelectorRule] = None,
        previous: Optional[ProductObservation] = None,
        etag: Optional[str] = None,
        last_modified: Optional[str] = None,
        allow_browser_fallback: bool = True,
    ) -> Tuple[FetchResult, Optional[ProductObservation]]:
        res = await self.fetch_html(url, etag=etag, last_modified=last_modified)
        if res.not_modified:
            return res, previous
        if res.run_status in {TaskRunStatus.RESTRICTED, TaskRunStatus.FAILED}:
            return res, None

        err_before = len(self.adapters.plugin_errors)
        obs = self.adapters.parse(url, res.html, selector_rule=selector_rule)
        if len(self.adapters.plugin_errors) > err_before:
            self.metrics.adapter_fallbacks += 1
        self.metrics.adapter_hits[obs.parser_version] += 1

        if allow_browser_fallback and detect_js_spa_shell(res.html, obs):
            if self.browser_pool.is_available():
                try:
                    b_status, b_html = await self.browser_pool.render(url, user_agent=self.user_agent)
                    restriction = detect_access_restriction(b_status, b_html)
                    if restriction:
                        res.run_status = TaskRunStatus.RESTRICTED
                        res.error_reason = restriction
                        return res, None
                    res.html = b_html
                    res.status_code = b_status
                    res.used_browser_render = True
                    res.content_hash = hashlib.sha256(b_html.encode("utf-8", errors="ignore")).hexdigest()
                    obs = self.adapters.parse(url, b_html, selector_rule=selector_rule)
                except Exception as exc:
                    res.error_reason = f"browser_fallback_failed:{type(exc).__name__}"
            else:
                res.error_reason = "js_spa_detected_playwright_not_installed"

        validate_observation(obs, previous=previous)
        res.run_status = obs.status
        return res, obs

    async def fetch_batch(
        self,
        urls: List[str],
        max_concurrency: int = 16,
    ) -> List[Tuple[FetchResult, Optional[ProductObservation]]]:
        sem = asyncio.Semaphore(max_concurrency)

        async def _one(u: str) -> Tuple[FetchResult, Optional[ProductObservation]]:
            async with sem:
                return await self.fetch_and_extract(u)

        return list(await asyncio.gather(*(_one(u) for u in urls)))
