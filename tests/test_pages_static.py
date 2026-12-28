#!/usr/bin/env python3
"""
Static GitHub Pages simulation for the public site.

Serves the repo under /bitcoin-gift-paper-wallet/ (no Python backend), mocks
mempool.space so CI never depends on or broadcasts to the real network, and
checks the main client-side flows plus the live-site security fixes:
  - new bill QR codes put WIF in the URL fragment, not the query string
  - legacy ?wif= bills still populate the form and clear the address bar
  - CSP meta is present and the flows produce no CSP violations / page errors
"""

from __future__ import annotations

import json
import os
import pathlib
import shutil
import socket
import sys
import tempfile
import threading
from http.server import SimpleHTTPRequestHandler, ThreadingHTTPServer
from urllib.parse import parse_qs

from playwright.sync_api import sync_playwright


ROOT = pathlib.Path(__file__).resolve().parents[1]
SUBPATH = "/bitcoin-gift-paper-wallet"
# Deterministic mainnet compressed WIF for privkey=1 (also used in unit tests)
TEST_WIF = "KwDiBf89QgGbjEhKnhXJuH7LrciVrZi3qYjgd9M7rFU73sVHnoWn"
TEST_SEGWIT_ADDR = "bc1qw508d6qejxtdg4y5r3zarvary0c5xw7kv8f3t4"


def find_free_port() -> int:
    with socket.socket(socket.AF_INET, socket.SOCK_STREAM) as s:
        s.bind(("127.0.0.1", 0))
        return s.getsockname()[1]


class QuietHandler(SimpleHTTPRequestHandler):
    def log_message(self, format, *args):  # noqa: A003
        pass


def start_pages_server(port: int) -> tuple[ThreadingHTTPServer, pathlib.Path, threading.Thread]:
    """Serve a temp tree that mirrors GitHub Pages project-site layout."""
    tmp = pathlib.Path(tempfile.mkdtemp(prefix="btc-pages-"))
    link = tmp / "bitcoin-gift-paper-wallet"
    link.symlink_to(ROOT, target_is_directory=True)

    # Ensure directory listings aren't required; index resolves under the subpath.
    os.chdir(tmp)
    httpd = ThreadingHTTPServer(("127.0.0.1", port), QuietHandler)
    thread = threading.Thread(target=httpd.serve_forever, daemon=True)
    thread.start()
    return httpd, tmp, thread


def mock_mempool(page) -> None:
    """Intercept mempool.space so CI never hits the real network."""

    def handle(route):
        method = route.request.method.upper()
        full = route.request.url
        path = full.split("mempool.space", 1)[-1]

        if method == "GET" and path.endswith("/v1/fees/recommended"):
            route.fulfill(
                status=200,
                content_type="application/json",
                body=json.dumps(
                    {
                        "fastestFee": 5,
                        "halfHourFee": 3,
                        "hourFee": 2,
                        "economyFee": 1,
                        "minimumFee": 1,
                    }
                ),
            )
            return

        if method == "GET" and "/address/" in path and path.rstrip("/").endswith("/utxo"):
            route.fulfill(
                status=200,
                content_type="application/json",
                body="[]",
            )
            return

        if method == "POST" and path.rstrip("/").endswith("/tx"):
            # Must never broadcast in this suite — reject if a test tries.
            route.fulfill(
                status=400,
                content_type="text/plain",
                body="broadcast blocked in static CI mock",
            )
            return

        route.fulfill(
            status=404,
            content_type="text/plain",
            body=f"unmocked: {method} {path}",
        )

    page.route("https://mempool.space/**", handle)


def wait_ready(page, base: str) -> None:
    page.goto(f"{base}/", wait_until="domcontentloaded", timeout=30_000)
    page.wait_for_selector("#generateBtn", timeout=15_000)


def test_csp_and_shell(page, base: str, errors: list, csp_violations: list) -> None:
    page.goto(f"{base}/", wait_until="domcontentloaded")
    csp = page.locator('meta[http-equiv="Content-Security-Policy"]').get_attribute("content")
    assert csp and "default-src 'self'" in csp, f"missing/weak CSP on index: {csp!r}"
    referrer = page.locator('meta[name="referrer"]').get_attribute("content")
    assert referrer == "no-referrer", f"bad referrer policy: {referrer!r}"

    page.goto(f"{base}/sweep.html", wait_until="domcontentloaded")
    csp = page.locator('meta[http-equiv="Content-Security-Policy"]').get_attribute("content")
    assert csp and "connect-src 'self' https://mempool.space" in csp

    page.goto(f"{base}/recover.html", wait_until="domcontentloaded")
    assert page.locator('meta[http-equiv="Content-Security-Policy"]').count() == 1

    page.goto(f"{base}/donate.html", wait_until="domcontentloaded")
    assert "bc1qrfagrsfrm8erdsmrku3fgq5yc573zyp2q3uje8" in page.content()

    assert not errors, f"page errors during shell loads: {errors}"
    assert not csp_violations, f"CSP violations during shell loads: {csp_violations}"
    print("PASS  CSP/referrer present on pages; donate address unchanged")


def test_generate_qr_uses_fragment(page, base: str) -> None:
    page.goto(f"{base}/", wait_until="domcontentloaded")
    page.evaluate(
        """() => {
            window.__capturedQR = [];
            const orig = QRGenerator.generateQR.bind(QRGenerator);
            QRGenerator.generateQR = (content, ...rest) => {
                window.__capturedQR.push(content);
                return orig(content, ...rest);
            };
        }"""
    )
    # SegWit bill
    page.click("#optSegwit")
    page.select_option("#networkSelect", "mainnet")
    page.click("#generateBtn")
    page.wait_for_selector("#results.visible", timeout=15_000)
    page.wait_for_function(
        "() => { const img = document.getElementById('billImage'); return img && img.src && img.src.startsWith('data:image'); }",
        timeout=15_000,
    )
    qrs = page.evaluate("() => window.__capturedQR.slice()")
    assert qrs, "expected QR content to be captured during bill generation"
    priv_qr = [q for q in qrs if "sweep.html" in q]
    assert priv_qr, f"no sweep.html QR found in {qrs!r}"
    url = priv_qr[-1]
    assert "#" in url, f"sweep QR must use a fragment: {url}"
    assert "?wif=" not in url, f"sweep QR must not put WIF in query string: {url}"
    assert not re_search_query_wif(url), f"wif query before fragment: {url}"
    frag = url.split("#", 1)[1]
    params = parse_qs(frag)
    assert "wif" in params and params["wif"][0], "fragment missing wif"
    assert params.get("network", [None])[0] == "mainnet"
    assert "?" not in url.split("#", 1)[0] or "wif=" not in url.split("#", 1)[0]
    print("PASS  new bill QR embeds WIF in fragment only")


def re_search_query_wif(url: str) -> bool:
    if "?" not in url:
        return False
    before_hash = url.split("#", 1)[0]
    return "wif=" in before_hash


def test_legacy_and_fragment_sweep_cleanup(page, base: str) -> None:
    # Legacy query-string bill
    legacy = (
        f"{base}/sweep.html?wif={TEST_WIF}&network=mainnet&type=segwit"
    )
    page.goto(legacy, wait_until="domcontentloaded")
    page.wait_for_function(
        "() => document.getElementById('wifInput').value.length > 10",
        timeout=10_000,
    )
    assert page.input_value("#wifInput") == TEST_WIF
    assert page.input_value("#networkSelect") == "mainnet"
    page.wait_for_function(
        "() => !window.location.search.includes('wif=') && window.location.hash === ''",
        timeout=5_000,
    )
    assert "wif=" not in page.url
    print("PASS  legacy ?wif= bill populates form and clears address bar")

    # Fragment bill (new format). Navigate away first so this is a full load —
    # a same-document hash-only change would not re-run populateFromUrl.
    page.goto(f"{base}/donate.html", wait_until="domcontentloaded")
    frag = f"{base}/sweep.html#wif={TEST_WIF}&network=mainnet&type=segwit"
    page.goto(frag, wait_until="domcontentloaded")
    page.wait_for_function(
        "() => document.getElementById('wifInput').value.length > 10",
        timeout=10_000,
    )
    assert page.input_value("#wifInput") == TEST_WIF
    page.wait_for_function(
        "() => window.location.hash === '' && !window.location.search.includes('wif=')",
        timeout=10_000,
    )
    assert "#wif=" not in page.url
    print("PASS  fragment #wif= bill populates form and clears address bar")


def test_sweep_and_recover_client_flows(page, base: str, errors: list, csp_violations: list) -> None:
    errors.clear()
    csp_violations.clear()

    page.goto(f"{base}/sweep.html", wait_until="domcontentloaded")
    page.fill("#wifInput", TEST_WIF)
    page.check("input[name='addrType'][value='segwit']")
    page.select_option("#networkSelect", "mainnet")
    page.click("#btnDerive")
    page.wait_for_selector("#cardStep2:not(.hidden), #derivedAddress", timeout=15_000)
    derived = page.locator("#derivedAddress").inner_text().strip()
    assert derived == TEST_SEGWIT_ADDR, f"unexpected derived address: {derived}"

    page.click("#btnCheckBalance")
    # Empty UTXO mock surfaces the zero-balance error path (no funds to sweep).
    page.wait_for_function(
        """() => {
            const err = document.getElementById('errorBox');
            return err && !err.classList.contains('hidden')
                && /No UTXOs found|balance is 0/i.test(err.textContent || '');
        }""",
        timeout=15_000,
    )
    print("PASS  sweep derive + mocked balance check")

    # Recover page: reconstruct requires backup + internal key — generate via page crypto
    page.goto(f"{base}/", wait_until="domcontentloaded")
    page.click("#optTaproot")
    page.check("#backupCheckbox")
    page.select_option("#networkSelect", "mainnet")
    page.click("#generateBtn")
    page.wait_for_function(
        "() => { const img = document.getElementById('billImage'); return img && img.src.startsWith('data:image'); }",
        timeout=15_000,
    )
    page.wait_for_selector("#results.visible #walletDetails .detail-row", timeout=15_000)
    backup = page.evaluate(
        """() => {
            const rows = [...document.querySelectorAll('#walletDetails .detail-row')];
            const get = (label) => {
                const row = rows.find(r => (r.querySelector('.label')?.textContent || '') === label);
                return row?.querySelector('.value')?.textContent?.trim() || null;
            };
            return {
                address: get('Address'),
                backup_wif: get('Backup Private Key (WIF)'),
                internal_pubkey_hex: get('Internal Public Key'),
            };
        }"""
    )
    assert backup and backup.get("backup_wif") and backup.get("internal_pubkey_hex"), (
        f"failed to read backup material from generator: {backup!r}"
    )

    page.goto(f"{base}/recover.html", wait_until="domcontentloaded")
    page.fill("#backupWifInput", backup["backup_wif"])
    page.fill("#internalPubkeyInput", backup["internal_pubkey_hex"])
    page.select_option("#networkSelect", "mainnet")
    page.click("#btnDerive")
    page.wait_for_selector("#cardStep2:not(.hidden), #derivedAddress", timeout=15_000)
    reconstructed = page.locator("#derivedAddress").inner_text().strip()
    assert reconstructed == backup["address"], (
        f"reconstructed {reconstructed} != generated {backup['address']}"
    )
    print("PASS  recover reconstruct matches generated taproot+backup wallet")

    assert not errors, f"page errors during flows: {errors}"
    assert not csp_violations, f"CSP violations during flows: {csp_violations}"
    print("PASS  no page errors or CSP violations during main flows")


def main() -> int:
    port = find_free_port()
    httpd, tmp, _thread = start_pages_server(port)
    base = f"http://127.0.0.1:{port}{SUBPATH}"
    print(f"Serving static site at {base}/")

    try:
        with sync_playwright() as p:
            browser = p.chromium.launch(headless=True)
            context = browser.new_context()
            page = context.new_page()

            errors: list[str] = []
            csp_violations: list[str] = []

            page.on("pageerror", lambda exc: errors.append(str(exc)))

            def on_console(msg):
                if msg.type != "error":
                    return
                text = msg.text or ""
                # Expected on the static GitHub Pages deploy: dual-mode pages
                # probe /api/health and soft-fail into client-only mode.
                lowered = text.lower()
                if "favicon" in lowered:
                    return
                if "failed to load resource" in lowered and "404" in lowered:
                    return
                errors.append(f"console.{msg.type}: {text}")

            page.on("console", on_console)

            # Chromium emits securitypolicyviolation as a JS event — hook in-page.
            page.add_init_script(
                """
                window.__cspViolations = [];
                document.addEventListener('securitypolicyviolation', (e) => {
                    window.__cspViolations.push({
                        violatedDirective: e.violatedDirective,
                        blockedURI: e.blockedURI,
                        effectiveDirective: e.effectiveDirective,
                    });
                });
                """
            )

            mock_mempool(page)
            wait_ready(page, base)

            test_csp_and_shell(page, base, errors, csp_violations)
            # Refresh CSP violation buffer from page after each major section
            def pull_csp():
                vals = page.evaluate("() => (window.__cspViolations || []).splice(0)")
                csp_violations.extend(vals or [])

            errors.clear()
            pull_csp()
            test_generate_qr_uses_fragment(page, base)
            pull_csp()
            assert not csp_violations, f"CSP violations after generate: {csp_violations}"

            test_legacy_and_fragment_sweep_cleanup(page, base)
            pull_csp()

            test_sweep_and_recover_client_flows(page, base, errors, csp_violations)
            pull_csp()
            assert not csp_violations, f"CSP violations: {csp_violations}"

            browser.close()
        print("\nAll static GitHub Pages checks passed.")
        return 0
    except Exception as exc:
        print(f"\nFAIL: {exc}", file=sys.stderr)
        return 1
    finally:
        httpd.shutdown()
        httpd.server_close()
        os.chdir(ROOT)
        shutil.rmtree(tmp, ignore_errors=True)


if __name__ == "__main__":
    sys.exit(main())
