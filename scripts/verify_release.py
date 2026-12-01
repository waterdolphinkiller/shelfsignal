#!/usr/bin/env python3
"""One-command release verification gate for ShelfSignal.

Checks:
1. Version consistency across pyproject.toml, shelfsignal/__init__.py, README.md, and site/index.html
2. All site/ HTML pages: canonical, og:image, valid JSON-LD, 0 broken relative links, sitemap.xml, Content-Signal
3. Dashboard HTML integrity: zero window.prompt, escHtml present, all getElementById() targets exist
4. Full Python unittest suite
"""
import json
import re
import subprocess
import sys
import xml.etree.ElementTree as ET
from pathlib import Path

ROOT = Path(__file__).resolve().parent.parent
SITE = ROOT / "site"


def main() -> None:
    # 1. Version consistency
    pp = (ROOT / "pyproject.toml").read_text(encoding="utf-8")
    ver = re.search(r'^version = "([^"]+)"', pp, re.M).group(1)
    init_ver = re.search(r'^__version__ = "([^"]+)"', (ROOT / "shelfsignal/__init__.py").read_text(encoding="utf-8"), re.M).group(1)
    assert ver == init_ver, f"Version mismatch: pyproject={ver} vs __init__={init_ver}"
    assert f"v{ver}" in (ROOT / "README.md").read_text(encoding="utf-8"), f"README.md missing v{ver}"
    assert f'"softwareVersion": "{ver}"' in (SITE / "index.html").read_text(encoding="utf-8"), f"site/index.html missing {ver}"
    print(f"[OK] Version unified across repo: v{ver}")

    # 2. Static site GEO/SEO/AEO integrity
    # Search-engine ownership files (e.g. google<token>.html) are one-line tokens, not pages.
    html_files = sorted(
        f for f in SITE.rglob("*.html") if not re.fullmatch(r"google[0-9a-f]+\.html", f.name)
    )
    jsonld_count = 0
    broken_links = []
    for f in html_files:
        txt = f.read_text(encoding="utf-8")
        assert len(re.findall(r'<link rel="canonical" href="([^"]+)"', txt)) == 1, f"Canonical issue in {f}"
        assert 'property="og:image"' in txt, f"Missing og:image in {f}"
        for m in re.finditer(r'<script type="application/ld\+json">(.*?)</script>', txt, re.S):
            json.loads(m.group(1))
            jsonld_count += 1
        for m in re.finditer(r'(?:href|src)="([^"]+)"', txt):
            link = m.group(1)
            if link.startswith(("http://", "https://", "#", "mailto:", "javascript:")):
                continue
            target = (f.parent / link.split("#")[0].split("?")[0]).resolve()
            if not target.exists():
                broken_links.append(f"{f} -> {link}")
    assert not broken_links, f"Broken relative links: {broken_links}"
    robots = (SITE / "robots.txt").read_text(encoding="utf-8")
    assert "Content-Signal:" in robots, "Missing Content-Signal in robots.txt"
    urls = ET.parse(SITE / "sitemap.xml").getroot().findall("{http://www.sitemaps.org/schemas/sitemap/0.9}url")
    assert len(urls) == len(html_files), f"Sitemap count {len(urls)} != HTML pages {len(html_files)}"
    assert (SITE / "assets" / "og-card.png").exists(), "Missing og-card.png"
    print(f"[OK] site/ verified: {len(html_files)} pages, {jsonld_count} JSON-LD blocks, 0 broken links, Content-Signal active")

    # 3. Dashboard HTML integrity
    dash = (ROOT / "shelfsignal/api/dashboard.html").read_text(encoding="utf-8")
    assert "window.prompt" not in dash, "window.prompt found in dashboard.html"
    assert "function escHtml(" in dash, "escHtml missing in dashboard.html"
    defined_ids = set(re.findall(r'id="([^"]+)"', dash))
    queried_ids = set(re.findall(r"getElementById\(['\"]([^'\"]+)['\"]\)", dash))
    missing_ids = sorted(queried_ids - defined_ids)
    assert not missing_ids, f"Missing DOM IDs in dashboard.html: {missing_ids}"
    print(f"[OK] dashboard.html verified: {len(defined_ids)} DOM IDs, XSS guard & non-blocking inline views active")

    # 4. Run full Python unit & integration test suite
    res = subprocess.run([sys.executable, "-m", "unittest", "discover", "-s", "tests", "-p", "test_*.py"], cwd=ROOT)
    assert res.returncode == 0, "Unit test suite failed!"
    print("[OK] Full unit & integration test suite passed!")


if __name__ == "__main__":
    main()
