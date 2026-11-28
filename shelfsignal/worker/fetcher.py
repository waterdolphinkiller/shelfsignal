"""HTTP-first fetcher with ETag/Last-Modified caching and optional Playwright JS fallback."""

from __future__ import annotations

import gzip
import hashlib
from dataclasses import dataclass
from pathlib import Path
from typing import Callable, Optional
from urllib.parse import urlparse

import httpx

from shelfsignal.parser.extractor import detect_js_spa_shell, extract_product
from shelfsignal.parser.validator import validate_observation
from shelfsignal.schema.models import ParserSelectorRule, ProductObservation, TaskRunStatus, utc_now_iso
from shelfsignal.worker.compliance import (
    DEFAULT_USER_AGENT,
    DomainRateLimiter,
    RobotsComplianceChecker,
    detect_access_restriction,
    validate_public_url,
)


@dataclass
class FetchResult:
    url: str
    status_code: int
    html: str = ""
    etag: Optional[str] = None
    last_modified: Optional[str] = None
    content_hash: Optional[str] = None
    not_modified: bool = False
    used_browser_render: bool = False
    run_status: TaskRunStatus = TaskRunStatus.SUCCESS
    error_reason: Optional[str] = None
    fetched_at: str = ""


class OptionalPlaywrightRenderer:
    """Optional Playwright browser fallback (invoked only when HTTP misses critical fields)."""

    def is_available(self) -> bool:
        try:
            import playwright.sync_api  # noqa: F401
            return True
        except Exception:
            return False

    def render(self, url: str, timeout_ms: int = 15000, user_agent: str = DEFAULT_USER_AGENT) -> Tuple[int, str]:
        from playwright.sync_api import sync_playwright

        with sync_playwright() as p:
            browser = p.chromium.launch(headless=True)
            context = browser.new_context(user_agent=user_agent)
            page = context.new_page()
            page.route(
                "**/*",
                lambda route: route.abort()
                if route.request.resource_type in {"image", "media", "font"}
                else route.continue_(),
            )
            resp = page.goto(url, wait_until="domcontentloaded", timeout=max(timeout_ms, 25000))
            page.wait_for_timeout(1500)
            status = resp.status if resp else 200
            html = page.content()
            browser.close()
            return status, html


class HttpFirstFetcher:
    """Executes compliant HTTP-first collection with conditional caching and optional JS fallback."""

    def __init__(
        self,
        user_agent: str = DEFAULT_USER_AGENT,
        timeout_sec: float = 15.0,
        rate_limiter: Optional[DomainRateLimiter] = None,
        robots_checker: Optional[RobotsComplianceChecker] = None,
        browser_renderer: Optional[OptionalPlaywrightRenderer] = None,
        allow_private_hosts: bool = False,
        respect_robots: bool = True,
        http_get_fn: Optional[Callable[..., httpx.Response]] = None,
    ) -> None:
        self.user_agent = user_agent
        self.timeout_sec = timeout_sec
        self.rate_limiter = rate_limiter or DomainRateLimiter(default_min_interval_sec=0.5)
        self.robots_checker = robots_checker or RobotsComplianceChecker(user_agent=user_agent)
        self.browser_renderer = browser_renderer or OptionalPlaywrightRenderer()
        self.allow_private_hosts = allow_private_hosts
        self.respect_robots = respect_robots
        self._http_get_fn = http_get_fn

    def fetch_html(
        self,
        url: str,
        etag: Optional[str] = None,
        last_modified: Optional[str] = None,
        allow_browser_fallback: bool = False,
    ) -> FetchResult:
        now = utc_now_iso()

        # Support local HTML fixture files via file:// only when explicitly reading a local path
        if url.startswith("local://") or Path(url).exists():
            local_path = Path(url.replace("local://", ""))
            html = local_path.read_text(encoding="utf-8")
            content_hash = hashlib.sha256(html.encode("utf-8")).hexdigest()
            restriction = detect_access_restriction(200, html)
            if restriction:
                return FetchResult(
                    url=url,
                    status_code=403,
                    html=html,
                    content_hash=content_hash,
                    run_status=TaskRunStatus.RESTRICTED,
                    error_reason=restriction,
                    fetched_at=now,
                )
            return FetchResult(
                url=url,
                status_code=200,
                html=html,
                content_hash=content_hash,
                run_status=TaskRunStatus.SUCCESS,
                fetched_at=now,
            )

        ok, reason = validate_public_url(url, allow_private_hosts=self.allow_private_hosts)
        if not ok:
            return FetchResult(
                url=url,
                status_code=0,
                run_status=TaskRunStatus.RESTRICTED,
                error_reason=reason,
                fetched_at=now,
            )

        crawl_delay: Optional[float] = None
        if self.respect_robots:
            robots_res = self.robots_checker.can_fetch(url, fetch_remote=self._http_get_fn is None)
            if not robots_res.allowed:
                return FetchResult(
                    url=url,
                    status_code=0,
                    run_status=TaskRunStatus.RESTRICTED,
                    error_reason=robots_res.reason,
                    fetched_at=now,
                )
            crawl_delay = robots_res.crawl_delay

        domain = (urlparse(url).hostname or "").lower()
        self.rate_limiter.wait_for_slot(domain, min_interval_sec=crawl_delay)

        headers = {
            "User-Agent": self.user_agent,
            "Accept": "text/html,application/xhtml+xml,application/xml;q=0.9,*/*;q=0.8",
            "Accept-Language": "en-US,en;q=0.9,zh-CN;q=0.7",
        }
        if etag:
            headers["If-None-Match"] = etag
        if last_modified:
            headers["If-Modified-Since"] = last_modified

        try:
            if self._http_get_fn is not None:
                resp = self._http_get_fn(url, headers=headers, timeout=self.timeout_sec)
            else:
                resp = httpx.get(url, headers=headers, timeout=self.timeout_sec, follow_redirects=True)
        except Exception as exc:
            return FetchResult(
                url=url,
                status_code=0,
                run_status=TaskRunStatus.FAILED,
                error_reason=f"network_error:{type(exc).__name__}",
                fetched_at=now,
            )

        if resp.status_code == 304:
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
            return FetchResult(
                url=url,
                status_code=resp.status_code,
                html=html,
                run_status=TaskRunStatus.FAILED,
                error_reason=f"http_{resp.status_code}",
                fetched_at=now,
            )

        content_hash = hashlib.sha256(html.encode("utf-8", errors="ignore")).hexdigest()
        return FetchResult(
            url=url,
            status_code=resp.status_code,
            html=html,
            etag=resp.headers.get("ETag"),
            last_modified=resp.headers.get("Last-Modified"),
            content_hash=content_hash,
            used_browser_render=False,
            run_status=TaskRunStatus.SUCCESS,
            fetched_at=now,
        )

    def fetch_and_extract(
        self,
        url: str,
        selector_rule: Optional[ParserSelectorRule] = None,
        previous: Optional[ProductObservation] = None,
        etag: Optional[str] = None,
        last_modified: Optional[str] = None,
        allow_browser_fallback: bool = True,
        force_browser: bool = False,
    ) -> tuple[FetchResult, Optional[ProductObservation]]:
        """Full HTTP-first collect + parse + optional Playwright JS fallback + validate."""
        if force_browser:
            now = utc_now_iso()
            ok, reason = validate_public_url(url, allow_private_hosts=self.allow_private_hosts)
            if not ok:
                return FetchResult(
                    url=url,
                    status_code=0,
                    run_status=TaskRunStatus.RESTRICTED,
                    used_browser_render=True,
                    error_reason=reason,
                    fetched_at=now,
                ), None
            crawl_delay: Optional[float] = None
            if self.respect_robots:
                robots_res = self.robots_checker.can_fetch(url, fetch_remote=self._http_get_fn is None)
                if not robots_res.allowed:
                    return FetchResult(
                        url=url,
                        status_code=0,
                        run_status=TaskRunStatus.RESTRICTED,
                        used_browser_render=True,
                        error_reason=robots_res.reason,
                        fetched_at=now,
                    ), None
                crawl_delay = robots_res.crawl_delay
            domain = (urlparse(url).hostname or "").lower()
            self.rate_limiter.wait_for_slot(domain, min_interval_sec=crawl_delay)
            if not self.browser_renderer.is_available():
                return FetchResult(
                    url=url,
                    status_code=0,
                    run_status=TaskRunStatus.FAILED,
                    used_browser_render=True,
                    error_reason="playwright_not_installed: run `pip install playwright && playwright install chromium`",
                    fetched_at=now,
                ), None
            try:
                b_status, b_html = self.browser_renderer.render(url, user_agent=self.user_agent)
                restriction = detect_access_restriction(b_status, b_html)
                if restriction:
                    return FetchResult(
                        url=url,
                        status_code=b_status,
                        run_status=TaskRunStatus.RESTRICTED,
                        used_browser_render=True,
                        error_reason=restriction,
                        fetched_at=now,
                    ), None
                res = FetchResult(
                    url=url,
                    status_code=b_status,
                    html=b_html,
                    content_hash=hashlib.sha256(b_html.encode("utf-8", errors="ignore")).hexdigest(),
                    run_status=TaskRunStatus.SUCCESS,
                    used_browser_render=True,
                    fetched_at=now,
                )
                obs = extract_product(b_html, url, selector_rule=selector_rule)
                validate_observation(obs, previous=previous)
                res.run_status = obs.status
                return res, obs
            except Exception as exc:
                return FetchResult(
                    url=url,
                    status_code=0,
                    run_status=TaskRunStatus.FAILED,
                    used_browser_render=True,
                    error_reason=f"browser_render_failed:{type(exc).__name__}",
                    fetched_at=now,
                ), None

        res = self.fetch_html(
            url,
            etag=etag,
            last_modified=last_modified,
            allow_browser_fallback=allow_browser_fallback,
        )
        if res.not_modified:
            return res, previous
        # If a public Shopify storefront rate-limits HTML, check its official public `.json` product feed
        if res.run_status in {TaskRunStatus.RESTRICTED, TaskRunStatus.FAILED} and '/products/' in url and not url.endswith('.json'):
            json_url = url.split('?')[0].rstrip('/') + '.json'
            j_res = self.fetch_html(json_url)
            if j_res.run_status == TaskRunStatus.SUCCESS and j_res.html:
                try:
                    import json as _json
                    from shelfsignal.adapters.builtins import parse_shopify_product_json
                    j_obs = parse_shopify_product_json(url, _json.loads(j_res.html))
                    if j_obs is not None:
                        validate_observation(j_obs, previous=previous)
                        j_res.run_status = j_obs.status
                        return j_res, j_obs
                except Exception:
                    pass
        if res.run_status in {TaskRunStatus.RESTRICTED, TaskRunStatus.FAILED}:
            return res, None

        obs = extract_product(res.html, url, selector_rule=selector_rule)

        # Only trigger browser render if critical fields are missing and SPA shell detected
        if allow_browser_fallback and detect_js_spa_shell(res.html, obs):
            if self.browser_renderer.is_available():
                try:
                    b_status, b_html = self.browser_renderer.render(url, user_agent=self.user_agent)
                    restriction = detect_access_restriction(b_status, b_html)
                    if restriction:
                        res.run_status = TaskRunStatus.RESTRICTED
                        res.error_reason = restriction
                        return res, None
                    res.html = b_html
                    res.status_code = b_status
                    res.used_browser_render = True
                    res.content_hash = hashlib.sha256(b_html.encode("utf-8", errors="ignore")).hexdigest()
                    obs = extract_product(b_html, url, selector_rule=selector_rule)
                except Exception as exc:
                    res.error_reason = f"browser_fallback_failed:{type(exc).__name__}"
            else:
                res.error_reason = "js_spa_detected_playwright_not_installed"

        validate_observation(obs, previous=previous)
        res.run_status = obs.status
        return res, obs


def save_compressed_snapshot(snapshot_dir: Path, snapshot_id: str, html: str) -> str:
    """Save gzip-compressed HTML evidence snapshot to local/S3-style directory."""
    snapshot_dir.mkdir(parents=True, exist_ok=True)
    out_path = snapshot_dir / f"{snapshot_id}.html.gz"
    out_path.write_bytes(gzip.compress(html.encode("utf-8", errors="ignore")))
    return str(out_path)


def read_compressed_snapshot(path: str) -> str:
    """Read a gzip-compressed HTML evidence snapshot."""
    return gzip.decompress(Path(path).read_bytes()).decode("utf-8", errors="ignore")
