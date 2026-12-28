#!/usr/bin/env python3
"""Run tests/test_bitcoin_crypto.html in Chromium and fail the process on failure.

The HTML suite historically only updated the DOM / console and always left the
browser with exit code 0. This runner is what CI (and local automation) should
use so a red suite fails the job.
"""

from __future__ import annotations

import pathlib
import re
import sys

from playwright.sync_api import sync_playwright


ROOT = pathlib.Path(__file__).resolve().parents[1]
HTML = ROOT / "tests" / "test_bitcoin_crypto.html"


def main() -> int:
    if not HTML.is_file():
        print(f"ERROR: missing {HTML}", file=sys.stderr)
        return 1

    url = HTML.as_uri()
    with sync_playwright() as p:
        browser = p.chromium.launch(headless=True)
        page = browser.new_page()
        page.goto(url, wait_until="load", timeout=60_000)
        page.wait_for_function(
            """() => {
                const el = document.getElementById('summary');
                return el && /\\d+\\/\\d+ passed/.test(el.textContent || '');
            }""",
            timeout=180_000,
        )
        summary = page.locator("#summary").inner_text().strip()
        results = page.evaluate("() => window.__TEST_RESULTS__ || null")
        browser.close()

    print(summary)
    if results is not None:
        print(
            f"window.__TEST_RESULTS__: passed={results.get('passed')} "
            f"failed={results.get('failed')}"
        )
        if results.get("failed"):
            for name, msg in results.get("errors") or []:
                print(f"  FAIL: {name}: {msg}", file=sys.stderr)
            return 1
        if results.get("passed", 0) < 1:
            print("ERROR: no tests reported as passed", file=sys.stderr)
            return 1
        return 0

    match = re.search(r"(\d+)/(\d+) passed,\s*(\d+) failed", summary)
    if not match:
        print(f"ERROR: could not parse summary: {summary!r}", file=sys.stderr)
        return 1
    passed, total, failed = map(int, match.groups())
    if failed or passed != total or passed < 1:
        print("ERROR: JavaScript crypto suite reported failures", file=sys.stderr)
        return 1
    return 0


if __name__ == "__main__":
    sys.exit(main())
