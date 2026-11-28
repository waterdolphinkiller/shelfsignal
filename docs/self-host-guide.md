# Self-Host Deployment Guide

## Option 1: Docker Compose (Recommended)

```bash
docker compose up -d --build
```

The API and editorial Web Dashboard will be available at `http://localhost:8000` (OpenAPI docs at `http://localhost:8000/docs`).

## Option 2: Local Python Virtual Environment

```bash
python3 -m venv .venv
source .venv/bin/activate
pip install -e .
shelfsignal serve --host 0.0.0.0 --port 8000 --db ./shelfsignal.db
```

## Optional Playwright JS Fallback

Install Playwright only if you monitor JavaScript-rendered storefronts where static HTML lacks pricing fields:

```bash
pip install -e ".[browser]"
playwright install chromium
```

Browser renders are metered separately (`browser_render` usage metric) so teams can control infrastructure costs.
