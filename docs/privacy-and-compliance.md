# Privacy, Data Retention & Compliance Guide

Publicly accessible web pages are still subject to local laws, website terms, database rights, and privacy regulations.

## Built-in Safeguards

- **Public pages only**: Non-public paths (`/login`, `/account`, `/checkout`, `/admin`) and private/loopback hosts are blocked by default.
- **RFC 9309 `robots.txt`**: Checked before fetching; honors `Disallow` and `Crawl-delay`.
- **Hard-stop on access controls**: HTTP `401`, `403`, `429`, `451`, and CAPTCHA pages immediately halt collection and mark the run `restricted`.
- **No personal data collection**: Only commercial product catalog attributes are extracted.
- **Deletion & Portability**: Delete any monitor and its compressed snapshots via `DELETE /api/monitors/{monitor_id}`, or export full workspace data via `GET /api/workspaces/{workspace_id}/export.json`.

Before commercial SaaS launch, consult qualified legal counsel in your target jurisdictions to review Terms of Service, Privacy Policy, and Data Processing Agreements.
