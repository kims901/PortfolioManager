"""Post-deploy checks: the site loads, /api/health returns 200, and a protected route needs a login."""

from __future__ import annotations

import sys
import time

import httpx


def check(site: str) -> list[str]:
    problems = []
    with httpx.Client(timeout=20, follow_redirects=True) as http:
        r = http.get(f"{site}/")
        if r.status_code != 200 or 'id="root"' not in r.text:
            problems.append(f"site: expected the app page, got {r.status_code}")
        r = http.get(f"{site}/home")
        if r.status_code != 200 or 'id="root"' not in r.text:
            problems.append(f"/home route: expected the app page, got {r.status_code}")
        r = http.get(f"{site}/api/health")
        if r.status_code != 200 or r.json().get("status") != "ok":
            problems.append(f"/api/health: expected 200 ok, got {r.status_code}")
        r = http.get(f"{site}/api/portfolio")
        if r.status_code != 401:
            problems.append(f"/api/portfolio without login: expected 401, got {r.status_code}")
        elif "<html" in r.text.lower():
            problems.append("/api/portfolio returned HTML instead of the API's JSON error")
    return problems


def main() -> int:
    site = sys.argv[1].rstrip("/")
    problems: list[str] = []
    for attempt in range(10):  # a new CloudFront distribution can take a few minutes
        problems = check(site)
        if not problems:
            print(f"Smoke tests passed for {site}")
            return 0
        print(f"attempt {attempt + 1}: {problems}")
        time.sleep(30)
    for p in problems:
        print(f"::error title=smoke test::{p}")
    return 1


if __name__ == "__main__":
    sys.exit(main())
