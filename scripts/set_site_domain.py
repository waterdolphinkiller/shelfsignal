#!/usr/bin/env python3
"""Replace the placeholder GitHub Pages URL & GitHub repo across site/ in one command.

Usage:
  python scripts/set_site_domain.py --base-url "https://<your-user>.github.io/shelfsignal"
  python scripts/set_site_domain.py --base-url "https://shelfsignal.com" --github-repo "https://github.com/<your-user>/shelfsignal"
  python scripts/set_site_domain.py --base-url "https://shelfsignal.com" --dry-run
"""
import argparse
from pathlib import Path

DEFAULT_OLD_BASE = "https://shelfsignal.github.io/shelfsignal"
DEFAULT_OLD_REPO = "https://github.com/shelfsignal/shelfsignal"


def main() -> None:
    parser = argparse.ArgumentParser(description="Update canonical domain & repo URLs across site/.")
    parser.add_argument("--base-url", required=True, help="New public base URL without trailing slash (e.g. https://youruser.github.io/shelfsignal)")
    parser.add_argument("--github-repo", default="", help="Optional GitHub repository URL (e.g. https://github.com/youruser/shelfsignal)")
    parser.add_argument("--old-base", default=DEFAULT_OLD_BASE, help="Current base URL to replace")
    parser.add_argument("--old-repo", default=DEFAULT_OLD_REPO, help="Current GitHub repo URL to replace")
    parser.add_argument("--dry-run", action="store_true", help="Preview changes without modifying files")
    args = parser.parse_args()

    new_base = args.base_url.rstrip("/")
    old_base = args.old_base.rstrip("/")
    new_repo = args.github_repo.rstrip("/") if args.github_repo else ""
    old_repo = args.old_repo.rstrip("/")

    site_dir = Path(__file__).resolve().parent.parent / "site"
    targets = list(site_dir.rglob("*.html")) + [
        site_dir / "robots.txt",
        site_dir / "sitemap.xml",
        site_dir / "llms.txt",
        site_dir / "llms-full.txt",
    ]

    changed = 0
    for p in targets:
        if not p.exists():
            continue
        orig = p.read_text(encoding="utf-8")
        updated = orig.replace(old_base, new_base)
        if new_repo:
            updated = updated.replace(old_repo, new_repo)
        if updated != orig:
            changed += 1
            if args.dry_run:
                print(f"[DRY-RUN] would update {p.relative_to(site_dir.parent)}")
            else:
                p.write_text(updated, encoding="utf-8")
                print(f"Updated {p.relative_to(site_dir.parent)}")

    mode = "Dry-run complete" if args.dry_run else "Done"
    print(f"{mode}: {changed} files matched.")


if __name__ == "__main__":
    main()
