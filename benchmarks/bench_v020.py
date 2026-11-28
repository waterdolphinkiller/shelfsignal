"""Reproducible v0.2.0 performance benchmark: HTML parsing, AsyncIO vs Sync fetch, and O(N) vs O(N^2) matching."""

from __future__ import annotations

import asyncio
import json
import time
from pathlib import Path
from unittest.mock import MagicMock

from shelfsignal.matcher.blocking import ProductBlockingIndex
from shelfsignal.matcher.engine import match_products
from shelfsignal.parser.dom_backend import HAS_SELECTOLAX
from shelfsignal.parser.extractor import extract_product
from shelfsignal.schema.models import MatchLevel, ProductObservation
from shelfsignal.worker.async_fetcher import AsyncDomainRateLimiter, AsyncHttpFirstFetcher

FIXTURE_HTML = (Path(__file__).resolve().parent.parent / "fixtures" / "en_product_before.html").read_text(
    encoding="utf-8"
)


def bench_html_parsing(iterations: int = 300) -> dict:
    t0 = time.perf_counter()
    for i in range(iterations):
        extract_product(FIXTURE_HTML, f"https://glowmy.example/products/item-{i}")
    elapsed = time.perf_counter() - t0
    return {
        "iterations": iterations,
        "dom_backend": "selectolax" if HAS_SELECTOLAX else "bs4_lxml",
        "elapsed_sec": round(elapsed, 4),
        "pages_per_sec": round(iterations / elapsed, 1),
    }


async def bench_async_vs_sync_fetch(num_urls: int = 40, simulated_latency_sec: float = 0.03) -> dict:
    urls = [f"https://store-{i % 10}.example/products/sku-{i}" for i in range(num_urls)]

    # Sync sequential baseline
    t_sync0 = time.perf_counter()
    for u in urls:
        time.sleep(simulated_latency_sec)
        extract_product(FIXTURE_HTML, u)
    sync_elapsed = time.perf_counter() - t_sync0

    # AsyncIO concurrent batch
    async def fake_async_get(url: str, headers=None, timeout=10.0):
        await asyncio.sleep(simulated_latency_sec)
        resp = MagicMock()
        resp.status_code = 200
        resp.text = FIXTURE_HTML
        resp.headers = {}
        return resp

    limiter = AsyncDomainRateLimiter(default_min_interval_sec=0.0, max_per_domain_concurrency=4)
    fetcher = AsyncHttpFirstFetcher(rate_limiter=limiter, respect_robots=False, async_get_fn=fake_async_get)
    t_async0 = time.perf_counter()
    async with fetcher:
        results = await fetcher.fetch_batch(urls, max_concurrency=20)
    async_elapsed = time.perf_counter() - t_async0

    return {
        "urls": num_urls,
        "simulated_network_latency_ms": int(simulated_latency_sec * 1000),
        "sync_elapsed_sec": round(sync_elapsed, 4),
        "async_elapsed_sec": round(async_elapsed, 4),
        "speedup_x": round(sync_elapsed / max(async_elapsed, 1e-6), 2),
        "succeeded": sum(1 for _, o in results if o is not None),
    }


def bench_blocking_vs_bruteforce_matching(num_skus: int = 600) -> dict:
    brands = [f"Brand{i}" for i in range(30)]
    items = []
    for idx in range(num_skus):
        b = brands[idx % len(brands)]
        size = "500ml" if idx % 2 == 0 else "1000ml"
        domain = f"shop-{idx % 4}.example"
        obs = ProductObservation(
            source_url=f"https://{domain}/p/{idx}",
            site_domain=domain,
            title=f"{b} Ceramide Formula Item{idx // 4} {size}",
            brand=b,
            sku=f"{b.upper()}-{idx // 4}",
            gtin=f"95500000{idx // 4:05d}" if idx % 5 == 0 else None,
            price=39.90 + (idx % 7),
            currency="MYR",
        )
        items.append((f"mon_{idx}", obs))

    # O(N) Blocking Index
    idx_engine = ProductBlockingIndex()
    t_blk0 = time.perf_counter()
    blk_matches, stats = idx_engine.find_matches(items, min_level=MatchLevel.LIKELY, cross_domain_only=True)
    blk_ms = (time.perf_counter() - t_blk0) * 1000.0

    # Sampled brute-force extrapolation on first 150 items to keep benchmark fast
    sample_n = 150
    t_bf0 = time.perf_counter()
    bf_pairs = 0
    for i in range(sample_n):
        for j in range(i + 1, sample_n):
            if items[i][1].site_domain != items[j][1].site_domain:
                match_products(items[i][1], items[j][1])
                bf_pairs += 1
    bf_sample_ms = (time.perf_counter() - t_bf0) * 1000.0
    scale = (stats.brute_force_pairs / max(bf_pairs, 1))
    est_bf_ms = bf_sample_ms * scale

    return {
        "num_skus": num_skus,
        "brute_force_pairs": stats.brute_force_pairs,
        "blocking_evaluated_pairs": stats.evaluated_pairs,
        "pair_reduction_percent": stats.reduction_percent,
        "blocking_elapsed_ms": round(blk_ms, 2),
        "estimated_bruteforce_ms": round(est_bf_ms, 1),
        "matches_found": len(blk_matches),
    }


def main() -> None:
    report = {
        "html_parsing": bench_html_parsing(),
        "async_vs_sync_fetch": asyncio.run(bench_async_vs_sync_fetch()),
        "blocking_vs_bruteforce_matching": bench_blocking_vs_bruteforce_matching(),
    }
    print(json.dumps(report, indent=2))


if __name__ == "__main__":
    main()
