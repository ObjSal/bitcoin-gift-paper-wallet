#!/usr/bin/env python3
"""Run tests/test_bitcoin_crypto.html in Chromium and fail the process on failure.

The HTML suite historically only updated the DOM / console and always left the
browser with exit code 0. This runner is what CI (and local automation) should
use so a red suite fails the job.
"""

from __future__ import annotations

import pathlib
import sys

from playwright.sync_api import sync_playwright


ROOT = pathlib.Path(__file__).resolve().parents[1]
HTML = ROOT / "tests" / "test_bitcoin_crypto.html"


# Guards against checks silently not running. Update when adding or removing one.
EXPECTED_CHECKS = 136


def main() -> int:
    page_errors = []
    with sync_playwright() as p:
        browser = p.chromium.launch(headless=True)
        page = browser.new_page()
        page.on("pageerror", lambda e: page_errors.append(str(e)))
        page.goto(HTML.as_uri(), wait_until="load", timeout=60_000)
        page.wait_for_function("() => window.__TEST_RESULTS__", timeout=180_000)
        results = page.evaluate("() => window.__TEST_RESULTS__")
        browser.close()

    passed, failed = results["passed"], results["failed"]
    print(f"Results: {passed}/{passed + failed} passed, {failed} failed")
    for name, msg in results["errors"]:
        print(f"  FAIL: {name}: {msg}", file=sys.stderr)
    for error in page_errors:
        print(f"  PAGE ERROR: {error}", file=sys.stderr)
    if passed + failed != EXPECTED_CHECKS:
        print(f"ERROR: expected {EXPECTED_CHECKS} checks, got {passed + failed}", file=sys.stderr)
        return 1
    return 1 if failed or page_errors else 0


if __name__ == "__main__":
    sys.exit(main())
