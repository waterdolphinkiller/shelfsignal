#!/usr/bin/env python3
"""Record a real 1280x720 WebGL showcase MP4 + README GIF of ShelfSignal's v1.9.3
Three.js 3D homepage using your local Playwright Chromium installation.

Choreography (~15s):
  1. Opening shot of 150 GPU-instanced spiders absorbing live typography into the brass folder
  2. Smooth 360-degree mouse drag orbit around the Central Brass Archive Vault
  3. Right-panel fleet spotlight (DOM Probes -> All Fleets)
  4. Click "Dispatch Burst Sweep" to surge swarm & live throughput (1,300+ pages/sec)
  5. Smooth scroll down to the Interactive Margin Decision Desk

Usage (Windows PowerShell single-line):
  $env:PYTHONPATH="."; python scripts/record_demo.py
"""
from __future__ import annotations

import argparse
import functools
import http.server
import shutil
import socketserver
import subprocess
import sys
import tempfile
import threading
import time
from pathlib import Path

ROOT = Path(__file__).resolve().parent.parent
SITE_DIR = ROOT / "site"
DEFAULT_OUT_DIR = ROOT / "docs" / "media"


class _QuietHandler(http.server.SimpleHTTPRequestHandler):
    def log_message(self, format: str, *args) -> None:  # noqa: A002
        return


def _start_local_server(directory: Path) -> tuple[socketserver.TCPServer, int]:
    handler = functools.partial(_QuietHandler, directory=str(directory))
    httpd = socketserver.TCPServer(("127.0.0.1", 0), handler)
    port = httpd.server_address[1]
    thread = threading.Thread(target=httpd.serve_forever, daemon=True)
    thread.start()
    return httpd, port


def _smooth_drag(page, x0: float, y0: float, x1: float, y1: float, steps: int = 45, delay_ms: int = 24) -> None:
    page.mouse.move(x0, y0)
    page.mouse.down()
    for i in range(1, steps + 1):
        t = i / steps
        # Ease-in-out cubic
        e = 4 * t * t * t if t < 0.5 else 1 - ((-2 * t + 2) ** 3) / 2
        page.mouse.move(x0 + (x1 - x0) * e, y0 + (y1 - y0) * e)
        page.wait_for_timeout(delay_ms)
    page.mouse.up()


def record_webgl_demo(out_dir: Path, width: int = 1280, height: int = 720, headless: bool = True) -> None:
    try:
        from playwright.sync_api import sync_playwright
    except ImportError:
        print("Playwright is not installed. Run: pip install playwright && playwright install chromium")
        sys.exit(1)

    out_dir.mkdir(parents=True, exist_ok=True)
    httpd, port = _start_local_server(SITE_DIR)
    url = f"http://127.0.0.1:{port}/index.html"
    print(f"[1/3] Serving site/ locally at {url}")

    with tempfile.TemporaryDirectory() as tmp_dir:
        raw_webm: Path | None = None
        try:
            with sync_playwright() as p:
                browser = p.chromium.launch(
                    headless=headless,
                    args=[
                        "--use-gl=angle",
                        "--enable-webgl",
                        "--ignore-gpu-blocklist",
                    ],
                )
                context = browser.new_context(
                    viewport={"width": width, "height": height},
                    record_video_dir=tmp_dir,
                    record_video_size={"width": width, "height": height},
                )
                page = context.new_page()
                print("[2/3] Recording live Three.js WebGL choreography (~15s)...")
                page.goto(url, wait_until="networkidle", timeout=30000)
                page.wait_for_selector("#spiderCanvas.ready", timeout=15000)
                page.wait_for_timeout(2400)

                # Smooth 360-degree horizontal drag around the Central Brass Archive Vault
                _smooth_drag(page, width * 0.72, height * 0.54, width * 0.44, height * 0.50, steps=45, delay_ms=26)
                page.wait_for_timeout(700)

                # Switch right-panel fleet spotlight: DOM Probes -> All Fleets
                dom_btn = page.locator('.fp-mini[data-fleet="typeA"]')
                if dom_btn.count():
                    dom_btn.first.click()
                    page.wait_for_timeout(1600)
                all_btn = page.locator('.fp-mini[data-fleet="all"]')
                if all_btn.count():
                    all_btn.first.click()
                    page.wait_for_timeout(600)

                # Click Dispatch Burst Sweep to trigger swarm acceleration & throughput spike
                burst_btn = page.locator(".burst-btn")
                if burst_btn.count():
                    burst_btn.first.click()
                    page.wait_for_timeout(2800)

                # Smoothly scroll down to Section 2: Interactive Margin Decision Desk
                page.evaluate("document.getElementById('desk').scrollIntoView({ behavior: 'smooth' })")
                page.wait_for_timeout(1800)

                # Toggle Landed Price tab inside the Decision Desk
                landed_tab = page.locator(".desk-tab").nth(1)
                if landed_tab.count():
                    landed_tab.click()
                    page.wait_for_timeout(1600)

                video = page.video
                context.close()
                browser.close()
                if video:
                    raw_webm = Path(video.path())
        finally:
            httpd.shutdown()

        if not raw_webm or not raw_webm.exists():
            print("Recording failed: no WebM file produced.")
            sys.exit(1)

        mp4_path = out_dir / "shelfsignal-demo.mp4"
        gif_path = out_dir / "shelfsignal-demo.gif"
        ffmpeg = shutil.which("ffmpeg")

        if ffmpeg:
            print("[3/3] Transcoding WebM -> MP4 (H.264) & 2-pass palette GIF...")
            subprocess.run(
                [
                    ffmpeg, "-y", "-i", str(raw_webm),
                    "-c:v", "libx264", "-preset", "medium", "-crf", "19",
                    "-pix_fmt", "yuv420p", "-movflags", "+faststart",
                    str(mp4_path),
                ],
                check=True,
                stdout=subprocess.DEVNULL,
                stderr=subprocess.DEVNULL,
            )
            pal = Path(tmp_dir) / "palette.png"
            vf = "fps=15,scale=800:-1:flags=lanczos"
            subprocess.run(
                [ffmpeg, "-y", "-i", str(mp4_path), "-vf", f"{vf},palettegen=stats_mode=diff", str(pal)],
                check=True,
                stdout=subprocess.DEVNULL,
                stderr=subprocess.DEVNULL,
            )
            subprocess.run(
                [ffmpeg, "-y", "-i", str(mp4_path), "-i", str(pal), "-lavfi", f"{vf}[x];[x][1:v]paletteuse=dither=bayer:bayer_scale=3", str(gif_path)],
                check=True,
                stdout=subprocess.DEVNULL,
                stderr=subprocess.DEVNULL,
            )
            print(f"Done!\n  MP4: {mp4_path} ({mp4_path.stat().st_size:,} bytes)\n  GIF: {gif_path} ({gif_path.stat().st_size:,} bytes)")
        else:
            webm_out = out_dir / "shelfsignal-demo.webm"
            shutil.copy2(raw_webm, webm_out)
            print(f"Saved raw WebM to {webm_out} (install ffmpeg via `winget install Gyan.FFmpeg` to auto-export MP4 + GIF).")


def main() -> None:
    parser = argparse.ArgumentParser(description="Record live 3D WebGL MP4 + GIF demo of ShelfSignal site/index.html.")
    parser.add_argument("--out-dir", default=str(DEFAULT_OUT_DIR), help="Output directory for MP4 and GIF")
    parser.add_argument("--width", type=int, default=1280, help="Viewport width")
    parser.add_argument("--height", type=int, default=720, help="Viewport height")
    parser.add_argument("--headed", action="store_true", help="Show Chromium window while recording")
    args = parser.parse_args()
    record_webgl_demo(Path(args.out_dir), width=args.width, height=args.height, headless=not args.headed)


if __name__ == "__main__":
    main()
