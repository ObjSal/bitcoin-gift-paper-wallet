#!/usr/bin/env python3
"""
Checks the public site the way GitHub Pages serves it.

Plain static hosting under /bitcoin-gift-paper-wallet/, no Python backend, and
mempool.space replaced by canned responses, so nothing reaches (or broadcasts
to) the real network. Covers generate, sweep and recover, plus the security
fixes that reach the live site.

Any page error, console error, CSP violation, alert or unmocked request fails
the run. The one exception is the /api/health probe, which is expected to 404
on static hosting.

Usage:
    python3 tests/test_pages_static.py
"""

import functools
import itertools
import json
import math
import pathlib
import re
import sys
import tempfile
import threading
import traceback
from contextlib import contextmanager
from http.server import SimpleHTTPRequestHandler, ThreadingHTTPServer
from urllib.parse import parse_qs, urlsplit

from playwright.sync_api import sync_playwright

ROOT = pathlib.Path(__file__).resolve().parents[1]
sys.path.insert(0, str(ROOT / "server"))
from bitcoin_crypto import (  # noqa: E402
    _address_to_scriptpubkey, derive_segwit_address_from_privkey, wif_to_private_key)

SUBPATH = "bitcoin-gift-paper-wallet"
PAGES = ["index.html", "sweep.html", "recover.html", "donate.html", "faucet.html"]
DONATION_ADDRESS = "bc1qkmg7qek6vuuw6hqp9sm06krzcr7pwd5jhcr43f"
OLD_DONATION_ADDRESS = "bc1qrfagrsfrm8erdsmrku3fgq5yc573zyp2q3uje8"

# Private keys 1 and 2, whose SegWit addresses are published test vectors.
WIF_1 = "KwDiBf89QgGbjEhKnhXJuH7LrciVrZi3qYjgd9M7rFU73sVHnoWn"
ADDRESS_1 = "bc1qw508d6qejxtdg4y5r3zarvary0c5xw7kv8f3t4"
WIF_2 = "KwDiBf89QgGbjEhKnhXJuH7LrciVrZi3qYjgd9M7rFU74NMTptX4"
ADDRESS_2 = "bc1qq6hag67dl53wl99vzg42z8eyzfz2xlkvxechjp"

UTXO_TXID = "11" * 32
UTXO_SATS = 100_000
FEE_RATE = 2
BROADCAST_TXID = "ab" * 32
HOSTILE_TXID = '<img src="https://evil.example/x" onerror="alert(1)">'

HEALTH_PROBE = "/api/health"


class Site:
    """The static server, the fake mempool.space, and everything that went wrong."""

    def __init__(self, context, base, served):
        self.context = context
        self.base = base
        self.served = served      # request targets the static host saw
        self.mempool = []         # (method, url, body) sent to mempool.space
        self.funded = set()
        self.coins = 1            # how many each funded address has
        self.broadcast_reply = BROADCAST_TXID
        self.problems = []

        context.route("**/*", self._route)
        context.expose_binding(
            "__reportCspViolation",
            lambda _source, detail: self.problems.append(f"CSP violation: {detail}"))
        context.add_init_script(
            "document.addEventListener('securitypolicyviolation', e =>"
            " window.__reportCspViolation(`${e.effectiveDirective} ${e.blockedURI}`));")

    def _route(self, route):
        request = route.request
        if request.url.startswith(self.base):
            route.continue_()
            return
        url = urlsplit(request.url)
        origin = f"{url.scheme}://{url.netloc}"
        if self.base.startswith(origin) and url.path == HEALTH_PROBE:
            route.continue_()
            return
        if origin == "https://mempool.space":
            self.mempool.append((request.method, request.url, request.post_data))
            path = url.path.removeprefix("/testnet4")
            if request.method == "GET" and path == "/api/v1/fees/recommended":
                route.fulfill(json={"fastestFee": 5, "halfHourFee": 3, "hourFee": FEE_RATE})
                return
            if (request.method == "GET" and path.startswith("/api/address/")
                    and path.endswith("/utxo")):
                address = path.split("/")[3]
                funded = [{"txid": UTXO_TXID, "vout": n, "value": UTXO_SATS} for n in range(self.coins)]
                route.fulfill(json=funded if address in self.funded else [])
                return
            if request.method == "POST" and path == "/api/tx":
                route.fulfill(content_type="text/plain", body=self.broadcast_reply)
                return
        self.problems.append(f"unexpected request: {request.method} {request.url}")
        route.abort()

    @contextmanager
    def page(self):
        page = self.context.new_page()
        page.set_default_timeout(15_000)
        page.on("pageerror", lambda e: self.problems.append(f"page error: {e}"))
        page.on("console", self._on_console)
        page.on("dialog", self._on_dialog)
        try:
            yield page
            # Let events from the last action arrive before the page goes away.
            page.wait_for_load_state("networkidle")
        finally:
            page.close()

    def _on_console(self, message):
        source = urlsplit(message.location.get("url", "")).path
        if message.type == "error" and source != HEALTH_PROBE:
            self.problems.append(f"console error at {source}: {message.text}")

    def _on_dialog(self, dialog):
        self.problems.append(f"alert: {dialog.message}")
        dialog.dismiss()

    def broadcasts(self):
        return [body for method, _url, body in self.mempool if method == "POST"]

    def assert_never_sent(self, secret):
        for target in self.served:
            assert secret not in target, f"private key sent to the web host: {target}"
        for method, url, body in self.mempool:
            assert secret not in url and secret not in (body or ""), \
                f"private key sent to mempool.space: {method} {url}"


def parse_tx(raw_hex):
    """Return ([(txid, vout)], [(sats, script_hex)]) of a serialized transaction."""
    data = bytes.fromhex(raw_hex)
    assert data[4:6] == b"\x00\x01", "expected a SegWit transaction"
    pos = 6

    def take(n):
        nonlocal pos
        pos += n
        return data[pos - n:pos]

    inputs, outputs = [], []
    for _ in range(take(1)[0]):
        txid, vout = take(32)[::-1].hex(), int.from_bytes(take(4), "little")
        take(take(1)[0] + 4)
        inputs.append((txid, vout))
    for _ in range(take(1)[0]):
        sats = int.from_bytes(take(8), "little")
        outputs.append((sats, take(take(1)[0]).hex()))
    return inputs, outputs


def script(address):
    return bytes(_address_to_scriptpubkey(address)).hex()


def assert_broadcast(site, expected_outputs):
    sent = site.broadcasts()
    assert len(sent) == 1, f"expected one broadcast, got {len(sent)}"
    inputs, outputs = parse_tx(sent[0])
    assert inputs == [(UTXO_TXID, 0)], f"wrong inputs: {inputs}"
    assert outputs == expected_outputs, f"wrong outputs: {outputs}"


def assert_key_cleared(page):
    page.wait_for_function("() => !location.href.includes('wif')")


def assert_bill_loaded(page, wif, network, addr_type):
    assert page.input_value("#wifInput") == wif
    assert page.input_value("#networkSelect") == network
    assert page.is_checked(f'input[name="addrType"][value="{addr_type}"]')
    assert_key_cleared(page)


def generate(page, base, wallet_type, backup=False, network="mainnet"):
    """Generate a bill and return (wallet details by label, sweep QR content)."""
    page.goto(f"{base}/")
    page.evaluate("""() => {
        window.__qr = [];
        const original = QRGenerator.generateQR.bind(QRGenerator);
        QRGenerator.generateQR = (content, ...rest) => {
            window.__qr.push(content);
            return original(content, ...rest);
        };
    }""")
    page.click("#optTaproot" if wallet_type == "taproot" else "#optSegwit")
    if backup:
        page.check("#backupCheckbox")
    page.select_option("#networkSelect", network)
    page.click("#generateBtn")
    page.wait_for_selector("#results.visible")
    page.wait_for_function(
        "() => document.getElementById('billImage').src.startsWith('data:image')")
    rows = page.eval_on_selector_all("#walletDetails .detail-row", """rows => rows.map(r => [
        r.querySelector('.label').textContent.trim(),
        r.querySelector('.value').textContent.trim()])""")
    sweep_links = [q for q in page.evaluate("() => window.__qr") if "sweep.html" in q]
    assert len(sweep_links) == 1, f"expected one sweep QR, got {len(sweep_links)}"
    return dict(rows), sweep_links[0]


def derive_and_check_balance(page, expected_address):
    page.click("#btnDerive")
    page.wait_for_selector("#cardStep2:not(.hidden)")
    assert page.inner_text("#derivedAddress").strip() == expected_address
    page.click("#btnCheckBalance")
    page.wait_for_selector("#cardStep3:not(.hidden)")
    page.wait_for_function(
        "rate => document.getElementById('feeRate').value === rate", arg=str(FEE_RATE))


def finish(page, button):
    page.fill("#destAddress", ADDRESS_1)
    page.click(button)
    page.wait_for_selector("#cardResult:not(.hidden)")
    assert page.inner_text("#resultHeading").strip() == "Transaction Broadcast"


def assert_explorer_link(page):
    link = page.locator("#resultBox a")
    assert link.get_attribute("href") == f"https://mempool.space/tx/{BROADCAST_TXID}"
    assert "noopener" in link.get_attribute("rel")


# ── Tests ────────────────────────────────────────────────────────────────────

def test_every_page_loads_with_csp(site):
    for name in PAGES:
        with site.page() as page:
            page.goto(f"{site.base}/{name}")
            csp = page.get_attribute('meta[http-equiv="Content-Security-Policy"]', "content")
            directives = dict(d.strip().split(" ", 1) for d in csp.split(";") if d.strip())
            assert directives["default-src"] == "'self'", name
            assert directives["connect-src"] == "'self' https://mempool.space", name
            assert directives["object-src"] == "'none'", name
            assert page.get_attribute('meta[name="referrer"]', "content") == "no-referrer", name
            if name == "donate.html":
                assert DONATION_ADDRESS in page.content(), "donation address changed"


def test_donation_and_tip_destinations_use_byteapps_address(site):
    """Website, donation page, and the MCP server share the ByteApps tip address."""
    sources = {
        "donate.html": (ROOT / "donate.html").read_text(encoding="utf-8"),
        "sweep.html": (ROOT / "sweep.html").read_text(encoding="utf-8"),
        "README.md": (ROOT / "README.md").read_text(encoding="utf-8"),
        "mcp/mcp_server.js": (ROOT / "mcp" / "mcp_server.js").read_text(encoding="utf-8"),
    }
    for name, text in sources.items():
        assert DONATION_ADDRESS in text, f"{name} missing new mainnet donation address"
        assert OLD_DONATION_ADDRESS not in text, f"{name} still has old mainnet donation address"

    with site.page() as page:
        page.goto(f"{site.base}/donate.html")
        assert page.inner_text("#addressDisplay").strip() == DONATION_ADDRESS

        page.goto(f"{site.base}/sweep.html")
        assert page.input_value("#tipAddress") == DONATION_ADDRESS


def test_new_bill_sweeps_without_sending_key(site):
    for wallet_type in ("segwit", "taproot"):
        site.mempool.clear()
        with site.page() as page:
            details, link = generate(page, site.base, wallet_type)
        url = urlsplit(link)
        assert not url.query, f"QR link has a query string: {url.query.split('=')[0]}"
        params = {k: v[0] for k, v in parse_qs(url.fragment).items()}
        wif = params["wif"]
        address = details["Address"]
        site.funded.add(address)

        with site.page() as page:
            page.goto(link)
            assert_bill_loaded(page, wif, "mainnet", params["type"])
            derive_and_check_balance(page, address)
            finish(page, "#btnSweep")
            assert_explorer_link(page)

        tip = UTXO_SATS * 99 // 10_000
        vsize = 142 if wallet_type == "segwit" else 131
        assert_broadcast(site, [
            (UTXO_SATS - tip - vsize * FEE_RATE, script(ADDRESS_1)),
            (tip, script(DONATION_ADDRESS)),
        ])
        site.assert_never_sent(wif)


def test_legacy_bill_loads_and_clears_key(site):
    with site.page() as page:
        page.goto(f"{site.base}/sweep.html?wif={WIF_1}&network=mainnet&type=segwit")
        assert_bill_loaded(page, WIF_1, "mainnet", "segwit")
        site.funded.add(ADDRESS_1)
        derive_and_check_balance(page, ADDRESS_1)
        page.reload()
    # Only the link printed on the old bill carries the key; nothing after it does.
    leaks = [target for target in site.served if WIF_1 in target]
    assert len(leaks) == 1, f"key sent {len(leaks)} times, expected only the first request"


def test_second_bill_in_the_same_tab(site):
    site.funded.add(ADDRESS_1)
    with site.page() as page:
        page.goto(f"{site.base}/sweep.html#wif={WIF_1}&network=mainnet&type=segwit")
        assert_bill_loaded(page, WIF_1, "mainnet", "segwit")
        derive_and_check_balance(page, ADDRESS_1)

        page.goto(f"{site.base}/sweep.html#wif={WIF_2}&network=testnet4&type=taproot")
        page.wait_for_selector("#cardStep1:not(.hidden)")
        assert_bill_loaded(page, WIF_2, "testnet4", "taproot")
        assert page.input_value("#tipAddress").startswith("tb1q"), "tip address on wrong network"

        page.goto(f"{site.base}/sweep.html#wif={WIF_2}&network=mainnet&type=segwit")
        assert_bill_loaded(page, WIF_2, "mainnet", "segwit")
        assert page.input_value("#tipAddress") == DONATION_ADDRESS
        page.click("#btnDerive")
        page.wait_for_selector("#cardStep2:not(.hidden)")
        assert page.inner_text("#derivedAddress").strip() == ADDRESS_2
    site.assert_never_sent(WIF_1)
    site.assert_never_sent(WIF_2)


def test_testnet4_bill_uses_testnet4_tip_address(site):
    with site.page() as page:
        page.goto(f"{site.base}/sweep.html#wif={WIF_1}&network=testnet4&type=segwit")
        assert_bill_loaded(page, WIF_1, "testnet4", "segwit")
        assert page.input_value("#tipAddress").startswith("tb1q")


def test_empty_bill_reports_zero_balance(site):
    with site.page() as page:
        page.goto(f"{site.base}/sweep.html#wif={WIF_1}&network=mainnet&type=segwit")
        page.click("#btnDerive")
        page.click("#btnCheckBalance")
        page.wait_for_selector("#errorBox:not(.hidden)")
        assert "No coins found" in page.inner_text("#errorBox")
    assert not site.broadcasts()


# The text of an element line by line, as it is laid out, and whether a part of it stands outside its box
LINES = """selector => {
    const box = document.querySelector(selector), edge = box.getBoundingClientRect().right + 0.5;
    const walker = document.createTreeWalker(box, NodeFilter.SHOW_TEXT), lines = [];
    let bottom = -Infinity, outside = box.scrollWidth > box.clientWidth;
    while (walker.nextNode()) {
        for (let i = 0; i < walker.currentNode.length; i++) {
            const range = document.createRange();
            range.setStart(walker.currentNode, i);
            range.setEnd(walker.currentNode, i + 1);
            const rect = range.getBoundingClientRect();
            if (rect.width && rect.top >= bottom) lines.push('');
            if (rect.width) { bottom = rect.bottom - 1; outside ||= rect.right > edge; }
            if (lines.length) lines[lines.length - 1] += range.toString();
        }
    }
    return [lines.map(line => line.trim()), outside || document.documentElement.scrollWidth > innerWidth];
}"""


def assert_amount_in_one_piece(page, selector, sats, more=""):
    """On a narrow screen: the exact text, broken only before "(" or before what follows the amount"""
    amount, btc = f"{sats:,} sats", f"({sats // 10**8}.{sats % 10**8:08d} BTC)"
    assert page.text_content(selector) == f"{amount} {btc}{more and ' ' + more}", f"{selector}: another text"
    lines, outside = page.evaluate(LINES, selector)
    assert not outside, f"{selector}: wider than the screen"
    assert len(lines) > 1, f"setup: {selector} fits on one line"
    assert lines[0] == amount and " ".join(lines[1:]) == f"{btc} {more}".strip() and lines[1].startswith(btc), \
        f"{selector} breaks as {lines}"


def test_amounts_break_only_before_the_bracket(site):
    def sweep_page(page):
        page.goto("about:blank")
        page.goto(f"{site.base}/sweep.html#wif={WIF_1}&network=mainnet&type=segwit")
        return "#btnSweep"

    def recover_page(page):
        page.goto(f"{site.base}/recover.html")
        page.fill("#backupWifInput", WIF_1)
        page.fill("#internalPubkeyInput", "79be667ef9dcbbac55a06295ce870b07029bfcdb2dce28d959f2815b16f81798")
        page.select_option("#networkSelect", "mainnet")
        return "#btnRecover"

    for open_page, coins in itertools.product(
            (sweep_page, recover_page), ((1_234_567,), (2_099_999_912_000_000, 300_000, 45_678))):
        with site.page() as page:
            page.set_viewport_size({"width": 360, "height": 800})
            page.route("**/api/address/*/utxo", lambda route: route.fulfill(
                json=[{"txid": UTXO_TXID, "vout": n, "value": sats} for n, sats in enumerate(coins)]))
            button = open_page(page)
            page.click("#btnDerive")
            page.click("#btnCheckBalance")
            page.wait_for_selector("#cardStep3:not(.hidden)")
            page.wait_for_function("rate => document.getElementById('feeRate').value === rate", arg=str(FEE_RATE))
            assert_amount_in_one_piece(page, "#balanceDisplay", sum(coins), f"from {len(coins)} payments" if coins[1:] else "")

            # An equal amount is not written again: a screen reader would say it again.
            page.evaluate("""() => {
                window.__writes = 0;
                new MutationObserver(all => { window.__writes += all.length; }).observe(
                    document.getElementById('receiveAmount'), { childList: true, characterData: true, subtree: true });
            }""")
            page.fill("#destAddress", "b")
            assert page.evaluate("() => window.__writes") == 0, "an equal amount was written again"

            if coins == (1_234_567,):  # a problem is a sentence, and wraps like one
                if not page.is_visible("#feeRate"):
                    page.click("#feeRateToggle")
                page.fill("#feeRate", "20000")
                lines, outside = page.evaluate(LINES, "#receiveAmount")
                assert " ".join(lines) == "Insufficient funds for this fee rate" and len(lines) > 1, lines
                assert not outside, "the problem is wider than the screen"
                page.fill("#feeRate", str(FEE_RATE))

            page.fill("#destAddress", ADDRESS_1)
            sent = int(page.text_content("#receiveAmount").split()[0].replace(",", ""))
            assert_amount_in_one_piece(page, "#receiveAmount", sent)
            page.click(button)
            page.wait_for_selector("#cardResult:not(.hidden)")
            assert parse_tx(site.broadcasts()[-1])[1][0][0] == sent, "another amount was sent than is shown"
            page.evaluate("""() => [...document.querySelectorAll('#resultBox .info-label')].find(
                label => label.textContent.startsWith('Amount')).nextSibling.id = 'sentAmount'""")
            assert_amount_in_one_piece(page, "#sentAmount", sent)
            assert not page.evaluate(LINES, "#resultBox")[1], "a row of the result is wider than the screen"


def test_balance_is_that_of_the_coins_to_be_signed(site):
    """Seen in step 3, for one bill after the other in the same tab"""
    coins = []

    def type_key(page, wif):
        page.fill("#wifInput" if name == "sweep" else "#backupWifInput", wif)
        if name == "recover":
            page.fill("#internalPubkeyInput", "79be667ef9dcbbac55a06295ce870b07029bfcdb2dce28d959f2815b16f81798")
        page.click("#btnDerive")
        page.wait_for_selector("#cardStep2:not(.hidden)")

    def assert_balance(page, text):
        page.wait_for_selector("#cardStep3:not(.hidden)")
        assert page.is_visible("#balanceDisplay"), f"{name}: the balance is not to be seen"
        assert " ".join(page.inner_text("#balanceInfo").split()).lower() == f"balance {text}", f"{name}: another balance"

    for name, button in (("sweep", "#btnSweep"), ("recover", "#btnRecover")):
        site.mempool.clear()
        with site.page() as page:
            page.route("**/api/address/*/utxo", lambda route: route.fulfill(
                json=[{"txid": UTXO_TXID, "vout": n, "value": sats} for n, sats in enumerate(coins)]))
            page.goto(f"{site.base}/{name}.html")
            coins[:] = [100_000, 20_000, 3_456]
            type_key(page, WIF_1)
            page.click("#btnCheckBalance")
            assert_balance(page, "123,456 sats (0.00123456 btc) from 3 payments")

            page.click("#cardStep3 button:has-text('Start Over')")
            coins.clear()
            type_key(page, WIF_2)
            page.click("#btnCheckBalance")
            page.wait_for_selector("#errorBox:not(.hidden)")
            assert not page.is_visible("#balanceDisplay"), f"{name}: a balance without coins"
            coins[:] = [70_000]
            page.click("#btnCheckBalance")
            assert_balance(page, "70,000 sats (0.00070000 btc)")

            finish(page, button)
            inputs, outputs = parse_tx(site.broadcasts()[0])
            fee = page.evaluate("""() => [...document.querySelectorAll('#resultBox .info-label')]
                .find(label => label.textContent === 'Fee').nextSibling.textContent""")
            assert inputs == [(UTXO_TXID, 0)], f"{name}: other coins were signed"
            assert sum(sats for sats, _script in outputs) + int(fee.split()[0]) == 70_000, f"{name}: another sum"


def recover(site, page):
    details, _link = generate(page, site.base, "taproot", backup=True)
    backup_wif = details["Backup Private Key (WIF)"]
    site.funded.add(details["Address"])
    page.goto(f"{site.base}/recover.html")
    page.fill("#backupWifInput", backup_wif)
    page.fill("#internalPubkeyInput", details["Internal Public Key"])
    page.select_option("#networkSelect", "mainnet")
    derive_and_check_balance(page, details["Address"])
    finish(page, "#btnRecover")
    return backup_wif


def test_recover_with_backup_key(site):
    with site.page() as page:
        backup_wif = recover(site, page)
        assert_explorer_link(page)
    assert_broadcast(site, [(UTXO_SATS - 117 * FEE_RATE, script(ADDRESS_1))])
    site.assert_never_sent(backup_wif)


def test_hostile_txid_is_shown_as_text(site):
    site.broadcast_reply = HOSTILE_TXID
    site.funded.add(ADDRESS_1)
    with site.page() as page:
        page.goto(f"{site.base}/sweep.html#wif={WIF_1}&network=mainnet&type=segwit")
        derive_and_check_balance(page, ADDRESS_1)
        finish(page, "#btnSweep")
        assert HOSTILE_TXID in page.inner_text("#resultBox")
        assert page.locator("#resultBox img, #resultBox a").count() == 0
    with site.page() as page:
        recover(site, page)
        assert HOSTILE_TXID in page.inner_text("#resultBox")
        assert page.locator("#resultBox img, #resultBox a").count() == 0


SEGWIT_BACKUP, TAPROOT_BACKUP = "#downloadBillKeyBtn", "#downloadBackupBtn"
BACKUP_KEY = "#downloadSegwitBackupBtn"  # of a SegWit bill with a separate backup key


def save(page, button, folder):
    """Click a download button and save the file under its name, over one that exists."""
    with page.expect_download() as download:
        page.click(button)
    path = pathlib.Path(folder) / download.value.suggested_filename
    download.value.save_as(path)
    return path


def assert_backup_buttons(page, shown):
    """Only the button in `shown` (or none), and the note that belongs to it."""
    for button in (SEGWIT_BACKUP, TAPROOT_BACKUP, BACKUP_KEY):
        assert page.is_visible(button) == (button == shown), f"{button}: wrong state"
    assert page.is_visible("#billKeyNote") == (shown == SEGWIT_BACKUP), "note: wrong state"
    assert page.is_visible("#segwitBackupNote") == (shown == BACKUP_KEY), "note of the backup key: wrong state"
    assert page.is_visible("#segwitBackupTell") == (shown == BACKUP_KEY), "what to tell the recipient: wrong state"


def shown_address(page):
    return page.inner_text("#walletDetails .detail-row:first-child .value").strip()


def generate_another(page):
    before = shown_address(page)
    page.wait_for_selector("#generateBtn:not([disabled])")
    page.click(".new-btn")
    page.wait_for_function("""before => document.querySelector(
        '#walletDetails .detail-row .value').textContent.trim() !== before""", arg=before)


def test_segwit_backup_holds_the_key_of_the_bill(site):
    for network in ("mainnet", "testnet4", "regtest"):
        with site.page() as page, tempfile.TemporaryDirectory() as folder:
            if network == "regtest":  # offered only where the local server answers
                page.route(f"**{HEALTH_PROBE}", lambda r: r.fulfill(json={"status": "ok"}))
            asked = []
            page.on("request", lambda r: asked.append(f"{r.url} {r.post_data or ''}"))
            details, link = generate(page, site.base, "segwit", network=network)
            path = save(page, SEGWIT_BACKUP, folder)
            text = path.read_text()
            backup = json.loads(text)
            assert path.name == f"bill_private_key_{details['Address'][:12]}.json"
            assert list(backup) == ["warning", "address", "network", "type",
                                    "bill_private_key_wif"], "other fields, or another order"
            assert backup["warning"] == "Whoever has this file can take the coins on this bill."
            assert (backup["address"], backup["network"], backup["type"]) == (
                details["Address"], network, "segwit")
            wif = backup["bill_private_key_wif"]
            same = wif == parse_qs(urlsplit(link).fragment)["wif"][0]
            assert same, "the key is not the one on the bill"
            key = wif_to_private_key(wif)["private_key"]
            assert derive_segwit_address_from_privkey(key, network)["address"] == details["Address"]
            clean = "sweep.html" not in text and key.hex() not in text.lower()
            assert clean, "the file holds a sweep link or the key in hex"
            page.wait_for_load_state("networkidle")
            leaked = any(wif in a or key.hex() in a for a in asked)
            assert not leaked, "a request or the address of the download holds the key"
            assert not site.mempool, "the generator asked mempool.space for something"
            site.assert_never_sent(wif)
            site.assert_never_sent(key.hex())


def test_backup_button_follows_the_wallet(site):
    with site.page() as page, tempfile.TemporaryDirectory() as folder:
        page.goto(f"{site.base}/")
        assert_backup_buttons(page, None)
        generate(page, site.base, "segwit")
        assert_backup_buttons(page, SEGWIT_BACKUP)
        # The note stands below every button, so it moves none of them.
        bottom = page.locator("#billKeyNote").bounding_box()["y"]
        for button in page.locator(".action-bar button:visible").all():
            box = button.bounding_box()
            assert box["y"] + box["height"] <= bottom, "the note is above a button"

        # Another type is chosen, but the bill on the page is still the SegWit one.
        page.click("#optTaproot")
        assert_backup_buttons(page, SEGWIT_BACKUP)
        backup = json.loads(save(page, SEGWIT_BACKUP, folder).read_text())
        assert backup["address"] == shown_address(page)

        generate_another(page)
        assert_backup_buttons(page, None)
        page.check("#backupCheckbox")
        assert_backup_buttons(page, None)
        generate_another(page)
        assert_backup_buttons(page, TAPROOT_BACKUP)
        page.click("#optSegwit")
        assert_backup_buttons(page, TAPROOT_BACKUP)
        generate_another(page)
        assert_backup_buttons(page, SEGWIT_BACKUP)
        backup = json.loads(save(page, SEGWIT_BACKUP, folder).read_text())
        assert backup["address"] == shown_address(page), "the file is for another bill"


def test_taproot_backup_file_is_unchanged(site):
    with site.page() as page, tempfile.TemporaryDirectory() as folder:
        details, _link = generate(page, site.base, "taproot", backup=True)
        path = save(page, TAPROOT_BACKUP, folder)
        assert path.name == f"backup_recovery_{details['Address'][:12]}.json"
        same = path.read_bytes().decode() == (
            '{\n  "backup_private_key_wif": "%s",\n  "internal_pubkey_hex": "%s",\n'
            '  "network": "mainnet"\n}'
            % (details["Backup Private Key (WIF)"], details["Internal Public Key"]))
        assert same, "the Taproot backup file changed"


def test_no_backup_replaces_another(site):
    """Saved over files of the same name, as some browsers do."""
    with site.page() as page, tempfile.TemporaryDirectory() as folder:
        generate(page, site.base, "segwit")
        saved = {}
        for _wallet in range(2):
            for _copy in range(2):
                path = save(page, SEGWIT_BACKUP, folder)
                assert path not in saved, "a download replaced an earlier one"
                saved[path] = shown_address(page)
            generate_another(page)
        assert sorted(pathlib.Path(folder).iterdir()) == sorted(saved)
        assert len(saved) == 4 and len(set(saved.values())) == 2
        for path, address in saved.items():
            assert json.loads(path.read_text())["address"] == address


def import_file(page, path):
    with page.expect_file_chooser() as chooser:
        page.click("text=Import Backup Recovery")
    chooser.value.set_files(path)


def test_recover_page_refuses_other_files(site):
    """A file without the backup key changes nothing; a Taproot backup still fills the fields."""
    segwit = ("This is the backup of a SegWit bill. Open the file in a text editor, copy the key "
              'after "bill_private_key_wif", and paste it on the sweep page.')
    other = ('This is not a backup file that this page can read. Choose the file whose name starts with '
             '"backup_recovery_" (Taproot) or "segwit_backup_key_" (SegWit with a backup key). '
             'For a Taproot bill you can also type the two values below.')
    with site.page() as page, tempfile.TemporaryDirectory() as folder:
        folder = pathlib.Path(folder)
        generate(page, site.base, "segwit", network="testnet4")
        segwit_file = save(page, SEGWIT_BACKUP, folder)
        key = json.loads(segwit_file.read_text())["bill_private_key_wif"]
        generate(page, site.base, "taproot", backup=True, network="testnet4")
        taproot_file = save(page, TAPROOT_BACKUP, folder)
        recovery = json.loads(taproot_file.read_text())

        refused = [(segwit_file, segwit)]
        for name, text, message in (
                ("type", json.dumps({"type": "segwit", "network": "testnet4"}), segwit),
                ("field", json.dumps({"bill_private_key_wif": key, "network": "testnet4"}), segwit),
                ("half", json.dumps({"internal_pubkey_hex": "22" * 32, "network": "testnet4"}), other),
                ("markup", json.dumps({"type": "<img src=x>", "network": "testnet4"}), other),
                ("null", "null", other),
                ("bare", key, other)):  # the browser's own message would quote this text
            (folder / f"{name}.json").write_text(text)
            refused.append((folder / f"{name}.json", message))

        page.goto(f"{site.base}/recover.html")
        fields = ("#backupWifInput", "#internalPubkeyInput", "#networkSelect")

        def values():
            return [page.input_value(f) for f in fields]

        page.fill("#backupWifInput", "typed before")
        page.fill("#internalPubkeyInput", "11" * 32)
        before = values()
        problem = page.locator("#importProblem")
        assert not problem.is_visible()
        for path, message in refused:
            import_file(page, path)
            problem.get_by_text(message, exact=True).wait_for()
            unchanged = values() == before
            assert unchanged, f"{path.stem}: a refused file changed a field"
            assert page.inner_text("#importStatus") == "", "a refused file is called imported"
            hidden = key not in page.content()
            assert hidden, "the page shows the key"
            assert problem.locator("a").count() == (message == segwit)

        import_file(page, taproot_file)
        page.wait_for_function(
            "() => document.getElementById('importStatus').textContent === '\u2713 Imported'")
        same = values() == [recovery["backup_private_key_wif"],
                            recovery["internal_pubkey_hex"], "testnet4"]
        assert same, "the Taproot backup was not imported"
        assert not problem.is_visible(), "the old message is still there"

        import_file(page, segwit_file)
        problem.wait_for()
        assert page.inner_text("#importStatus") == ""
        problem.locator("a").click()
        page.wait_for_url(f"{site.base}/sweep.html")


def test_recover_page_sends_segwit_bills_to_the_sweep_page(site):
    with site.page() as page:
        page.goto(f"{site.base}/recover.html")
        line = page.locator(".info-box", has_text="backup file")
        assert line.count() == 1 and line.inner_text().strip().startswith("For the gift giver only.")
        assert line.locator("li").all_inner_texts() == [
            '"backup_recovery_\u2026" or "segwit_backup_key_\u2026": import it below.',
            '"bill_private_key_\u2026": open it, copy the key, and paste it on the sweep page.']
        assert line.bounding_box()["y"] < page.locator("#cardStep1").bounding_box()["y"]
        line.locator("a").click()
        page.wait_for_url(f"{site.base}/sweep.html")
        page.wait_for_selector("#wifInput")


# ── SegWit bill with a separate backup key ──────────────────────────────────

P2WSH = "bc1qrp33g0q5c5txsp9arysrx4k6zdkfs4nce4xj0gdcccefvpysxf3qccfmv3"  # BIP173
P2TR = "bc1p0xlxvlhemja6c4dqv22uapctqupfhlxm9h8z3k2e72q4k9hcz7vqzk5jj0"   # BIP350

# Counts signatures; the page's own functions do the work.
COUNT_SIGNATURES = """() => {
    window.__signed = 0;
    for (const name of ['buildSignedSegwitSweepTx', 'buildSignedTaprootSweepTx',
                        'buildSignedTaprootScriptpathSweepTx', 'buildSignedSegwitBackupSweepTx']) {
        const real = BitcoinCrypto[name];
        BitcoinCrypto[name] = (...args) => { window.__signed++; return real(...args); };
    }
}"""


def backup_key_bill(page, base, network="mainnet"):
    """(bill, contents of its backup file, name of the file), made by the code of the site."""
    page.goto(f"{base}/sweep.html")
    return page.evaluate("""network => {
        const C = BitcoinCrypto, bill = C.generateSegwitBackupAddress(network);
        return [bill, C.buildSegwitBackupFile(C.hexToBytes(bill.backup_private_key_hex),
            C.hexToBytes(bill.public_key_hex), network), C.segwitBackupFileName(bill.address)];
    }""", network)


def witnesses(raw_hex):
    """The items of each input's witness, as hex."""
    data = bytes.fromhex(raw_hex)
    inputs, outputs = parse_tx(raw_hex)
    pos = 4 + 2 + 1 + 41 * len(inputs) + 1 + sum(9 + len(s) // 2 for _sats, s in outputs)
    found = []
    for _ in inputs:
        count, items = data[pos], []
        pos += 1
        for _ in range(count):
            items.append(data[pos + 1:pos + 1 + data[pos]].hex())
            pos += 1 + data[pos]
        found.append(items)
    assert pos == len(data) - 4, "the witness has another length"
    return found


def assert_backup_key_spend(site, page, bill, which, destination, tip=0):
    """One broadcast, with the fee that the page showed, signed by the key `which`."""
    raw, = site.broadcasts()
    inputs, outputs = parse_tx(raw)
    assert inputs == [(UTXO_TXID, n) for n in range(site.coins)], "other coins"
    fee = site.coins * UTXO_SATS - sum(sats for sats, _script in outputs)
    assert [s for _sats, s in outputs] == [script(destination)] + [script(DONATION_ADDRESS)] * bool(tip)
    assert not tip or outputs[1][0] == tip, "another tip"

    for items in witnesses(raw):
        same = items[-1] == bill["script_hex"] and len(items) == (2 if which == "bill" else 3)
        assert same, "the transaction shows another script or key"
        assert which == "bill" or items[1] == "", "no empty item"
    signatures = sum(len(items[0]) // 2 for items in witnesses(raw))
    witness = len(raw) // 2 - (10 + 41 * site.coins + sum(9 + len(s) // 2 for _sats, s in outputs))
    weight = len(raw) // 2 * 4 - 3 * witness
    vsize = (weight + 72 * site.coins - signatures + 3) // 4
    assert fee == vsize * FEE_RATE, f"paid {fee}, the chosen rate gives {vsize * FEE_RATE}"
    assert f"{fee:,} sats ({vsize} vB)" in page.inner_text("#resultBox"), "another fee was shown"


def assert_no_key_left(site, page, *bills):
    """No key in a request, the address bar, the text on the page or a message."""
    seen = [page.url, page.inner_text("body"), page.content(), *site.problems]
    for bill in bills:
        for name in ("private_key_wif", "private_key_hex", "backup_private_key_wif", "backup_private_key_hex"):
            site.assert_never_sent(bill[name])
            clean = not any(bill[name] in text for text in seen)
            assert clean, f"the page shows {name}"


def expect_alert(site, page, act, text):
    """Run act(); the page must show exactly this message."""
    with page.expect_event("dialog"):
        act()
    shown = [p for p in site.problems if p.startswith("alert: ")]
    right = shown == [f"alert: {text}"]
    site.problems.clear()
    assert right, "another message"


def bill_link(site, bill, network="mainnet", kind="segwit_backup"):
    return f"{site.base}/sweep.html#wif={bill['private_key_wif']}&network={network}&type={kind}"


def test_p2wsh_addresses(site):
    """Only the right form of the new kind of address; every older answer stays."""
    with site.page() as page:
        page.goto(f"{site.base}/sweep.html")
        got = page.evaluate("""([p2wsh, p2wpkh, p2tr]) => {
            const C = BitcoinCrypto;
            const program = Array.from(C.bech32Decode(p2wsh).witprog);
            const read = a => {
                let script;
                try { script = C.bytesToHex(C._addressToScriptpubkey(a)); } catch (e) { script = e.message; }
                return [C.verifyAddress(a)?.type ?? null, script];
            };
            return [p2wsh, p2wsh.toUpperCase(), p2wpkh, p2tr,
                C.bech32Encode('bc', 0, program, 'bech32m'), C.bech32Encode('bc', 2, program, 'bech32m'),
                C.bech32Encode('bc', 0, program.slice(1), 'bech32'), p2wsh.slice(0, -1) + 'q'].map(read);
        }""", [P2WSH, ADDRESS_1, P2TR])
    unsupported = "Unsupported witness program: version={}, length={}"
    assert got == [
        ["p2wsh", "00201863143c14c5166804bd19203356da136c985678cd4d27a1b8c6329604903262"],
        ["p2wsh", script(P2WSH)], ["p2wpkh", script(ADDRESS_1)], ["p2tr", script(P2TR)],
        ["unknown", unsupported.format(0, 32)], ["unknown", unsupported.format(2, 32)],
        ["unknown", unsupported.format(0, 31)], [None, f"Invalid address: {P2WSH[:-1]}q"]], got


def test_fee_counts_the_real_output(site):
    """Every kind of bill, to every kind of address: shown while it is typed, and paid."""
    for kind, per_coin in (("segwit", 69), ("taproot", 58), ("taproot_tweaked", 58)):
        with site.page() as page:
            page.goto(f"{site.base}/sweep.html#wif={WIF_1}&network=mainnet&type={kind}")
            page.click("#btnDerive")
            site.funded.add(page.inner_text("#derivedAddress").strip())
            page.click("#btnCheckBalance")
            page.wait_for_selector("#cardStep3:not(.hidden)")
            page.wait_for_function("() => document.getElementById('feeRate').value === '2'")
            page.click("#tipToggle")
            page.click('.tip-preset[data-pct="0"]')
            page.click("#feeRateToggle")
            for address, output in (("", 43), (ADDRESS_2, 31), (P2TR, 43), (P2WSH, 43)):
                page.fill("#destAddress", address)
                vsize = 11 + per_coin + output
                assert page.inner_text("#feeCalc") == f"Estimated fee: {vsize * 2} sats ({vsize} vB)", \
                    f"{kind} to {address[:4]}: {page.inner_text('#feeCalc')}"
            # Without a rate the page shows what it pays.
            page.fill("#feeRate", "")
            assert page.inner_text("#feeCalc") == f"Estimated fee: {vsize * 10:,} sats ({vsize} vB)"
            site.mempool.clear()
            page.click("#btnSweep")
            page.wait_for_selector("#cardResult:not(.hidden)")
        assert_broadcast(site, [(UTXO_SATS - vsize * 10, script(P2WSH))])


def test_taproot_recovery_fee_is_the_real_size(site):
    """One, two and five coins, to every kind of address: shown while it is typed, and paid."""
    # 4 x 10 bytes, 2 bytes, and per coin 4 x 41 bytes with a witness of 135; then the output
    sizes = {1: (117, 129), 2: (191, 203), 5: (416, 428)}
    with site.page() as page:
        page.goto(f"{site.base}/recover.html")
        bill = page.evaluate("() => BitcoinCrypto.generateTaprootAddress('mainnet', true)")
        site.funded.add(bill["address"])
        for coins, (short, long) in sizes.items():
            for rate in (1, 7):
                site.coins = coins
                site.mempool.clear()
                page.goto(f"{site.base}/recover.html")
                page.fill("#backupWifInput", bill["backup_private_key_wif"])
                page.fill("#internalPubkeyInput", bill["internal_pubkey_hex"])
                derive_and_check_balance(page, bill["address"])
                assert "(~75 vB/input vs ~58 vB/input)" in page.inner_text("#scriptPathHint")
                page.fill("#feeRate", str(rate))
                for address, vsize in (("", long), (ADDRESS_2, short), (P2WSH, long), (P2TR, long), (ADDRESS_1, short)):
                    page.fill("#destAddress", address)
                    said = page.inner_text("#feeEstimate"), page.inner_text("#feeAmount")
                    assert said == (f"= {vsize * rate:,} sats ({vsize} vB)", f"{vsize * rate:,} sats"), \
                        f"{coins} coins to {address[:4]}: {said}"
                page.click("#btnRecover")
                page.wait_for_selector("#cardResult:not(.hidden)")
                raw, = site.broadcasts()
                inputs, outputs = parse_tx(raw)
                paid = coins * UTXO_SATS - outputs[0][0]
                assert len(inputs) == coins and outputs[0][1] == script(ADDRESS_1)
                witness = sum(1 + sum(1 + len(i) // 2 for i in items) for items in witnesses(raw))
                assert witness == 135 * coins, "the witness has another size"
                real = (4 * len(raw) // 2 - 3 * (2 + witness) + 3) // 4
                assert paid == real * rate, f"{coins} coins: paid {paid}, the real size gives {real * rate}"
        clean = bill["backup_private_key_wif"] not in page.inner_text("body")
        assert clean, "the page shows the key"
        site.assert_never_sent(bill["backup_private_key_wif"])


def test_links_of_older_bills_are_unchanged(site):
    """Each type opens the address it always did. Without a type the choice on the page stays."""
    addresses = {  # of private key 1, made with the code before the fourth type
        "segwit": ADDRESS_1,
        "taproot": "bc1pmfr3p9j00pfxjh0zmgp99y8zftmd3s5pmedqhyptwy6lm87hf5sspknck9",
        "taproot_tweaked": P2TR}
    assert ADDRESS_2 not in addresses.values()

    def opens(page, kind):
        assert_bill_loaded(page, WIF_1, "mainnet", kind)
        assert not page.is_visible("#linkProblem")
        page.click("#btnDerive")
        page.wait_for_selector("#cardStep2:not(.hidden)")
        assert page.inner_text("#derivedAddress").strip() == addresses[kind], f"{kind}: another address"
        page.click("text=Start Over")

    with site.page() as page:
        for separator in ("?", "#"):
            for kind in addresses:
                page.goto("about:blank")
                page.goto(f"{site.base}/sweep.html{separator}wif={WIF_1}&network=mainnet&type={kind}")
                opens(page, kind)
            for end in ("", "&type="):
                page.goto("about:blank")
                page.goto(f"{site.base}/sweep.html{separator}wif={WIF_1}&network=mainnet{end}")
                opens(page, "segwit")
        # The next link in the same tab, after a choice by hand
        for chosen, used in (("taproot", "taproot"), ("segwit_backup", "segwit")):
            page.check(f'input[name="addrType"][value="{chosen}"]')
            page.goto(f"{site.base}/sweep.html#wif={WIF_1}&network=mainnet")
            opens(page, used)


def test_unknown_type_in_a_link_is_refused(site):
    message = "This page does not know the kind of bill in this link. Reload the page, then scan the bill again."
    with site.page() as page:
        for separator, kind in (("#", "segwit_backup2"), ("?", "SEGWIT"), ("#", "<img src=x>"),
                                ("#", WIF_2)):  # a broken link can have the key in the wrong place
            page.goto("about:blank")
            page.goto(f"{site.base}/sweep.html{separator}wif={WIF_1}&network=mainnet&type={kind}")
            problem = page.get_by_text(message, exact=True)
            problem.wait_for()
            assert page.input_value("#wifInput") == "", "the key of a refused link was used"
            assert page.is_checked('input[value="segwit"]')
            assert_key_cleared(page)
            hidden = WIF_1 not in page.content() and WIF_2 not in page.content()
            assert hidden, "the message holds the key"

        # In a tab with another bill, whose key must not stay. A good link removes the message.
        page.goto(f"{site.base}/sweep.html#wif={WIF_2}&network=mainnet&type=segwit")
        assert_bill_loaded(page, WIF_2, "mainnet", "segwit")
        assert not problem.is_visible()
        page.click("#btnDerive")
        page.goto(f"{site.base}/sweep.html#wif={WIF_1}&network=mainnet&type=p2sh")
        problem.wait_for()
        assert page.input_value("#wifInput") == ""
        assert page.evaluate("() => state.privkeyBytes") is None, "the bill before it is still there"
    site.assert_never_sent(WIF_2)


def test_backup_key_bill_sweeps_from_its_link(site):
    for coins, destination, tip in ((1, ADDRESS_1, True), (3, P2WSH, False)):
        site.mempool.clear()
        site.coins = coins
        with site.page() as page:
            bill, _file, _name = backup_key_bill(page, site.base)
            page.goto("about:blank")
            page.goto(bill_link(site, bill))
            assert_bill_loaded(page, bill["private_key_wif"], "mainnet", "segwit_backup")
            page.evaluate(COUNT_SIGNATURES)
            site.funded.add(bill["address"])
            derive_and_check_balance(page, bill["address"])

            own = "This is the address of the bill itself. Enter an address of your own wallet."
            for address in (bill["address"], bill["address"].upper()):
                page.fill("#destAddress", address)
                expect_alert(site, page, lambda: page.click("#btnSweep"), own)
            assert page.evaluate("() => window.__signed") == 0 and not site.broadcasts()

            if not tip:
                page.click("#tipToggle")
                page.click('.tip-preset[data-pct="0"]')
            page.fill("#destAddress", destination)
            page.click("#btnSweep")
            page.wait_for_selector("#cardResult:not(.hidden)")
            assert_backup_key_spend(site, page, bill, "bill", destination,
                                    UTXO_SATS * coins * 99 // 10_000 if tip else 0)
            page.evaluate("() => document.getElementById('wifInput').value = ''")
            assert_no_key_left(site, page, bill)
        asked = {url.split("/")[5] for _m, url, _b in site.mempool if "/address/" in url}
        assert asked == {bill["address"]}, "the page asked for another address"


def test_typed_key_offers_the_other_address(site):
    with site.page() as page:
        bill, _file, _name = backup_key_bill(page, site.base)
        normal = page.evaluate("""hex => BitcoinCrypto.deriveSegwitAddressFromPrivkey(
            BitcoinCrypto.hexToBytes(hex), 'mainnet').address""", bill["private_key_hex"])
        site.funded.add(bill["address"])
        offer = page.locator("#otherAddressOffer")

        def asked():
            return [url.split("/")[5] for _m, url, _b in site.mempool if "/address/" in url]

        def look(kind):
            page.fill("#wifInput", bill["private_key_wif"])
            page.check(f'input[name="addrType"][value="{kind}"]')
            page.click("#btnDerive")
            assert not offer.is_visible(), "offered before the first address was asked for"
            page.click("#btnCheckBalance")
            page.wait_for_selector("#errorBox:not(.hidden)")

        for kind in ("taproot", "taproot_tweaked"):
            look(kind)
            assert not offer.is_visible(), f"offered for {kind}"
            page.click("text=Start Over")

        site.mempool.clear()
        look("segwit")
        assert offer.is_visible() and "learns that both addresses belong together" in offer.inner_text()
        page.wait_for_timeout(300)
        assert asked() == [normal], "the other address was asked for before the press"
        page.click("#btnOtherAddress")
        page.wait_for_selector("#cardStep3:not(.hidden)")
        assert asked() == [normal, bill["address"]]
        assert page.text_content("#derivedAddress") == bill["address"]
        finish(page, "#btnSweep")
        assert_backup_key_spend(site, page, bill, "bill", ADDRESS_1, UTXO_SATS * 99 // 10_000)

        # The next key starts at its normal address again.
        page.click("text=Sweep Another")
        assert page.is_checked('input[value="segwit"]')

        # A link says which kind it is, so there is nothing to offer.
        page.goto(bill_link(site, bill, kind="segwit"))
        assert_bill_loaded(page, bill["private_key_wif"], "mainnet", "segwit")
        page.click("#btnDerive")
        page.click("#btnCheckBalance")
        page.wait_for_selector("#errorBox:not(.hidden)")
        assert not offer.is_visible(), "offered for a link"
        assert_no_key_left(site, page, bill)


BOTH_EMPTY = ("No coins at this address, and none at the second address of this key. Check that the network "
              'is right. If the coins were only just sent, wait a minute, then check again.')


def test_second_address_without_coins_changes_nothing(site):
    """Nothing there, or no answer: the page stays at the first address, as if it had not asked."""
    with site.page() as page:
        bill, _file, _name = backup_key_bill(page, site.base)
        first = page.evaluate("""hex => BitcoinCrypto.deriveSegwitAddressFromPrivkey(
            BitcoinCrypto.hexToBytes(hex), 'mainnet').address""", bill["private_key_hex"])
        offer, error = page.locator("#otherAddressOffer"), page.locator("#errorBox")
        # Everything signing uses, without showing it if a test fails
        remember = "() => { window.__before = JSON.stringify(state); }"
        unchanged = "() => window.__before === JSON.stringify(state)"

        def assert_first_address():
            page.wait_for_selector("#btnCheckBalance:not([disabled])")
            assert page.evaluate(unchanged), "something of the second address is left"
            assert page.inner_text("#derivedAddress").strip() == first, "the page shows the second address"
            assert offer.is_visible(), "the offer is gone"

        def look_at_both():
            page.fill("#wifInput", bill["private_key_wif"])
            page.check('input[value="segwit"]')
            page.click("#btnDerive")
            page.click("#btnCheckBalance")
            offer.wait_for()
            page.evaluate(remember)
            page.click("#btnOtherAddress")
            page.get_by_text(BOTH_EMPTY, exact=True).wait_for()
            assert_first_address()

        def last_asked():
            return [u.split("/")[5] for _m, u, _b in site.mempool if "/address/" in u][-1]

        # Coins arrive at the first address: an ordinary SegWit bill.
        look_at_both()
        site.funded.add(first)
        page.click("#btnCheckBalance")
        page.wait_for_selector("#cardStep3:not(.hidden)")
        assert last_asked() == first and not page.is_visible("#foundNote")
        finish(page, "#btnSweep")
        tip = UTXO_SATS * 99 // 10_000
        assert_broadcast(site, [(UTXO_SATS - tip - 142 * FEE_RATE, script(ADDRESS_1)),
                                (tip, script(DONATION_ADDRESS))])
        items, = witnesses(site.broadcasts()[0])
        assert len(items) == 2 and items[1] == bill["public_key_hex"], "not an ordinary SegWit spend"

        # Coins arrive at the second address: found through the offer, which is still there.
        page.click("text=Sweep Another")
        site.funded.clear()
        site.mempool.clear()
        look_at_both()
        site.funded.add(bill["address"])
        page.click("#btnCheckBalance")
        error.get_by_text("No coins found").wait_for()
        assert last_asked() == first
        page.click("#btnOtherAddress")
        page.wait_for_selector("#cardStep3:not(.hidden)")
        assert page.is_visible("#foundNote") and page.inner_text("#foundAddress").strip() == bill["address"]
        assert page.inner_text("#balanceDisplay").startswith("100,000 sats") and page.is_visible("#balanceDisplay")
        finish(page, "#btnSweep")
        assert_backup_key_spend(site, page, bill, "bill", ADDRESS_1, tip)

        # No answer at the second address, then a good one.
        page.click("text=Sweep Another")
        site.funded.clear()
        look_at_both()
        for fault in ("network", "server"):
            page.route(f"**/{bill['address']}/utxo", lambda route:
                       route.abort() if fault == "network" else route.fulfill(status=503))
            page.click("#btnOtherAddress")
            error.get_by_text("Request failed").wait_for()
            assert_first_address()
            page.unroute(f"**/{bill['address']}/utxo")
        logged = [p for p in site.problems if p.startswith("console error at") and bill["address"] in p]
        assert len(logged) == len(site.problems) == 2, "other errors than the two failed requests"
        site.problems.clear()
        site.funded.add(bill["address"])
        page.click("#btnOtherAddress")
        page.wait_for_selector("#cardStep3:not(.hidden)")

        # Overtaken by Start Over and by another link: the answer is dropped.
        for answer in ("coins", "failure"):
            for overtake in ("start over", "link"):
                page.goto("about:blank")
                page.goto(f"{site.base}/sweep.html")
                page.fill("#wifInput", bill["private_key_wif"])
                page.click("#btnDerive")
                page.click("#btnCheckBalance")
                offer.wait_for()
                held = []
                page.route(f"**/{bill['address']}/utxo", lambda route: held.append(route))
                page.click("#btnOtherAddress")
                wait_until_held(page, held)
                if overtake == "link":
                    page.goto(f"{site.base}/sweep.html#wif={WIF_2}&network=mainnet&type=segwit")
                    assert_bill_loaded(page, WIF_2, "mainnet", "segwit")
                else:
                    page.click("#cardStep2 button:has-text('Start Over')")
                    page.fill("#wifInput", WIF_2)
                page.click("#btnDerive")
                page.evaluate(remember)
                held[0].fallback() if answer == "coins" else held[0].abort()
                page.wait_for_selector("#btnCheckBalance:not([disabled])")
                assert page.evaluate(unchanged), f"{answer} after {overtake}: reached the next bill"
                assert page.inner_text("#derivedAddress").strip() == ADDRESS_2
                assert page.is_visible("#cardStep2") and not error.is_visible() and not offer.is_visible()
                page.unroute(f"**/{bill['address']}/utxo")
        assert len(site.problems) == 2 and all(bill["address"] in p for p in site.problems)
        site.problems.clear()
        assert_no_key_left(site, page, bill)


def test_answers_in_the_wrong_order(site):
    """Several requests at once: an old one neither frees the button nor mixes the two addresses.

    The button is disabled during a request, so the test starts the extra ones by calling the
    function behind it.
    """
    for late in ("coins", "failure"):
        with site.page() as page:
            bill, _file, _name = backup_key_bill(page, site.base)
            first = page.evaluate("""hex => BitcoinCrypto.deriveSegwitAddressFromPrivkey(
                BitcoinCrypto.hexToBytes(hex), 'mainnet').address""", bill["private_key_hex"])
            site.funded.clear()
            site.mempool.clear()
            held = []
            page.route("**/utxo", lambda route: held.append(route))
            check, offer = page.locator("#btnCheckBalance"), page.locator("#btnOtherAddress")

            def answer(route, coins):
                with page.expect_response(route.request.url):
                    route.fulfill(json=[{"txid": txid, "vout": 0, "value": UTXO_SATS} for txid in coins])
                page.wait_for_timeout(100)

            def assert_busy():
                assert check.is_disabled() and check.locator(".spinner").count() == 1, \
                    "an old answer freed the button during a newer request"

            page.fill("#wifInput", WIF_2)
            page.click("#btnDerive")
            check.click()
            wait_until_held(page, held)
            page.click("#cardStep2 button:has-text('Start Over')")
            page.fill("#wifInput", bill["private_key_wif"])
            page.click("#btnDerive")
            page.evaluate("() => { checkBalance(); }")
            wait_until_held(page, held, 2)
            answer(held[0], ["22" * 32])  # of the bill before
            assert_busy()
            page.evaluate("() => { checkBalance(); }")
            wait_until_held(page, held, 3)
            answer(held[1], [])
            assert_busy()
            offer.click()
            wait_until_held(page, held, 4)
            answer(held[3], [UTXO_TXID])  # the second address has coins
            page.wait_for_selector("#cardStep3:not(.hidden)")
            assert check.is_enabled() and check.text_content().strip() == "Check Balance"
            page.evaluate("() => { window.__before = JSON.stringify(state); }")
            if late == "coins":
                answer(held[2], ["33" * 32])  # the late one: coins at the first address
            else:
                held[2].abort()
                page.wait_for_timeout(300)
                assert len(site.problems) == 1 and first in site.problems.pop()
            same = page.evaluate("() => window.__before === JSON.stringify(state)")
            assert same, "a late answer for the first address changed the bill"
            assert page.text_content("#errorBox").startswith("No coins found") and not page.is_visible("#errorBox")
            finish(page, "#btnSweep")
            assert_backup_key_spend(site, page, bill, "bill", ADDRESS_1, UTXO_SATS * 99 // 10_000)


def test_hint_about_the_kind_only_after_a_choice_by_hand(site):
    """A link knows the kind of its bill, so the page does not send its owner to another one."""
    hint = 'If your bill has no backup key, press "Start Over" and choose "SegWit" instead.'
    with site.page() as page:
        bill, _file, _name = backup_key_bill(page, site.base)
        for link_kind, by_hand in (("segwit_backup", False), ("segwit", True), (None, True)):
            page.goto("about:blank")
            page.goto(bill_link(site, bill, kind=link_kind) if link_kind else f"{site.base}/sweep.html")
            page.fill("#wifInput", bill["private_key_wif"])
            page.check('input[value="segwit_backup"]')
            page.click("#btnDerive")
            page.click("#btnCheckBalance")
            page.wait_for_selector("#errorBox:not(.hidden)")
            said = page.inner_text("#errorBox")
            assert "No coins found" in said and (hint in said) == by_hand, f"link {link_kind}: {said}"


def test_balance_of_an_abandoned_bill_is_dropped(site):
    """Start Over during the request: the answer must not reach the next bill."""
    for name, start in (("sweep.html", None), ("recover.html", "file")):
        with site.page() as page, tempfile.TemporaryDirectory() as folder:
            bill, file, _name = backup_key_bill(page, site.base)
            site.funded.add(bill["address"])
            page.goto("about:blank")
            held = []
            page.route("**/utxo", lambda route: held.append(route))
            if start:
                page.goto(f"{site.base}/{name}")
                path = pathlib.Path(folder) / "file.json"
                path.write_text(json.dumps(file))
                import_file(page, path)
            else:
                page.goto(bill_link(site, bill))
                page.click("#btnDerive")
            page.click("#btnCheckBalance")
            wait_until_held(page, held)
            page.click("#cardStep2 >> text=Start Over")
            held[0].fallback()
            page.wait_for_selector("#btnCheckBalance:not([disabled])", state="attached")
            assert page.is_visible("#cardStep1") and page.evaluate("() => state.utxos.length") == 0


def test_wrong_kind_of_key_is_refused(site):
    network = "This key is for a test network. Choose that network."
    mainnet = "This key is for mainnet. Choose that network."
    flag = "This key cannot belong to a bill with a backup key. Check the key and the address type."
    after_offer = {
        flag: "This key cannot belong to a bill with a backup key, so there is no second address.",
        **{text: text + ' Press "Start Over" to go back.' for text in (network, mainnet)}}
    with site.page() as page:
        bill, _file, _name = backup_key_bill(page, site.base)
        wifs = page.evaluate("""hex => ['mainnet', 'testnet4'].flatMap(n => [true, false].map(c =>
            BitcoinCrypto.privateKeyToWif(BitcoinCrypto.hexToBytes(hex), c, n)))""", bill["private_key_hex"])
        for wif, chosen, message in ((wifs[0], "testnet4", mainnet), (wifs[2], "mainnet", network),
                                     (wifs[1], "mainnet", flag), (wifs[3], "testnet4", flag)):
            page.fill("#wifInput", wif)
            page.select_option("#networkSelect", chosen)
            page.check('input[value="segwit_backup"]')
            expect_alert(site, page, lambda: page.click("#btnDerive"), f"Error: {message}")
            assert page.is_visible("#cardStep1")
            # The same after the offer
            page.check('input[value="segwit"]')
            page.click("#btnDerive")
            page.click("#btnCheckBalance")
            page.click("#btnOtherAddress")
            page.get_by_text(after_offer[message], exact=True).wait_for()
            assert page.evaluate("() => state.addressType") == "segwit"
            page.click("#cardStep2 button:has-text('Start Over')")
        # A link that names another network than that of its key
        for wif, named, message in ((wifs[0], "testnet4", mainnet), (wifs[2], "mainnet", network)):
            page.goto("about:blank")
            page.goto(f"{site.base}/sweep.html#wif={wif}&network={named}&type=segwit_backup")
            expect_alert(site, page, lambda: page.click("#btnDerive"), f"Error: {message}")
            assert page.is_visible("#cardStep1")
        asked = [url for _m, url, _b in site.mempool if bill["address"] in url]
        assert not asked and not site.broadcasts()


def test_backup_file_takes_the_coins_back(site):
    for network, coins, destination in (("mainnet", 1, ADDRESS_1), ("mainnet", 3, P2WSH), ("testnet4", 1, None)):
        site.mempool.clear()
        site.coins = coins
        with site.page() as page, tempfile.TemporaryDirectory() as folder:
            bill, file, name = backup_key_bill(page, site.base, network)
            assert name == f"segwit_backup_key_{bill['address'][:12]}.json"
            right = file == {
                "warning": "Whoever has this file can take the coins on this bill.",
                "address": bill["address"], "network": network, "type": "segwit_backup",
                "segwit_backup_private_key_wif": bill["backup_private_key_wif"],
                "bill_public_key_hex": bill["public_key_hex"], "script_hex": bill["script_hex"],
                "private_descriptor": file["private_descriptor"]}
            assert right, "other fields in the backup file"
            clean = not any(bill[k] in json.dumps(file) for k in ("private_key_wif", "private_key_hex"))
            assert clean, "the backup file holds the bill's private key"

            path = pathlib.Path(folder) / name
            path.write_text(json.dumps(file, indent=2))
            page.goto(f"{site.base}/recover.html")
            page.fill("#backupWifInput", WIF_1)  # typed before: must play no part
            page.fill("#internalPubkeyInput", "11" * 32)
            import_file(page, path)
            page.wait_for_selector("#cardStep2:not(.hidden)")
            assert page.inner_text("#derivedAddress").strip() == bill["address"]
            assert page.inner_text("#addressNote").strip() == "This should match the address on the bill."
            assert page.input_value("#backupWifInput") == page.input_value("#internalPubkeyInput") == ""
            assert not [u for _m, u, _b in site.mempool if "/address/" in u], "asked without a press"
            site.funded.add(bill["address"])
            page.click("#btnCheckBalance")
            page.wait_for_selector("#cardStep3:not(.hidden)")
            page.wait_for_function("() => document.getElementById('feeRate').value === '2'")
            assert not page.is_visible("#scriptPathHint")
            page.evaluate(COUNT_SIGNATURES)
            page.fill("#destAddress", bill["address"])
            expect_alert(site, page, lambda: page.click("#btnRecover"),
                         "This is the address of the bill itself. Enter an address of your own wallet.")
            assert page.evaluate("() => window.__signed") == 0
            destination = destination or derive_segwit_address_from_privkey(
                wif_to_private_key(WIF_1)["private_key"], network)["address"]
            page.fill("#destAddress", destination)
            shown = page.inner_text("#feeAmount")
            page.click("#btnRecover")
            page.wait_for_selector("#cardResult:not(.hidden)")
            assert shown in page.inner_text("#resultBox"), "paid another fee than was shown"
            assert_backup_key_spend(site, page, bill, "backup", destination)
            assert_no_key_left(site, page, bill)
            prefix = "https://mempool.space/testnet4/" if network == "testnet4" else "https://mempool.space/api/"
            assert all(u.startswith(prefix) for m, u, _b in site.mempool if m == "POST" or "/address/" in u)


def test_changed_backup_file_is_refused(site):
    reasons = {
        "type": "its type is wrong", "network": "its network is not known",
        "backup key or network": "its backup key is not valid for its network",
        "backup key": "its backup key is not valid", "public key": "its public key is not valid",
        "script": "its script does not fit its keys", "address": "its address does not fit its keys",
        "descriptor": "its descriptor does not fit its keys"}

    def message(part):
        return f"This backup file is damaged or was changed: {reasons[part]}. Use another copy of the file."

    with site.page() as page, tempfile.TemporaryDirectory() as folder:
        bill, file, _name = backup_key_bill(page, site.base)
        other, other_file, _name = backup_key_bill(page, site.base)
        for b in (bill, other):
            site.funded.add(b["address"])
        uncompressed, test_wif = page.evaluate("""hex => [[false, 'mainnet'], [true, 'testnet4']].map(a =>
            BitcoinCrypto.privateKeyToWif(BitcoinCrypto.hexToBytes(hex), ...a))""", bill["backup_private_key_hex"])
        wif, public = "segwit_backup_private_key_wif", "bill_public_key_hex"
        bad_key = "backup key or network"
        flipped = ("02" if file[public][1] == "3" else "03") + file[public][2:]
        cases = [("type", v, "type") for v in ("segwit", "taproot", "Segwit_backup", None)]
        cases += [("network", v, bad_key) for v in ("testnet4", "regtest")]
        cases += [("network", v, "network") for v in ("constructor", "", None, ["mainnet"])]
        cases += [(wif, v, bad_key) for v in (uncompressed, test_wif, file[wif][:-1], 7, None, WIF_1[::-1])]
        cases += [(wif, v, "script") for v in (other_file[wif], WIF_1)]
        cases += [(wif, bill["private_key_wif"], "public key"), (wif, list(file[wif]), "backup key")]
        cases += [(public, v, "script") for v in (other_file[public], flipped)]
        cases += [(public, v, "public key") for v in (
            "02" + "00" * 31 + "05", file[public][2:], file[public].upper(), [file[public]], None,
            bill["backup_public_key_hex"])]
        for field, part in (("script_hex", "script"), ("address", "address"), ("private_descriptor", "descriptor")):
            cases += [(field, v, part) for v in (other_file[field], file[field][:-1], "<img src=x>", None)]
        cases += [("address", file["address"].upper(), "address")]
        # A regtest file on the public site
        _bill, regtest_file, _name = backup_key_bill(page, site.base, "regtest")

        page.goto(f"{site.base}/recover.html")
        page.wait_for_selector('#networkSelect option[value="regtest"]', state="detached")
        page.evaluate(COUNT_SIGNATURES)
        page.fill("#backupWifInput", "typed before")
        problem = page.locator("#importProblem")
        path = pathlib.Path(folder) / "file.json"
        secrets = [v for b in (bill, other) for k, v in b.items() if "private_key" in k]

        def refused(data, text):
            path.write_text(json.dumps(data))
            problem.evaluate("box => box.replaceChildren()")  # not the text of the case before
            import_file(page, path)
            page.wait_for_function("t => document.getElementById('importProblem').textContent === t", arg=text)
            assert problem.is_visible() and page.is_visible("#cardStep1")
            unchanged = page.input_value("#backupWifInput") == "typed before"
            assert unchanged, "a refused file changed a field"
            clean = page.evaluate("() => state.segwitBackup === null") \
                and not any(s in page.content() for s in secrets)
            assert clean, "something of a refused file was kept or shown"

        for field, value, part in cases:
            try:
                refused({**file, field: value}, message(part))
                if value is None:
                    refused({k: v for k, v in file.items() if k != field}, message(part))
            except Exception:
                raise AssertionError(f"{field}, for the reason '{part}': not refused as expected") from None
        refused(regtest_file, "This bill is for regtest, a local test network. Open this page from the "
                              "local test server, then import the file again.")

        assert page.evaluate("() => window.__signed") == 0
        assert not [u for _m, u, _b in site.mempool if "/address/" in u or u.endswith("/tx")]
        # The unchanged file is taken by the same page.
        path.write_text(json.dumps(file))
        import_file(page, path)
        page.wait_for_selector("#cardStep2:not(.hidden)")
        assert_no_key_left(site, page, bill, other)

        # And after it a Taproot bill, in the same tab
        page.click("text=Start Over")
        page.fill("#backupWifInput", WIF_1)
        page.fill("#internalPubkeyInput", "79be667ef9dcbbac55a06295ce870b07029bfcdb2dce28d959f2815b16f81798")
        page.click("#btnDerive")
        page.wait_for_selector("#cardStep2:not(.hidden)")
        assert page.inner_text("#derivedAddress").strip().startswith("bc1p")
        assert "original Taproot address" in page.inner_text("#addressNote")


# ── Making a SegWit bill with a separate backup key ─────────────────────────

CHOICE, TICK = "#segwitBackupOption", "#segwitBackupCheckbox"
# Which keys are made, what each bill is drawn with (not its key), and the texts on it
WATCH_GENERATOR = """() => {
    window.__made = [];
    window.__bills = [];
    window.__designs = [];
    for (const name of ['generateSegwitAddress', 'generateTaprootAddress', 'generateSegwitBackupAddress']) {
        const real = BitcoinCrypto[name];
        BitcoinCrypto[name] = (network, ...rest) => {
            window.__made.push([name, network]);
            return real(network, ...rest);
        };
    }
    const draw = BillGenerator.generateBillDataURL;
    BillGenerator.generateBillDataURL = (...args) => {
        window.__texts = [];
        window.__fills = [];
        window.__bills.push([args[3], args[4], args[5]]);  // type, tweaked, network
        window.__designs.push([args[6], new URL(args[0].src).pathname.split('/assets/')[1]]);
        return draw(...args);
    };
    const write = CanvasRenderingContext2D.prototype.fillText;
    CanvasRenderingContext2D.prototype.fillText = function (text, x, y, ...rest) {
        const size = this.measureText(text);
        window.__texts?.push({ text, font: this.font, left: x, right: x + size.width,
            top: y - size.actualBoundingBoxAscent, bottom: y + size.actualBoundingBoxDescent });
        return write.call(this, text, x, y, ...rest);
    };
    const fill = CanvasRenderingContext2D.prototype.fill;
    CanvasRenderingContext2D.prototype.fill = function (...args) {
        const { e, f } = this.getTransform();  // where a shape drawn around 0,0 is on the bill
        window.__fills?.push({ x: e, y: f, color: this.fillStyle });
        return fill.apply(this, args);
    };
}"""


def backup_key_made(network):
    """What make() returns for a bill with a separate backup key"""
    return ["generateSegwitBackupAddress", network], ["segwit_backup", False, network]


def open_watched(page, site, regtest=False):
    if regtest:  # offered only where the local server answers
        page.route(f"**{HEALTH_PROBE}", lambda r: r.fulfill(json={"status": "ok"}))
    with page.expect_response(lambda r: HEALTH_PROBE in r.url):
        page.goto(f"{site.base}/")
    if not regtest:
        page.wait_for_selector('#networkSelect option[value="regtest"]', state="detached")
    page.evaluate(WATCH_GENERATOR)


def make(page, button="#generateBtn"):
    """Press the button, wait for the bill, and return [key made, bill drawn]."""
    page.wait_for_selector("#generateBtn:not([disabled])")
    before = page.evaluate("() => window.__bills.length")
    page.click(button)
    page.wait_for_function("n => window.__bills.length === n + 1", arg=before)
    page.wait_for_selector("#generateBtn:not([disabled])")
    made, bills = page.evaluate("() => [window.__made, window.__bills]")
    assert len(made) == len(bills) == before + 1, "another number of keys than of bills"
    return made[-1], bills[-1]


def details_of(page):
    return dict(page.eval_on_selector_all("#walletDetails .detail-row", """rows => rows.map(r => [
        r.querySelector('.label').textContent.trim(), r.querySelector('.value').textContent.trim()])"""))


def test_choice_of_a_backup_key_after_every_switch(site):
    """It exists for SegWit on every network, off by default, and every switch of type or network clears it."""
    def state(page):
        return page.is_visible(CHOICE), page.is_checked(TICK)

    with site.page() as page:
        open_watched(page, site, regtest=True)
        assert page.input_value("#networkSelect") == "mainnet", "setup: another network at the start"
        assert state(page) == (True, False), "not offered for mainnet, or on by default"
        switches = {"mainnet": lambda: page.select_option("#networkSelect", "mainnet"),
                    "testnet4": lambda: page.select_option("#networkSelect", "testnet4"),
                    "regtest": lambda: page.select_option("#networkSelect", "regtest"),
                    "segwit": lambda: page.click("#optSegwit"), "taproot": lambda: page.click("#optTaproot")}
        for network in ("mainnet", "testnet4", "regtest"):
            for name, switch in switches.items():
                if name in (network, "segwit"):
                    continue  # no switch
                page.click("#optSegwit")
                switches[network]()
                assert state(page)[0], f"not offered for {network}"
                page.uncheck(TICK)
                page.check(TICK)
                switch()
                assert state(page) == (name != "taproot", False), f"{network}, then {name}"
                # Back again: still clear
                page.click("#optSegwit")
                switches[network]()
                assert state(page) == (True, False), f"{network}, {name} and back"
        # A click on the type that is chosen already is no switch.
        page.check(TICK)
        page.click("#optSegwit")
        assert state(page) == (True, True)
        # With Taproot its own choice is the only one.
        page.click("#optTaproot")
        assert page.is_visible("#backupOption") and not page.is_visible(CHOICE)

    # Regtest disappears from the list when the local server does not answer.
    with site.page() as page:
        probes = []
        page.route(f"**{HEALTH_PROBE}", lambda route: probes.append(route))
        page.goto(f"{site.base}/", wait_until="domcontentloaded")
        page.select_option("#networkSelect", "regtest")
        page.check(TICK)
        wait_until_held(page, probes)
        probes[0].continue_()
        page.wait_for_selector('#networkSelect option[value="regtest"]', state="detached")
        assert page.input_value("#networkSelect") == "mainnet" and state(page) == (True, False)


def test_choice_is_there_before_the_scripts(site):
    """The button below it must not move under a finger, and an early tick must count."""
    def button_top(page):
        return page.evaluate("() => document.getElementById('generateBtn').getBoundingClientRect().top + scrollY")

    def button(page):
        return page.evaluate("""() => {
            const button = document.getElementById('generateBtn');
            return [button.innerText.trim(), button.disabled, button.getBoundingClientRect().height];
        }""")

    for width, network in itertools.product((360, 390, 820, 1280), ("mainnet", "testnet4")):
        with site.page() as page:
            page.set_viewport_size({"width": width, "height": 800})
            scripts, probes, late = [], [], []
            page.route("**/js/*.js", lambda route: route.continue_() if late else scripts.append(route))
            page.route(f"**{HEALTH_PROBE}", lambda route: probes.append(route))
            page.goto(f"{site.base}/", wait_until="commit")
            page.wait_for_selector("#generateBtn", state="attached")
            wait_until_held(page, scripts)  # the page's own script comes after it, so it has not run
            page.evaluate("() => document.fonts.ready.then(() => null)")
            assert page.evaluate("() => typeof updateSegwitBackupOption") == "undefined", "setup: scripts ran"
            assert page.is_visible(CHOICE), "not offered before the scripts"
            early = button_top(page)
            label, disabled, height = button(page)
            assert (label, disabled) == ("Loading\u2026", True), "nothing says why a press does nothing yet"
            # Firefox would bring "disabled" back after a reload otherwise. This browser does not.
            assert page.get_attribute("#generateBtn", "autocomplete") == "off"
            page.select_option("#networkSelect", network)
            page.check(TICK)
            late.append(True)
            for route in scripts:
                route.continue_()
            page.wait_for_load_state("load")
            assert page.is_visible(CHOICE) and page.is_checked(TICK), f"{width}: the early tick was lost"
            assert button_top(page) == early, f"{width}: the button moved when the scripts ran"
            assert button(page) == ["Generate New Wallet", False, height], f"{width}: not ready, or another height"
            wait_until_held(page, probes)
            probes[0].continue_()
            page.wait_for_selector('#networkSelect option[value="regtest"]', state="detached")
            assert page.is_checked(TICK), f"{width}: the early tick was lost after the probe"
            assert button_top(page) == early, f"{width}: the button moved after the probe"
            page.evaluate(WATCH_GENERATOR)
            assert make(page) == backup_key_made(network), "another kind of bill than is shown"


def test_missing_script_is_told_on_the_button(site):
    """Without one of the three files no bill can be made, and the page must say so."""
    for name in ("bitcoin_crypto", "qr_generator", "bill_generator"):
        with site.page() as page:
            page.route(f"**/js/{name}.js", lambda route: route.fulfill(status=503))
            page.goto(f"{site.base}/")
            assert page.inner_text("#generateBtn").strip() == "Could not load. Reload the page.", name
            assert page.is_disabled("#generateBtn"), f"{name}: the button can be pressed"
            page.wait_for_function("() => document.getElementById('keyQuestionSpoken').textContent"
                                   " === 'Could not load. Reload the page.'")
            page.hover("#generateBtn", force=True)
            page.wait_for_timeout(300)  # past the transition
            ratio = contrast_of(page, "#generateBtn")
            assert ratio >= 4.5, f"{name}: the label is too faint, {ratio:.2f}"
            assert page.eval_on_selector("#generateBtn", "e => [getComputedStyle(e).transform,"
                   " getComputedStyle(e).boxShadow]") == ["none", "none"], f"{name}: lifts under the pointer"
            page.click("#optTaproot")  # the rest of the page still answers, without an error
            assert page.is_visible("#backupOption"), name
        logged = [p for p in site.problems if p.startswith("console error at") and f"/js/{name}.js: " in p and "503" in p]
        assert len(logged) == 1, f"{name}: {len(logged)} failed loads, expected 1"
        site.problems.remove(logged[0])


def test_choice_follows_a_restored_network(site):
    """A browser can restore the network after the scripts ran, without a change event, before "pageshow"."""
    with site.page() as page:
        # This browser restores it before the scripts, so the late restoring is played here. "pageshow" is real.
        page.add_init_script("""addEventListener('DOMContentLoaded', () => {
            document.getElementById('networkSelect').value = 'testnet4'; });""")
        # Without a local server the end of its probe would hide that "pageshow" was missed.
        page.route(f"**{HEALTH_PROBE}", lambda r: r.fulfill(json={"status": "ok"}))
        page.goto(f"{site.base}/")
        assert page.input_value("#networkSelect") == "testnet4", "setup: not restored"
        page.check(TICK)
        page.select_option("#networkSelect", "mainnet")
        assert not page.is_checked(TICK), "the tick for testnet4 was kept for mainnet"


def test_backup_key_bill_for_mainnet_only_when_ticked(site):
    refusal = ("Generation failed: A separate backup key is only available for SegWit bills on the networks "
               "in the list. Reload the page and try again.")
    ordinary = ["generateSegwitAddress", "mainnet"], ["segwit", False, "mainnet"]
    with site.page() as page:
        open_watched(page, site)
        # By the controls of the page
        assert make(page) == ordinary, "another kind without a choice"
        assert len(details_of(page)["Address"]) == 42
        page.check(TICK)
        assert make(page) == backup_key_made("mainnet")
        address = details_of(page)["Address"]
        assert address.startswith("bc1q") and len(address) == 62
        page.select_option("#networkSelect", "testnet4")
        page.check(TICK)
        page.select_option("#networkSelect", "mainnet")
        with page.expect_download():  # else the page asks before it replaces the bill with a backup key
            page.click(BACKUP_KEY)
        assert make(page, ".new-btn") == ordinary, "ticked for testnet4, then mainnet"

        # Past the controls: refused before a key is made
        for kind, network in (("taproot", "mainnet"), ("taproot", "testnet4"), ("segwit", ""), ("segwit", "testnet3"),
                              ("segwit", "signet"), ("segwit", "Mainnet"), ("segwit", "constructor")):
            page.evaluate("""([kind, network]) => {
                selectType(kind);
                const select = document.querySelector('#networkSelect');
                if (network && !select.querySelector(`[value="${network}"]`)) select.add(new Option(network, network));
                select.value = network;
                document.querySelector('#segwitBackupCheckbox').checked = true;
            }""", [kind, network])
            assert page.input_value("#networkSelect") == network, "setup: another network"
            made = page.evaluate("() => window.__made.length")
            page.wait_for_selector("#generateBtn:not([disabled])")
            expect_alert(site, page, lambda: page.click("#generateBtn"), refusal)
            assert page.evaluate("() => window.__made.length") == made, f"{kind}, {network}: a key was made"
            page.wait_for_selector("#generateBtn:not([disabled])")


def test_backup_key_bill_follows_the_choices_at_the_click(site):
    """Everything is switched while the bill picture still loads."""
    with site.page() as page:
        held = []
        page.route(PICTURE, lambda route: held.append(route))
        with page.expect_response(lambda r: HEALTH_PROBE in r.url):
            page.goto(f"{site.base}/", wait_until="domcontentloaded")
        page.evaluate(WATCH_GENERATOR)
        page.check(TICK)
        page.click("#generateBtn")
        page.select_option("#networkSelect", "testnet4")
        page.click("#optTaproot")
        assert_waiting(page)
        wait_until_held(page, held)
        held[0].continue_()
        page.wait_for_selector("#results.visible")
        assert page.evaluate("() => [window.__made, window.__bills]") == [[v] for v in backup_key_made("mainnet")]
        assert len(details_of(page)["Address"]) == 62
        assert_backup_buttons(page, BACKUP_KEY)


ONE_KEY_NOTICE = (
    "Security Notice: This wallet was generated using cryptographically secure random entropy. The private key "
    "shown above gives full control over any Bitcoin sent to the address. Never share the private key \u2014 anyone "
    "with access to it can spend the funds. Print the bill and store the private key securely. For maximum "
    "security, generate wallets on an offline/air-gapped computer.")
TWO_KEY_NOTICE = (
    "Security Notice: This wallet was generated using cryptographically secure random entropy. The private key "
    "on the bill and the backup key file each give full control over any Bitcoin sent to this address. Anyone "
    "who has one of them can spend the funds. Print the bill and store the private key securely. For maximum "
    "security, generate wallets on an offline/air-gapped computer.")


def security_notice(page):
    return " ".join(page.inner_text(".security-notice").split())


def test_backup_key_bill_and_its_file(site):
    for network in ("mainnet", "testnet4"):
        bill_and_its_file(site, network)


def bill_and_its_file(site, network):
    with site.page() as page, tempfile.TemporaryDirectory() as folder:
        asked = []
        page.on("request", lambda r: asked.append(f"{r.url} {r.post_data or ''}"))
        open_watched(page, site)
        page.select_option("#networkSelect", network)
        page.check(TICK)
        secrets, addresses = [], []
        for button in ("#generateBtn", ".new-btn"):  # the choice stays for another one
            assert make(page, button) == backup_key_made(network)
            assert_backup_buttons(page, BACKUP_KEY)
            assert security_notice(page) == TWO_KEY_NOTICE, "notice for a bill with two keys"
            rows = details_of(page)
            assert list(rows) == ["Address", "Address Type", "Private Key (WIF) — ON BILL", "Private Key (Hex)"]
            assert rows["Address Type"] == "SegWit (backup key)"

            paths = [save(page, BACKUP_KEY, folder) for _copy in range(2)]
            start = f"segwit_backup_key_{rows['Address'][:12]}"
            assert [p.name for p in paths] == [f"{start}.json", f"{start}_2.json"]
            assert paths[0].read_bytes() == paths[1].read_bytes()
            file = json.loads(paths[0].read_text())
            # What the code of the site computes from the key on the bill alone
            right = page.evaluate("""([wif, network]) => {
                const C = BitcoinCrypto;
                const d = C.deriveSegwitBackupFromBillKey(C.segwitBackupKeyFromWif(wif, network), network);
                return C.buildSegwitBackupFile(d.backupPrivkey, d.billPubkey, network);
            }""", [rows["Private Key (WIF) — ON BILL"], network])
            same = file == right and list(file) == list(right) and file["address"] == rows["Address"] \
                and file["network"] == network
            assert same, "the file does not belong to the key on the bill"
            bill_keys = [rows["Private Key (WIF) — ON BILL"], rows["Private Key (Hex)"]]
            clean = not any(key in paths[0].read_text() for key in bill_keys)
            assert clean, "the backup file holds the key of the bill"
            backup_keys = [file["segwit_backup_private_key_wif"],
                           wif_to_private_key(file["segwit_backup_private_key_wif"])["private_key"].hex()]
            hidden = not any(key in page.content() for key in backup_keys)
            assert hidden, "the page shows the backup key"
            secrets += bill_keys + backup_keys
            addresses.append(rows["Address"])
        assert len(set(addresses)) == 2

        # Another kind after it: nothing is left, on the page or in its files.
        for prepare, button in (
                (lambda: page.uncheck(TICK), SEGWIT_BACKUP), (lambda: page.click("#optTaproot"), None),
                (lambda: page.check("#backupCheckbox"), TAPROOT_BACKUP)):
            prepare()
            made, bill = make(page)
            assert made[0] != "generateSegwitBackupAddress" and bill[0] != "segwit_backup"
            assert_backup_buttons(page, button)
            assert security_notice(page) == ONE_KEY_NOTICE, "the notice of the bill before is left"
            kept = page.evaluate("() => JSON.stringify(currentWallet)") + page.content()
            if button:
                kept += save(page, button, folder).read_text()
            clean = not any(old in kept for old in secrets + addresses) and "backup_file" not in kept.split("<")[0]
            assert clean, "something of the bill before is left"
            assert "(backup key)" not in "".join(details_of(page).values())
            page.evaluate("() => downloadSegwitBackup()")  # must do nothing for another kind
        page.wait_for_load_state("networkidle")
        assert len(list(pathlib.Path(folder).iterdir())) == 6, "another number of files"
        leaked = any(secret in a for secret in secrets for a in asked)
        assert not leaked, "a request holds a key"
        assert not site.mempool, "the generator asked mempool.space for something"
        for secret in secrets:
            site.assert_never_sent(secret)


def test_texts_on_every_kind_of_bill(site):
    """Only the new kind has the two keys and where to collect. Its address fits its place, its key is unchanged."""
    note = ["collect.byteapps.com"]
    with site.page() as page:
        open_watched(page, site)
        kinds = (("segwit", lambda: page.click("#optSegwit")), ("segwit_backup", lambda: page.check(TICK)),
                 ("taproot", lambda: page.click("#optTaproot")), ("tweaked", lambda: page.check("#backupCheckbox")))
        layouts = page.evaluate("() => BillGenerator.LAYOUTS")
        cases = [(design, "mainnet") for design in DESIGNS] + [("genesis", "testnet4")]
        for (design, network), (kind, prepare) in itertools.product(cases, kinds):
            where = f"{design}, {network}, {kind}"
            choose(page, design)
            page.select_option("#networkSelect", network)
            prepare()
            make(page)
            if kind == "segwit_backup":
                with page.expect_download():  # else the page asks before the next bill
                    page.click(BACKUP_KEY)
            rows, drawn = details_of(page), page.evaluate("() => window.__texts")
            wif = next(v for k, v in rows.items() if k.endswith("ON BILL"))
            tweaked = kind == "tweaked"
            expected = (["(tweaked)"] * tweaked + note * (kind == "segwit_backup")
                        + [wif] + [" (tweaked)"] * tweaked + [rows["Address"], None])  # last: the time
            texts = [d["text"] for d in drawn]
            same = len(texts) == len(expected) and all(e in (None, t) for e, t in zip(expected, texts))
            assert same, f"{where}: other texts on the bill"
            layout = layouts[design]
            marks = layout["backupKeys"]
            keys = [k["color"] for k in page.evaluate("() => window.__fills")
                    if math.hypot(k["x"] - marks["x"], k["y"] - marks["y"]) < 20]
            if kind != "segwit_backup":
                assert not keys, f"{where}: has the keys of a backup key"
            else:
                assert keys == marks["colors"], f"{where}: not two keys in the colours of the design"
                line = next(d for d in drawn if d["text"] in note)
                code, place = layout["privkeyQr"], layout["backupAddress"]
                assert place["x1"] <= line["left"] and line["right"] <= place["x2"] + 0.5, f"{where}: too wide"
                assert line["top"] >= code["y2"] and marks["y"] - 30 >= code["y2"], f"{where}: over the key's code"
            box, address = layout["addressText"], drawn[-2]
            assert box["x1"] <= address["left"] and address["right"] <= box["x2"] - 12 + 0.5, \
                f"{where}: the address is too wide"
            assert ("Arial Narrow" in address["font"]) == (kind != "segwit"), f"{where}: lettering of the address"


def test_bills_with_a_backup_key_are_told_apart(site):
    """New bills show two keys, printed ones say words: the sweep page names both. The generator says where to collect."""
    with site.page() as page:
        page.goto(f"{site.base}/sweep.html")
        text = lambda selector: " ".join(page.locator(selector).text_content().split())
        choice = 'label:has(input[value="segwit_backup"])'
        assert text(choice) == "SegWit (backup key)", "the choice has another name"
        group = text('.form-group:has(input[value="segwit_backup"])')
        assert 'shows two keys, as pictured above, or says "SegWit (backup key)"' in group, "the hint at the choice"
        offer = text("#otherAddressOffer")
        assert 'show two keys or the words "SegWit (backup key)"?' in offer, "the offer of the second address"
        for where in (choice, "#otherAddressOffer"):
            keys = page.locator(f'{where} svg.two-keys[aria-hidden="true"] use[href="#twoKeys"]')
            assert keys.count() == 1, f"{where}: no picture of the keys"
        assert page.locator(f"{choice} svg.two-keys").bounding_box()["width"] >= 30, "the keys are not shown"
        assert page.locator("symbol#twoKeys path").count() == 2, "not two keys"

        paths = page.eval_on_selector_all("symbol#twoKeys path",
                                          "all => all.map(p => [p.getAttribute('transform'), p.getAttribute('d')])")

        page.goto(f"{site.base}/")
        keys = page.evaluate("() => KEY_SHAPE")  # the sweep page repeats its numbers
        shank, bow = keys["shank"], keys["bow"]
        join = round(bow["x"] + (bow["radius"] ** 2 - shank ** 2) ** 0.5, 2)
        for (transform, d), key in zip(paths, keys["pair"]):
            turn = f"translate({key['dx']} {key['dy']}) rotate({math.degrees(key['angle']):.2f})"
            point, points = [join, -shank], []
            for axis, value in re.findall(r"([HV])(-?[\d.]+)", d):
                point["HV".index(axis)] = float(value)
                points.append(list(point))
            same = transform == turn and points == keys["blade"] + [[join, shank]]
            assert same and f"A{bow['radius']} {bow['radius']} " in d and f"A{bow['hole']} {bow['hole']} " in d, \
                "the keys of the sweep page are not those of the bill"
        assert "with this site's sweep page" in text("#segwitBackupOption"), "the choice does not say where to collect"
        link = page.locator('#segwitBackupTell a[href="sweep.html"]')
        assert link.get_attribute("target") == "_blank", "the note has no link that keeps the bill"


# ── The backup key that was not downloaded ──────────────────────────────────

QUESTION = "#keyQuestion"
ASKERS = ("#generateBtn", ".new-btn")  # both buttons that replace the bill
GO_ON, CANCEL, DOWNLOAD = "#keyQuestionGoOn", "#keyQuestionCancel", "#keyQuestionDownload"
MAKE, AGAIN, STAY = "#keyQuestionMake", "#keyQuestionAgain", "#keyQuestionStay"  # after a download
TITLE = "The backup key of this bill is not downloaded yet."
TEXT = ("A new bill replaces this one, and its backup key is then gone for ever. You could no longer take "
        "the coins back: only whoever holds the bill could move them.")
LOOK = "Is the backup key file in your Downloads folder? Then move it somewhere safe."


def on_both_networks(test):
    """For real bitcoin, where it matters most, and for a test network."""
    @functools.wraps(test)
    def run(site):
        for network in ("mainnet", "testnet4"):
            try:
                test(site, network)
            except Exception as error:
                raise AssertionError(f"{network}: {error}") from error
    return run


def unsaved_bill(page, site, network):
    open_watched(page, site)
    page.select_option("#networkSelect", network)
    page.check(TICK)
    assert make(page) == backup_key_made(network)


def snapshot(page):
    """Everything about the bill: keys made, the bill in memory, what is shown of it."""
    return page.evaluate("""() => [window.__made.length, window.__bills.length, JSON.stringify(currentWallet),
        document.getElementById('billImage').src, document.getElementById('walletDetails').innerHTML]""")


def assert_unchanged(page, before):
    page.wait_for_timeout(200)  # a bill is made at once when its picture is loaded
    same = snapshot(page) == before
    assert same, "a key was made or the bill changed"


def focused(page, selector):
    return page.evaluate("s => document.activeElement === document.querySelector(s)", selector)


def assert_asked(page, button, downloaded=False):
    assert page.is_visible(QUESTION), "no question"
    shown = [MAKE, AGAIN, STAY] if downloaded else [DOWNLOAD, CANCEL, GO_ON]
    assert page.eval_on_selector_all(f"{QUESTION} button", """all => all.filter(b => b.offsetParent)
        .map(b => '#' + b.id)""") == shown, "other buttons, or another order"
    assert focused(page, AGAIN if downloaded else DOWNLOAD), "the focus is not in the question"
    words = " ".join(page.inner_text(QUESTION).split())
    assert words.startswith(LOOK if downloaded else f"{TITLE} {TEXT}"), "other words"
    assert "saved" not in words.lower(), "the page claims that a file was saved"
    assert page.inner_text("#keyQuestionSpoken") == (LOOK if downloaded else f"{TITLE} {TEXT}"), "not read out"
    group = page.get_by_role("group", name=LOOK if downloaded else TITLE)
    assert group.count() == 1, "not a group with this name"
    assert page.evaluate("""([question, button]) => {
        const q = document.querySelector(question), b = document.querySelector(button);
        const box = q.getBoundingClientRect();
        return (b.closest('.action-bar') || b).nextElementSibling === q
            && box.top >= 0 && box.bottom <= innerHeight + 1;
    }""", [QUESTION, button]), "the question is not at the button, or not in view"
    assert page.evaluate("s => getComputedStyle(document.querySelector(s)).scrollMarginTop", QUESTION) == "16px"
    for choice in shown:
        assert page.locator(choice).bounding_box()["height"] >= 44, f"{choice}: too low to press"


def disabled_at_once(page, button, replace):
    """Press the button; whether the button that replaces the bill is disabled at that moment."""
    return page.evaluate("""([button, replace]) => {
        document.querySelector(button).click();
        return document.querySelector(replace).disabled; }""", [button, replace])


def contrast_of(page, selector):
    """Of the text of an element, on the worst colour that the page has behind it (every stop of a gradient)."""
    return page.evaluate("""selector => {
        const rgba = c => { const v = c.match(/[\\d.]+/g).map(Number); return [v.slice(0, 3), v[3] ?? 1]; };
        const over = (under, [c, a]) => under.map((u, i) => c[i] * a + u * (1 - a));
        const layers = [];
        for (let e = document.querySelector(selector); e && e !== document.body; e = e.parentElement)
            layers.unshift(getComputedStyle(e));
        let backs = [[15, 52, 96]], unders = backs;
        for (const style of layers) {
            unders = backs;
            backs = backs.map(back => over(back, rgba(style.backgroundColor)));
            const stops = style.backgroundImage.match(/rgba?\\([^)]*\\)/g);
            if (stops) backs = backs.flatMap(back => stops.map(stop => over(back, rgba(stop))));
        }
        const light = c => c.map(v => v / 255).map(v => v <= 0.03928 ? v / 12.92 : ((v + 0.055) / 1.055) ** 2.4)
            .reduce((sum, v, i) => sum + v * [0.2126, 0.7152, 0.0722][i], 0);
        const style = getComputedStyle(document.querySelector(selector));
        const color = rgba(style.color)[0], o = Number(style.opacity);
        // A faded element lets what is under it through, its text as much as its background.
        return Math.min(...backs.map((back, i) => {
            const under = unders[i % unders.length];
            const [t, k] = [color, back].map(c => light(over(under, [c, o])));
            return (Math.max(t, k) + 0.05) / (Math.min(t, k) + 0.05);
        }));
    }""", selector)


@on_both_networks
def test_unsaved_backup_key_is_asked_about_first(site, network):
    with site.page() as page:
        page.set_viewport_size({"width": 360, "height": 700})
        unsaved_bill(page, site, network)
        assert not page.is_visible(QUESTION), "asked without a press"
        before = snapshot(page)
        for button in ASKERS:
            for stay in (lambda: page.click(CANCEL), lambda: page.keyboard.press("Escape")):
                page.click(button)
                assert_asked(page, button)
                assert_unchanged(page, before)
                stay()
                assert not page.is_visible(QUESTION), "the question stays open"
                assert page.inner_text("#keyQuestionSpoken") == ""
                assert focused(page, button), "the focus did not go back"
                assert_unchanged(page, before)
            # A double press asks once and makes nothing.
            page.dblclick(button)
            assert_asked(page, button)
            assert_unchanged(page, before)
            page.click(CANCEL)
            # The button that replaces the bill cannot be pressed at once, and shows it.
            assert disabled_at_once(page, button, GO_ON), "can be pressed as the question appears"
            assert float(page.eval_on_selector(GO_ON, "e => getComputedStyle(e).opacity")) < 0.6, \
                "does not look disabled"
            page.wait_for_selector(f"{GO_ON}:not([disabled])")
            assert_unchanged(page, before)
            assert contrast_of(page, GO_ON) >= 4.5, "too faint to read"
            looks = [page.eval_on_selector(b, "e => [getComputedStyle(e).color, getComputedStyle(e).borderColor]")
                     for b in (CANCEL, GO_ON)]
            assert looks[0][0] != looks[1][0] and looks[0][1] != looks[1][1], "a twin of Cancel"
            page.click(CANCEL)


@on_both_networks
def test_going_on_without_the_backup_key_makes_one_bill(site, network):
    """The choices on the page at that moment count, also when they were changed after the question."""
    other = "testnet4" if network == "mainnet" else "mainnet"
    for button in ASKERS:
        for change, expected in (
                (lambda page: None, backup_key_made(network)),
                (lambda page: page.click("#optTaproot"),
                 (["generateTaprootAddress", network], ["taproot", False, network])),
                (lambda page: page.select_option("#networkSelect", other),
                 (["generateSegwitAddress", other], ["segwit", False, other]))):
            with site.page() as page:
                unsaved_bill(page, site, network)
                old = shown_address(page)
                page.click(button)
                change(page)
                assert page.evaluate("() => window.__made.length") == 1, "a key before the answer"
                page.dblclick(GO_ON)
                page.wait_for_function("() => window.__bills.length === 2")
                page.wait_for_selector("#generateBtn:not([disabled])")
                made, bills = page.evaluate("() => [window.__made, window.__bills]")
                assert len(made) == len(bills) == 2, "a double press made two bills"
                assert (made[-1], bills[-1]) == expected, "another bill than was asked for"
                assert shown_address(page) != old and not page.is_visible(QUESTION)


@on_both_networks
def test_after_a_download_from_the_question(site, network):
    """The question stays and asks to look for the file. Nothing is replaced until the person says so."""
    for button in ASKERS:
        for choice in ("make", "again", "stay", "escape", "the same button"):
            with site.page() as page, tempfile.TemporaryDirectory() as folder:
                unsaved_bill(page, site, network)
                old = shown_address(page)
                page.click(button)
                with page.expect_download() as download:
                    assert disabled_at_once(page, DOWNLOAD, MAKE), "can be pressed as the question changes"
                assert download.value.suggested_filename == f"segwit_backup_key_{old[:12]}.json"
                assert_asked(page, button, downloaded=True)
                assert shown_address(page) == old and page.evaluate("() => window.__made.length") == 1
                if choice == "make":
                    page.dblclick(MAKE)
                    page.wait_for_function("() => window.__bills.length === 2")
                    page.wait_for_selector("#generateBtn:not([disabled])")
                    assert page.evaluate("() => window.__made.length") == 2, "a double press made two bills"
                    assert shown_address(page) != old and not page.is_visible(QUESTION)
                    continue
                if choice == "again":
                    file = json.loads(save(page, AGAIN, folder).read_text())
                    assert file["address"] == old, "the file is for another bill"
                    assert [p.name for p in pathlib.Path(folder).iterdir()] == [
                        f"segwit_backup_key_{old[:12]}_2.json"]
                    assert_asked(page, button, downloaded=True)
                    page.click(STAY)
                elif choice == "stay":
                    page.click(STAY)
                elif choice == "escape":
                    page.keyboard.press("Escape")
                if choice != "the same button":
                    assert not page.is_visible(QUESTION) and focused(page, button), "not closed, or no focus back"
                    assert shown_address(page) == old
                assert make(page, button) == backup_key_made(network), "asked again after the download"
                assert not page.is_visible(QUESTION)
                # The next bill has another key, which was not downloaded.
                page.click(button)
                assert_asked(page, button)


@on_both_networks
def test_no_question_after_a_download_under_the_bill(site, network):
    for button in ASKERS:
        for open_first in (False, True):
            with site.page() as page, tempfile.TemporaryDirectory() as folder:
                unsaved_bill(page, site, network)
                old = shown_address(page)
                if open_first:
                    page.click(button)
                assert json.loads(save(page, BACKUP_KEY, folder).read_text())["address"] == old
                assert not page.is_visible(QUESTION), "a question after this download"
                assert make(page, button) == backup_key_made(network) and not page.is_visible(QUESTION)


@on_both_networks
def test_download_that_fails_does_not_count(site, network):
    for button in (DOWNLOAD, BACKUP_KEY):
        with site.page() as page, tempfile.TemporaryDirectory() as folder:
            unsaved_bill(page, site, network)
            page.click(".new-btn")
            page.evaluate("""() => { window.__Blob = Blob;
                window.Blob = function () { throw new Error('no room for a file'); }; }""")
            with page.expect_event("pageerror"):
                page.click(button)
            assert site.problems == ["page error: no room for a file"]
            site.problems.clear()
            assert page.evaluate("() => !currentWallet.keyCopies"), "counted as a download"
            assert warns(page), "no question before leaving any more"
            assert page.is_visible(DOWNLOAD) and not page.is_visible(MAKE), "the question changed"
            page.click(CANCEL)
            page.click(".new-btn")
            assert_asked(page, ".new-btn")
            page.evaluate("() => { window.Blob = window.__Blob; }")
            path = save(page, button, folder)
            assert path.name == f"segwit_backup_key_{shown_address(page)[:12]}.json", "counted before"


@on_both_networks
def test_failed_new_bill_keeps_the_old_one_and_its_question(site, network):
    with site.page() as page, tempfile.TemporaryDirectory() as folder:
        unsaved_bill(page, site, network)
        before = snapshot(page)[2:]
        page.evaluate("""() => { window.__draw = BillGenerator.generateBillDataURL;
            BillGenerator.generateBillDataURL = () => { throw new Error('no picture'); }; }""")
        for button in ASKERS:
            page.click(button)
            expect_alert(site, page, lambda: page.click(GO_ON), "Generation failed: no picture")
            page.wait_for_selector("#generateBtn:not([disabled])")
            assert snapshot(page)[2:] == before, "the bill, its picture or its details changed"
            assert warns(page), "no question before leaving any more"
            page.click(button)
            assert_asked(page, button)
            page.click(CANCEL)
        file = json.loads(save(page, BACKUP_KEY, folder).read_text())
        assert file["address"] == shown_address(page), "the file is for another bill than is shown"


@on_both_networks
def test_held_enter_does_not_run_through_the_question(site, network):
    with site.page() as page:
        unsaved_bill(page, site, network)
        downloads = []
        page.on("download", downloads.append)

        def hold(times=5):
            for _ in range(times):  # the second and later ones are repeats
                page.keyboard.down("Enter")
            page.keyboard.up("Enter")
            page.wait_for_timeout(300)

        page.focus(".new-btn")
        hold()
        assert not downloads, "the held key pressed a button in the question"
        assert_asked(page, ".new-btn")
        hold()  # on the download button
        assert len(downloads) == 1, f"{len(downloads)} downloads from one held key"
        assert_asked(page, ".new-btn", downloaded=True)
        page.wait_for_selector(f"{MAKE}:not([disabled])")
        page.focus(MAKE)
        page.keyboard.down("Enter")
        page.wait_for_function("() => window.__bills.length === 2")
        page.keyboard.up("Enter")


@on_both_networks
def test_recovery_link_of_the_note_keeps_the_bill(site, network):
    with site.page() as page:
        unsaved_bill(page, site, network)
        before = snapshot(page)
        with page.expect_popup() as popup:
            page.click("#segwitBackupNote a")
        other = popup.value
        other.wait_for_load_state("networkidle")
        assert other.url == f"{site.base}/recover.html"
        assert other.evaluate("() => window.opener === null"), "the new tab can reach the bill"
        other.close()
        assert page.url == f"{site.base}/"
        assert_unchanged(page, before)


OLD_LEAD = "Download the backup key now: this page does not show it."
NEW_LEAD = "This page does not show the backup key: keep the file."


def top_links(page):
    """[target, rel] of each link at the top"""
    return page.eval_on_selector_all(".nav-links a", "all => all.map(a => [a.target, a.rel])")


@on_both_networks
def test_note_and_top_links_follow_the_download(site, network):
    new_tab, same_tab = [["_blank", "noopener"]] * 4, [["", ""]] * 4
    for download in (DOWNLOAD, BACKUP_KEY):  # in the question, and under the bill
        with site.page() as page:
            open_watched(page, site)
            assert top_links(page) == same_tab, "before a bill"
            page.select_option("#networkSelect", network)
            make(page)
            assert top_links(page) == same_tab, "ordinary bill"
            page.check(TICK)
            for _bill in range(2):  # the second one starts over
                make(page)
                assert top_links(page) == new_tab, "a top link would leave the bill"
                assert page.inner_text("#segwitBackupNote strong") == OLD_LEAD
                before = snapshot(page)
                with page.expect_popup() as popup:
                    page.click(".nav-links >> text=Sweep Funds")
                popup.value.wait_for_load_state("networkidle")
                assert popup.value.url == f"{site.base}/sweep.html"
                popup.value.close()
                assert_unchanged(page, before)
                if download == DOWNLOAD:
                    page.click(".new-btn")
                with page.expect_download():
                    page.click(download)
                assert top_links(page) == same_tab, "not as before after the download"
                assert page.inner_text("#segwitBackupNote strong") == NEW_LEAD
                if download == DOWNLOAD:
                    page.click(STAY)
            page.uncheck(TICK)
            make(page)
            assert top_links(page) == same_tab, "another kind after it"
    with site.page() as page:  # replaced without the download
        unsaved_bill(page, site, network)
        page.uncheck(TICK)
        page.click(".new-btn")
        page.click(GO_ON)
        page.wait_for_function("() => window.__bills.length === 2")
        assert top_links(page) == same_tab, "another kind in its place"


@on_both_networks
def test_no_question_for_other_kinds(site, network):
    with site.page() as page:
        open_watched(page, site)
        page.select_option("#networkSelect", network)
        page.check(TICK)  # chosen, but no bill yet
        page.uncheck(TICK)
        for prepare in (lambda: None, lambda: page.click("#optTaproot"), lambda: page.check("#backupCheckbox")):
            prepare()
            for button in ("#generateBtn", ".new-btn", "#generateBtn"):
                make(page, button)
                assert not page.is_visible(QUESTION)
        # The new choice alone asks nothing: the bill on the page counts.
        page.click("#optSegwit")
        page.check(TICK)
        assert make(page, ".new-btn") == backup_key_made(network) and not page.is_visible(QUESTION)


def warns(page):
    """Whether the page asks the browser to ask before it is left."""
    return page.evaluate("""() => {
        const e = new Event('beforeunload', { cancelable: true });
        window.dispatchEvent(e);
        return e.defaultPrevented; }""")


@on_both_networks
def test_leave_question_only_while_the_backup_key_is_unsaved(site, network):
    def reload_asks(page):
        """Try to reload and stay; True if the browser asked."""
        asked = []
        page.remove_listener("dialog", site._on_dialog)
        page.once("dialog", lambda d: (asked.append(d.type), d.dismiss()))
        page.evaluate("() => { window.__same = true; setTimeout(() => location.reload(), 0); }")
        if not asked:
            page.wait_for_timeout(700)
        stayed = page.evaluate("() => window.__same === true")
        assert asked in ([], ["beforeunload"]) and stayed == bool(asked), "another dialog"
        page.on("dialog", site._on_dialog)
        return bool(asked)

    with site.page() as page:
        open_watched(page, site)
        page.select_option("#networkSelect", network)
        assert not warns(page), "before a bill"
        make(page)
        assert not warns(page), "ordinary SegWit bill"
        page.check(TICK)
        make(page)
        assert warns(page) and reload_asks(page), "no question before leaving"
        page.click(".new-btn")
        page.click(CANCEL)
        assert warns(page), "gone after Cancel"
        with page.expect_download():
            page.click(BACKUP_KEY)
        assert not warns(page) and not reload_asks(page), "asked after the download"
    for prepare in (lambda page: page.uncheck(TICK), lambda page: page.click("#optTaproot")):
        with site.page() as page:
            unsaved_bill(page, site, network)
            prepare(page)
            assert warns(page), "the bill on the page is still unsaved"
            page.click(".new-btn")
            page.click(GO_ON)
            page.wait_for_function("() => window.__bills.length === 2")
            assert not warns(page) and not reload_asks(page), "asked for another kind of bill"


@on_both_networks
def test_backup_key_question_by_keyboard(site, network):
    with site.page() as page:
        unsaved_bill(page, site, network)
        for button in ASKERS:
            before = snapshot(page)
            page.focus(button)
            page.keyboard.press("Enter")
            assert_asked(page, button)
            page.wait_for_selector(f"{GO_ON}:not([disabled])")
            page.keyboard.press("Tab")
            assert focused(page, CANCEL)
            assert page.evaluate("() => getComputedStyle(document.activeElement).outlineStyle") == "solid", \
                "the focus cannot be seen"
            page.keyboard.press("Tab")
            assert focused(page, GO_ON)
            page.keyboard.press("Shift+Tab")
            page.keyboard.press("Enter")
            assert not page.is_visible(QUESTION) and focused(page, button)
            assert_unchanged(page, before)
        page.keyboard.press("Enter")  # still on Generate Another
        page.wait_for_selector(f"{GO_ON}:not([disabled])")
        page.keyboard.press("Tab")
        page.keyboard.press("Tab")
        page.keyboard.press("Enter")
        page.wait_for_function("() => window.__bills.length === 2")
        assert focused(page, ".new-btn"), "the focus did not go back"


PICTURE = "**/assets/bills/genesis.png"
NO_PICTURE = ("Generation failed: The bill picture could not be loaded, so no wallet was made. "
              "Check your connection and try again.")


def open_generator(page, site, on_picture):
    """Open the generator with the bill picture handled by on_picture; count the keys made."""
    page.route(PICTURE, on_picture)
    # The picture holds back the load event, so do not wait for it.
    with page.expect_response(lambda r: HEALTH_PROBE in r.url):
        page.goto(f"{site.base}/", wait_until="domcontentloaded")
    page.evaluate("""() => {
        window.__made = [];
        window.__bills = [];
        for (const name of ['generateSegwitAddress', 'generateTaprootAddress']) {
            const original = BitcoinCrypto[name];
            BitcoinCrypto[name] = (network, backup) => {
                window.__made.push([name, network, !!backup]);
                return original(network, backup);
            };
        }
        const draw = BillGenerator.generateBillDataURL;
        BillGenerator.generateBillDataURL = (...args) => {
            window.__bills.push([args[3], args[4], args[5]]);  // type, tweaked, network
            return draw(...args);
        };
    }""")


def wait_until_held(page, held, count=1):
    for _ in range(100):
        if len(held) >= count:
            return
        page.wait_for_timeout(50)
    raise AssertionError(f"picture asked for {len(held)} times, expected {count}")


def assert_waiting(page):
    page.wait_for_timeout(200)
    assert page.evaluate("() => window.__made") == [], "key made before the picture arrived"
    assert page.is_disabled("#generateBtn"), "button not disabled during the wait"
    assert not page.is_visible("#results")


def assert_one_bill(page, made, bill):
    page.wait_for_selector("#results.visible")
    page.wait_for_selector("#generateBtn:not([disabled])")
    assert page.evaluate("() => window.__made") == [made]
    assert page.evaluate("() => window.__bills") == [bill]
    assert page.evaluate("""() => {
        const img = document.getElementById('billImage');
        return img.src.startsWith('data:image') && img.decode().then(() => img.naturalWidth > 1000);
    }"""), "no bill image"


def expect_failure(site, page, act):
    """Run act(); the page must report the missing picture, and make and show nothing."""
    with page.expect_event("dialog"):
        act()
    page.wait_for_selector("#generateBtn:not([disabled])")
    assert site.problems.count(f"alert: {NO_PICTURE}") == 1, "wrong message"
    site.problems.remove(f"alert: {NO_PICTURE}")
    assert page.evaluate("() => window.__made") == [], "key made without a picture"
    assert not page.is_visible("#results")


def test_early_click_waits_for_the_picture(site):
    def height(page, button):
        return page.eval_on_selector(button, "e => e.getBoundingClientRect().height")

    with site.page() as page:
        held = []
        open_generator(page, site, lambda route: held.append(route))
        page.wait_for_selector("#generateBtn:not([disabled])")
        ready = height(page, "#generateBtn")
        page.dblclick("#generateBtn")
        assert_waiting(page)
        assert height(page, "#generateBtn") == ready, "another height while generating"
        wait_until_held(page, held)
        held[0].continue_()
        assert_one_bill(page, ["generateSegwitAddress", "mainnet", False],
                        ["segwit", False, "mainnet"])


    with site.page() as page:  # the faucet's button shows a spinner too
        held = []
        page.route(f"**{HEALTH_PROBE}", lambda route: route.fulfill(json={"status": "ok"}))
        page.route("**/api/faucet", lambda route: held.append(route))
        page.goto(f"{site.base}/faucet.html", wait_until="networkidle")
        ready = height(page, "#fundBtn")
        page.fill("#addressInput", ADDRESS_1)
        page.click("#fundBtn")
        wait_until_held(page, held)
        assert height(page, "#fundBtn") == ready, "faucet: another height while funding"
        held[0].fulfill(json={"txid": BROADCAST_TXID, "address": ADDRESS_1, "amount_btc": "1.0",
                              "amount_sat": 100_000_000})
        page.wait_for_selector("#resultCard.visible")


def test_double_click_makes_one_wallet(site):
    with site.page() as page:
        open_generator(page, site, lambda route: route.continue_())
        page.wait_for_load_state("load")
        page.dblclick("#generateBtn")
        assert_one_bill(page, ["generateSegwitAddress", "mainnet", False],
                        ["segwit", False, "mainnet"])
        page.click(".new-btn")
        page.wait_for_function("() => window.__made.length === 2")


def test_choices_changed_during_the_wait(site):
    """The bill, the details and the recovery file all follow the choices at the click."""
    with site.page() as page:
        held = []
        open_generator(page, site, lambda route: held.append(route))
        page.click("#optTaproot")
        page.check("#backupCheckbox")
        page.select_option("#networkSelect", "testnet4")
        page.click("#generateBtn")
        page.click("#optSegwit")  # also clears the backup box
        page.select_option("#networkSelect", "mainnet")
        assert_waiting(page)
        wait_until_held(page, held)
        held[0].continue_()
        assert_one_bill(page, ["generateTaprootAddress", "testnet4", True],
                        ["taproot", True, "testnet4"])
        address = page.inner_text("#walletDetails .detail-row:first-child .value").strip()
        assert address.startswith("tb1p"), "address does not match the choices"
        with page.expect_download() as download:
            page.click("#downloadBackupBtn")
        recovery = json.loads(pathlib.Path(download.value.path()).read_text())
        assert recovery["network"] == "testnet4", "recovery file names another network"


def test_network_option_removed_during_the_wait(site):
    """Regtest clicked before the server probe ends: never silently a mainnet wallet."""
    with site.page() as page:
        probes, held = [], []
        page.route(f"**{HEALTH_PROBE}", lambda route: probes.append(route))
        page.route(PICTURE, lambda route: held.append(route))
        page.goto(f"{site.base}/", wait_until="domcontentloaded")
        page.select_option("#networkSelect", "regtest")
        page.click("#generateBtn")
        wait_until_held(page, probes)
        probes[0].continue_()
        page.wait_for_selector('#networkSelect option[value="regtest"]', state="detached")
        wait_until_held(page, held)
        held[0].continue_()
        page.wait_for_selector("#results.visible")
        address = page.inner_text("#walletDetails .detail-row:first-child .value").strip()
        assert address.startswith("bcrt1q"), "wallet is for another network than was chosen"


def test_failed_picture_makes_no_wallet(site):
    with site.page() as page:
        broken = [True]
        open_generator(page, site, lambda route:
                       route.fulfill(status=503) if broken[0] else route.continue_())
        page.wait_for_load_state("load")
        expect_failure(site, page, lambda: page.click("#generateBtn"))
        # Chrome logs each failed load: the one with the page and the one by the click.
        logged = [p for p in site.problems if p.startswith("console error at")
                  and "/assets/bills/genesis.png: " in p and "503" in p]
        assert len(logged) == 2, f"{len(logged)} failed loads, expected 2"
        for problem in logged:
            site.problems.remove(problem)

        broken[0] = False
        page.click("#generateBtn")
        assert_one_bill(page, ["generateSegwitAddress", "mainnet", False],
                        ["segwit", False, "mainnet"])


def test_picture_that_never_arrives(site):
    with site.page() as page:
        held = []
        page.clock.install()
        open_generator(page, site, lambda route: held.append(route))
        page.click("#generateBtn")
        assert_waiting(page)
        page.clock.fast_forward(25_000)
        assert_waiting(page)
        expect_failure(site, page, lambda: page.clock.fast_forward(5_000))

        page.click("#generateBtn")
        # Chrome may join the new load to the one still open, so release whatever it asked for.
        page.wait_for_timeout(200)
        for route in held:
            route.continue_()
        assert_one_bill(page, ["generateSegwitAddress", "mainnet", False],
                        ["segwit", False, "mainnet"])


def test_top_links_do_not_move_and_show_the_faucet_only_with_the_server(site):
    faucet = '.nav-links a[href="faucet.html"]'

    def below(page):  # the top of what follows the links
        return page.evaluate(
            "() => document.querySelector('.nav-links').nextElementSibling.getBoundingClientRect().top + scrollY")

    for name, ok in itertools.product(("index.html", "sweep.html", "recover.html", "donate.html"), (False, True)):
        with site.page() as page:
            page.set_viewport_size({"width": 390, "height": 800})
            probes = []
            page.route(f"**{HEALTH_PROBE}", lambda route: probes.append(route))
            page.goto(f"{site.base}/{name}", wait_until="domcontentloaded")
            wait_until_held(page, probes)
            assert not page.is_visible(faucet), f"{name}: offered before the server has answered"
            early = below(page)
            with page.expect_response(lambda r: HEALTH_PROBE in r.url):
                if ok:
                    probes[0].fulfill(json={"status": "ok"})
                else:
                    probes[0].continue_()  # the static host has no such address
            assert all(h < 25 for h in page.eval_on_selector_all(
                ".nav-links a", "all => all.map(a => a.getBoundingClientRect().height)")), f"{name}: a link breaks"
            if ok:
                page.wait_for_selector(faucet, state="visible")
            else:
                page.wait_for_timeout(200)  # the page has handled the answer
                assert not page.is_visible(faucet), f"{name}: offered without a server"
                assert below(page) == early, f"{name}: the page moved by {below(page) - early} px"


def test_filled_buttons_have_readable_text(site):
    """Dark text on every filled orange, green and blue surface, also under the pointer."""
    filled = {
        "index.html": ["#generateBtn", ".badge-segwit", ".badge-taproot",
                       "#results .download-btn:not([id])", "#downloadBackupBtn", "#downloadSegwitBackupBtn",
                       "#keyQuestionDownload", "#keyQuestionMake"],
        "sweep.html": ["#btnDerive", "#btnCheckBalance", "#btnSweep", ".fee-preset.active", ".tip-preset.active"],
        "recover.html": ["#btnDerive", "#btnCheckBalance", "#btnRecover"],
        "faucet.html": ["#fundBtn"],
    }
    # Everything is shown at once: only the colours matter here.
    show = """.results, .hidden, .card, #keyQuestion, #keyQuestionDone, #feeRateBody, #tipBody
        { display: block !important; } .download-btn { display: inline-flex !important; }
        * { transition: none !important; }"""
    for name, selectors in filled.items():
        with site.page() as page:
            page.goto(f"{site.base}/{name}")
            page.wait_for_load_state("networkidle")
            page.add_style_tag(content=show)
            page.evaluate("""() => {
                document.querySelectorAll('[hidden]').forEach(e => e.hidden = false);
                document.querySelector('.fee-preset')?.classList.add('active');
                // A disabled button is faded on purpose, and sweep and recover disable theirs with no amount.
                document.querySelectorAll('button').forEach(b => b.disabled = false);
            }""")
            for selector in selectors:
                for state in ("normal", "under the pointer"):
                    page.mouse.move(0, 0)
                    if state != "normal":
                        page.hover(selector)
                    ratio = contrast_of(page, selector)
                    assert ratio >= 4.5, f"{name} {selector} {state}: {ratio:.2f}"
                # A spinner that takes the place of the text has to be seen as well.
                if selector.startswith(("#btn", "#fund", "#generate")):
                    spinner, back = page.eval_on_selector(selector, """button => {
                        const own = button.querySelector('.spinner');
                        const spinner = own || button.appendChild(document.createElement('div'));
                        spinner.className = 'spinner';
                        const color = getComputedStyle(spinner).borderTopColor;
                        if (!own) spinner.remove();
                        return [color, getComputedStyle(button).color];
                    }""")
                    assert spinner == back, f"{name} {selector}: spinner {spinner}, text {back}"
            if name == "index.html":  # outlined, so its orange text stays
                assert page.eval_on_selector("#downloadBillKeyBtn", "e => getComputedStyle(e).color") \
                    == "rgb(247, 147, 26)"


def test_taproot_address_keeps_a_margin_on_the_bill(site):
    """The widest and narrowest letters an address can have, and made ones, on the drawn canvas of each design."""
    with site.page() as page:
        page.goto(f"{site.base}/")
        for design in DESIGNS:
            box, drawn = page.evaluate("""([wif, design]) => {
                const drawn = [];
                const original = CanvasRenderingContext2D.prototype.fillText;
                const addresses = ['bc1p' + 'm'.repeat(58), 'bc1p' + 'w'.repeat(58), 'bcrt1p' + 'm'.repeat(58),
                                   'bc1p' + 'l'.repeat(58)];
                for (const network of ['mainnet', 'testnet4', 'regtest'])
                    for (let i = 0; i < 3; i++)
                        addresses.push(BitcoinCrypto.generateTaprootAddress(network, false).address);
                CanvasRenderingContext2D.prototype.fillText = function (text, ...rest) {
                    if (addresses.includes(text)) drawn.push([rest[0], this.measureText(text).width]);
                    return original.call(this, text, ...rest);
                };
                for (const address of addresses)
                    BillGenerator.generateBillOnCanvas(document.createElement('canvas'),
                        document.createElement('canvas'), address, wif, 'taproot', false, 'mainnet', design);
                CanvasRenderingContext2D.prototype.fillText = original;
                return [BillGenerator.LAYOUTS[design].addressText, drawn];
            }""", [WIF_1, design])
            assert len(drawn) == 13, f"{design}: {len(drawn)} addresses drawn"
            for left, width in drawn:
                before, after = left - box["x1"], box["x2"] - (left + width)
                # A left-aligned line begins where its box does: the picture keeps the room before it.
                ok = abs(before) < 0.5 if box["align"] == "left" else before >= 12
                assert ok and after >= 12, f"{design}: margins of {before:.1f} and {after:.1f} px"


# ── The choice of a bill design ─────────────────────────────────────────────

# Written here again on purpose: ids and names are part of the page.
DESIGNS = {"genesis": "Genesis note", "cypherpunk": "Cypherpunk banknote", "terminal": "Terminal"}


def choose(page, design):
    page.get_by_role("radio", name=DESIGNS[design], exact=True).check()


def chosen(page):
    return page.eval_on_selector_all('input[name="billDesign"]', "all => all.filter(r => r.checked).map(r => r.value)")


def pictures_asked(site):
    """The big pictures the static host was asked for, in order"""
    return [pathlib.PurePosixPath(t).stem for t in site.served if re.search(r"/assets/bills/\w+\.png", t)]


def test_genesis_is_chosen_and_only_its_picture_is_loaded(site):
    with site.page() as page:
        open_watched(page, site)
        page.wait_for_load_state("networkidle")
        assert chosen(page) == ["genesis"], "Genesis note is not the choice at first"
        offered = page.evaluate("() => [BillGenerator.DESIGNS.map(d => [d.id, d.name]), BillGenerator.DEFAULT_DESIGN]")
        assert offered == [[[i, n] for i, n in DESIGNS.items()], "genesis"], "the page offers other designs"
        assert page.get_by_role("group", name="Bill Design").get_by_role("radio").count() == 3
        cards = page.eval_on_selector_all(".design-card", """all => all.map(c => [c.querySelector('input').value,
            c.innerText.trim(), c.querySelector('img').getAttribute('src'), c.querySelector('img').naturalWidth])""")
        assert cards == [[i, n, f"assets/bills/{i}-small.jpg", 640] for i, n in DESIGNS.items()], f"cards: {cards}"
        assert pictures_asked(site) == ["genesis"], f"pictures loaded with the page: {pictures_asked(site)}"


def test_each_design_draws_its_own_bill(site):
    """Its picture is asked for at the choice, once. A bill that is shown stays, and no key is made by a choice."""
    with site.page() as page:
        open_watched(page, site)
        for n, design in enumerate(("cypherpunk", "terminal", "genesis"), 1):
            shown = page.get_attribute("#billImage", "src")
            made = page.evaluate("() => window.__made.length")
            if design != "genesis":
                with page.expect_response(f"**/assets/bills/{design}.png"):
                    choose(page, design)
            else:
                choose(page, design)
            assert page.evaluate("() => window.__made.length") == made, f"{design}: the choice made a key"
            assert page.get_attribute("#billImage", "src") == shown, f"{design}: the choice changed the bill"
            make(page)
            drawn = page.evaluate("() => window.__designs")
            assert len(drawn) == n and drawn[-1] == [design, f"bills/{design}.png"], f"{design}: drawn as {drawn[-1]}"
        assert pictures_asked(site) == ["genesis", "cypherpunk", "terminal"], "a picture was loaded twice"


def test_another_design_leaves_the_shown_bill_alone(site):
    """A line that is always there says so: the choice is for the next bill."""
    shown = """() => [document.getElementById('billImage').src, document.getElementById('walletDetails').innerHTML,
        window.__made.length, window.__bills.length]"""
    with site.page() as page:
        open_watched(page, site)
        note = page.get_by_text("Applies to the next bill you make.", exact=True)
        assert note.is_visible(), "the line is not there at first"
        group = page.get_by_role("group", name="Bill Design")
        assert group.get_attribute("aria-describedby") == note.get_attribute("id"), "the line is not tied to the group"
        ratio = contrast_of(page, ".design-note")
        assert ratio >= 4.5, f"the line: {ratio:.2f}"
        place = "n => { const r = n.getBoundingClientRect(); return [r.left, r.top + scrollY, r.width, r.height]; }"
        before = note.evaluate(place)  # on the page: it scrolls to the new bill
        make(page)
        bill = page.evaluate(shown)
        for design in ("terminal", "cypherpunk"):
            with page.expect_response(f"**/assets/bills/{design}.png"):
                choose(page, design)
            page.wait_for_load_state("networkidle")
            assert page.evaluate(shown) == bill, f"{design}: the bill, its details or the keys changed"
        assert note.evaluate(place) == before, "the line moved"


def test_design_is_chosen_by_keyboard(site):
    with site.page() as page:
        open_watched(page, site)
        page.focus('.nav-links a[href="donate.html"]')
        page.keyboard.press("Tab")
        assert focused(page, 'input[value="genesis"]'), "Tab does not go to the chosen design"
        for key, design in (("ArrowRight", "cypherpunk"), ("ArrowRight", "terminal"), ("ArrowLeft", "cypherpunk")):
            page.keyboard.press(key)
            assert chosen(page) == [design] and focused(page, f'input[value="{design}"]'), f"{key}: not {design}"
            rings = page.eval_on_selector_all(".design-card", "all => all.map(c => getComputedStyle(c).outlineStyle)")
            assert rings == ["solid" if d == design else "none" for d in DESIGNS], f"{design}: no focus ring"
        make(page)
        assert page.evaluate("() => window.__designs") == [["cypherpunk", "bills/cypherpunk.png"]]
        assert pictures_asked(site) == ["genesis", "cypherpunk", "terminal"]


def test_design_is_that_at_the_click(site):
    with site.page() as page:
        held = []
        page.route("**/assets/bills/terminal.png", lambda route: held.append(route))
        open_watched(page, site)
        choose(page, "terminal")
        page.click("#generateBtn")
        choose(page, "cypherpunk")
        wait_until_held(page, held)
        assert_waiting(page)
        held[0].continue_()
        page.wait_for_selector("#results.visible")
        assert page.evaluate("() => window.__designs") == [["terminal", "bills/terminal.png"]]


def test_failed_picture_of_a_chosen_design_makes_no_wallet(site):
    with site.page() as page:
        broken = [True]
        page.route("**/assets/bills/cypherpunk.png", lambda route:
                   route.fulfill(status=503) if broken[0] else route.continue_())
        open_watched(page, site)
        with page.expect_response("**/assets/bills/cypherpunk.png"):
            choose(page, "cypherpunk")
        expect_failure(site, page, lambda: page.click("#generateBtn"))
        # Chrome logs each failed load: the one at the choice and the one by the click.
        logged = [p for p in site.problems if p.startswith("console error at")
                  and "/assets/bills/cypherpunk.png: " in p and "503" in p]
        assert len(logged) == 2, f"{len(logged)} failed loads, expected 2"
        for problem in logged:
            site.problems.remove(problem)

        broken[0] = False
        make(page)
        assert page.evaluate("() => window.__designs") == [["cypherpunk", "bills/cypherpunk.png"]]


def test_designs_stand_in_one_row(site):
    """Three beside each other, big enough to press, names whole, and nothing moves when the thumbnails arrive."""
    for width in (360, 390, 820, 1280):
        with site.page() as page:
            page.set_viewport_size({"width": width, "height": 800})
            held = []
            page.route("**/assets/bills/*-small.jpg", lambda route: held.append(route))
            page.goto(f"{site.base}/", wait_until="domcontentloaded")
            wait_until_held(page, held, 3)
            before = page.locator("#generateBtn").bounding_box()["y"]
            for route in held:
                route.continue_()
            page.wait_for_load_state("load")
            assert page.locator("#generateBtn").bounding_box()["y"] == before, f"{width}: the page moved"
            boxes = [card.bounding_box() for card in page.locator(".design-card").all()]
            assert len(boxes) == 3 and len({(b["y"], b["height"]) for b in boxes}) == 1, f"{width}: not one row"
            assert all(a["x"] + a["width"] <= b["x"] for a, b in zip(boxes, boxes[1:])), f"{width}: they overlap"
            assert all(b["height"] >= 44 and b["width"] >= 44 for b in boxes), f"{width}: too small to press"
            assert boxes[0]["x"] >= 0 and boxes[2]["x"] + boxes[2]["width"] <= width, f"{width}: off the screen"
            assert page.evaluate("() => document.documentElement.scrollWidth") <= width, f"{width}: overflows"
            clipped = page.eval_on_selector_all(".design-card span", """all => all.filter(s => {
                const text = document.createRange();
                text.selectNodeContents(s);
                const card = s.closest('label').getBoundingClientRect();
                const rects = [...text.getClientRects()];
                return rects.length > 2 || rects.some(r => r.left < card.left || r.right > card.right);
            }).map(s => s.textContent)""")
            assert not clipped, f"{width}: names cut or on more than two lines: {clipped}"


def test_fee_and_tip_controls_are_big_enough_for_a_thumb(site):
    """At 360 px, with three-digit rates that arrive late: 44 px to press, 8 px apart, and nothing moves."""
    controls = {"sweep.html": "#feeRateToggle, #tipToggle, #feeRate, #tipSats, .fee-presets button",
                "recover.html": "#feeRate, .fee-presets button"}
    boxes = """selector => [...document.querySelectorAll(selector)].map(e => {
        const r = e.getBoundingClientRect();
        return [r.left, r.top + scrollY, r.width, r.height]; })"""
    for name, selector in controls.items():
        with site.page() as page:
            page.set_viewport_size({"width": 360, "height": 800})
            if name == "recover.html":
                details, _link = generate(page, site.base, "taproot", backup=True)
            held = []
            page.route("**/api/v1/fees/recommended", lambda route: held.append(route))
            if name == "sweep.html":
                page.goto(f"{site.base}/{name}#wif={WIF_1}&network=mainnet&type=segwit")
                site.funded.add(ADDRESS_1)
            else:
                page.goto(f"{site.base}/{name}")
                page.fill("#backupWifInput", details["Backup Private Key (WIF)"])
                page.fill("#internalPubkeyInput", details["Internal Public Key"])
                site.funded.add(details["Address"])
            page.click("#btnDerive")
            page.click("#btnCheckBalance")
            page.wait_for_selector("#cardStep3:not(.hidden)")
            if name == "sweep.html":
                page.click("#feeRateToggle")
                page.click("#tipToggle")
            wait_until_held(page, held)
            before = page.evaluate(boxes, selector)
            held[0].fulfill(json={"fastestFee": 999, "halfHourFee": 456, "hourFee": 123})
            page.wait_for_function("() => document.getElementById('feeRate').value === '123'")
            page.wait_for_timeout(300)  # past the transition
            after = page.evaluate(boxes, selector)
            assert after == before, f"{name}: moved when the rates arrived: {before} {after}"
            for left, top, width, height in after:
                assert width >= 44 and height >= 44, f"{name}: {width:.0f} x {height:.0f} px to press"
                assert left >= 0 and left + width <= 360, f"{name}: off the screen"
            assert page.evaluate("() => document.documentElement.scrollWidth") <= 360, f"{name}: overflows"
            buttons = page.evaluate(boxes, ".fee-presets button")
            for a, b in itertools.combinations(buttons, 2):
                gap = max(b[0] - a[0] - a[2], a[0] - b[0] - b[2], b[1] - a[1] - a[3], a[1] - b[1] - b[3])
                assert gap >= 7.9, f"{name}: buttons {gap:.1f} px apart"
            broken = page.evaluate("""() => [...document.querySelectorAll('.fee-presets button')].filter(button => {
                const texts = document.createTreeWalker(button, NodeFilter.SHOW_TEXT);
                for (let text; (text = texts.nextNode());) {
                    if (!text.textContent.trim()) continue;
                    const range = document.createRange();
                    range.selectNodeContents(text);
                    if (range.getClientRects().length > 1) return true;
                }
                return button.scrollWidth > button.clientWidth;
            }).map(button => button.textContent.trim())""")
            assert not broken, f"{name}: labels on two lines or cut: {broken}"
            if name == "sweep.html":  # closed, a long summary stands beside the name
                page.click("#feeRateToggle")
                title = page.eval_on_selector("#feeRateToggle h3", "e => e.getBoundingClientRect().height")
                assert title < 30, f"{name}: \"Fee Rate\" breaks"


TESTS = [
    test_fee_and_tip_controls_are_big_enough_for_a_thumb,
    test_top_links_do_not_move_and_show_the_faucet_only_with_the_server,
    test_filled_buttons_have_readable_text,
    test_taproot_address_keeps_a_margin_on_the_bill,
    test_every_page_loads_with_csp,
    test_donation_and_tip_destinations_use_byteapps_address,
    test_new_bill_sweeps_without_sending_key,
    test_legacy_bill_loads_and_clears_key,
    test_second_bill_in_the_same_tab,
    test_testnet4_bill_uses_testnet4_tip_address,
    test_empty_bill_reports_zero_balance,
    test_amounts_break_only_before_the_bracket,
    test_balance_is_that_of_the_coins_to_be_signed,
    test_recover_with_backup_key,
    test_hostile_txid_is_shown_as_text,
    test_segwit_backup_holds_the_key_of_the_bill,
    test_backup_button_follows_the_wallet,
    test_taproot_backup_file_is_unchanged,
    test_no_backup_replaces_another,
    test_recover_page_sends_segwit_bills_to_the_sweep_page,
    test_recover_page_refuses_other_files,
    test_p2wsh_addresses,
    test_fee_counts_the_real_output,
    test_taproot_recovery_fee_is_the_real_size,
    test_links_of_older_bills_are_unchanged,
    test_unknown_type_in_a_link_is_refused,
    test_backup_key_bill_sweeps_from_its_link,
    test_typed_key_offers_the_other_address,
    test_second_address_without_coins_changes_nothing,
    test_answers_in_the_wrong_order,
    test_hint_about_the_kind_only_after_a_choice_by_hand,
    test_balance_of_an_abandoned_bill_is_dropped,
    test_wrong_kind_of_key_is_refused,
    test_backup_file_takes_the_coins_back,
    test_changed_backup_file_is_refused,
    test_choice_of_a_backup_key_after_every_switch,
    test_choice_is_there_before_the_scripts,
    test_missing_script_is_told_on_the_button,
    test_choice_follows_a_restored_network,
    test_backup_key_bill_for_mainnet_only_when_ticked,
    test_backup_key_bill_follows_the_choices_at_the_click,
    test_backup_key_bill_and_its_file,
    test_texts_on_every_kind_of_bill,
    test_bills_with_a_backup_key_are_told_apart,
    test_unsaved_backup_key_is_asked_about_first,
    test_going_on_without_the_backup_key_makes_one_bill,
    test_after_a_download_from_the_question,
    test_no_question_after_a_download_under_the_bill,
    test_download_that_fails_does_not_count,
    test_failed_new_bill_keeps_the_old_one_and_its_question,
    test_held_enter_does_not_run_through_the_question,
    test_recovery_link_of_the_note_keeps_the_bill,
    test_note_and_top_links_follow_the_download,
    test_no_question_for_other_kinds,
    test_leave_question_only_while_the_backup_key_is_unsaved,
    test_backup_key_question_by_keyboard,
    test_early_click_waits_for_the_picture,
    test_double_click_makes_one_wallet,
    test_choices_changed_during_the_wait,
    test_network_option_removed_during_the_wait,
    test_failed_picture_makes_no_wallet,
    test_picture_that_never_arrives,
    test_genesis_is_chosen_and_only_its_picture_is_loaded,
    test_each_design_draws_its_own_bill,
    test_another_design_leaves_the_shown_bill_alone,
    test_design_is_chosen_by_keyboard,
    test_design_is_that_at_the_click,
    test_failed_picture_of_a_chosen_design_makes_no_wallet,
    test_designs_stand_in_one_row,
]


@contextmanager
def static_host():
    """Serve the repo under the project-site subpath; yield (base URL, request log)."""
    served = []

    class Handler(SimpleHTTPRequestHandler):
        def log_message(self, *args):
            pass

        def do_GET(self):
            served.append(self.path)
            super().do_GET()

    with tempfile.TemporaryDirectory(prefix="btc-pages-") as tmp:
        (pathlib.Path(tmp) / SUBPATH).symlink_to(ROOT, target_is_directory=True)
        httpd = ThreadingHTTPServer(
            ("127.0.0.1", 0), lambda *args: Handler(*args, directory=tmp))
        threading.Thread(target=httpd.serve_forever, daemon=True).start()
        try:
            yield f"http://127.0.0.1:{httpd.server_port}/{SUBPATH}", served
        finally:
            httpd.shutdown()
            httpd.server_close()


def main():
    failed = 0
    with static_host() as (base, served), sync_playwright() as p:
        print(f"Serving static site at {base}/")
        browser = p.chromium.launch()
        for test in TESTS:
            served.clear()
            context = browser.new_context()
            site = Site(context, base, served)
            try:
                test(site)
                assert not site.problems, "\n  ".join(["unexpected:", *site.problems])
                print(f"PASS  {test.__name__}")
            except Exception:
                failed += 1
                print(f"FAIL  {test.__name__}")
                traceback.print_exc()
                for problem in site.problems:
                    print(f"  {problem}")
            finally:
                context.close()
        browser.close()
    print(f"\n{len(TESTS) - failed}/{len(TESTS)} passed, {failed} failed")
    return 1 if failed else 0


if __name__ == "__main__":
    sys.exit(main())
