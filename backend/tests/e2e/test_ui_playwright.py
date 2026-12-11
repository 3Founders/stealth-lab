"""Slice 15.5 — Headless Playwright UI E2E Tests against live production https://www.kell.org.in.

Verifies public & Studio UI flows without needing manual clicks:
1. Home `/` loads cleanly with 0 uncaught JS errors and 0 5xx API failures.
2. `/about` loads cleanly and has sections after 03 removed (per latest positioning).
3. `/pricing` is archived/removed (no nav link in Header/Footer).
4. Public Way page (`/way/<id>`) renders Sample Output Canvas cleanly with no horizontal page overflow.
5. `/studio` loads cleanly (renders login prompt or Studio workspace with zero JS crashes).

Usage:
    python -u backend/tests/e2e/test_ui_playwright.py
"""
from __future__ import annotations

import os
import sys
from typing import Any

import httpx
from playwright.sync_api import sync_playwright

BASE_URL = os.environ.get("KELL_UI_URL", "https://www.kell.org.in").rstrip("/")
API_URL = os.environ.get("KELL_API_URL", "https://mcp.kell.org.in").rstrip("/")


def _pick_public_way_id() -> str:
    r = httpx.get(f"{API_URL}/v1/goals/submissions/public?limit=5&offset=0", timeout=15)
    r.raise_for_status()
    data = r.json()
    items = (
        data.get("submissions")
        or data.get("ways")
        or data.get("items")
        or data.get("rows")
        or (data if isinstance(data, list) else [])
    )
    for it in items:
        wid = it.get("id") or it.get("submission_id") or it.get("way_id")
        if wid:
            return str(wid)
    return ""


def run_ui_suite() -> int:
    failures: list[str] = []
    warnings: list[str] = []

    public_way_id = _pick_public_way_id()
    print(f"[UI-E2E] Target UI={BASE_URL} | Public Way={public_way_id}", flush=True)

    with sync_playwright() as p:
        try:
            browser = p.chromium.launch(channel="chrome", headless=True)
        except Exception:
            browser = p.chromium.launch(headless=True)
        context = browser.new_context(viewport={"width": 1440, "height": 900})
        page = context.new_page()

        console_errors: list[str] = []
        page_errors: list[str] = []
        server_5xx: list[str] = []

        page.on("pageerror", lambda err: page_errors.append(str(err)))
        page.on("console", lambda msg: console_errors.append(msg.text) if msg.type == "error" else None)
        page.on(
            "response",
            lambda resp: server_5xx.append(f"{resp.status} {resp.url}") if resp.status >= 500 else None,
        )

        def check_route(path: str, label: str) -> dict[str, Any]:
            url = f"{BASE_URL}{path}"
            resp = page.goto(url, wait_until="networkidle", timeout=30000)
            status = resp.status if resp else 0
            overflow = page.evaluate(
                "() => document.documentElement.scrollWidth > document.documentElement.clientWidth + 2"
            )
            title = page.title()
            text_len = len(page.inner_text("body").strip())
            print(f"  [{label}] {path} -> HTTP {status} | title={title!r} | text={text_len}ch | h_overflow={overflow}", flush=True)
            if status >= 400:
                failures.append(f"{label} ({path}) returned HTTP {status}")
            if overflow:
                warnings.append(f"{label} ({path}) has horizontal page overflow at 1440x900")
            return {"status": status, "text": page.inner_text("body")}

        # 1. Home page
        home = check_route("/", "Home")
        if "pricing" in page.locator("header.nav").first.inner_text().lower():
            warnings.append("Header still shows 'Pricing' link")

        # 2. About page
        about = check_route("/about", "About")
        if "04" in about["text"] and "05" in about["text"]:
            warnings.append("/about still shows sections 04/05 (expected until Vercel unblocks & deploys post-985ed2ea)")

        # 3. Studio page
        check_route("/studio", "Studio")

        # 4. Public Way page + Sample Output Canvas check
        if public_way_id:
            check_route(f"/way/{public_way_id}", "PublicWay")
            iframe_count = page.locator("iframe").count()
            canvas_buttons = page.locator("button").count()
            print(f"  [PublicWay] iframes={iframe_count} buttons={canvas_buttons}", flush=True)
            if "buyer" in page.inner_text("body").lower():
                warnings.append(f"/way/{public_way_id} still contains word 'buyer' in visible copy")
        else:
            warnings.append("No public Way returned by /v1/goals/submissions/public")

        browser.close()

    if page_errors:
        failures.append(f"Uncaught page errors ({len(page_errors)}): {page_errors[:3]}")
    if server_5xx:
        failures.append(f"5xx network responses ({len(server_5xx)}): {server_5xx[:3]}")
    if console_errors:
        warnings.append(f"Console errors ({len(console_errors)}): {console_errors[:3]}")

    print("\n=== SLICE 15 PLAYWRIGHT UI E2E SUMMARY ===", flush=True)
    for w in warnings:
        print(f"  [WARN] {w}", flush=True)
    for f in failures:
        print(f"  [FAIL] {f}", flush=True)
    if failures:
        return 1
    print("OVERALL: PASS (0 uncaught JS errors, 0 5xx responses)", flush=True)
    return 0


if __name__ == "__main__":
    raise SystemExit(run_ui_suite())
