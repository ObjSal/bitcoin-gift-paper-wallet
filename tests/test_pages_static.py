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

import json
import pathlib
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
from bitcoin_crypto import _address_to_scriptpubkey  # noqa: E402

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
                funded = [{"txid": UTXO_TXID, "vout": 0, "value": UTXO_SATS}]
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


def generate(page, base, wallet_type, backup=False):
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
    page.select_option("#networkSelect", "mainnet")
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
    """Website, donation page, and both MCP servers share the ByteApps tip address."""
    sources = {
        "donate.html": (ROOT / "donate.html").read_text(encoding="utf-8"),
        "sweep.html": (ROOT / "sweep.html").read_text(encoding="utf-8"),
        "README.md": (ROOT / "README.md").read_text(encoding="utf-8"),
        "mcp/mcp_server.js": (ROOT / "mcp" / "mcp_server.js").read_text(encoding="utf-8"),
        "mcp/mcp_server.py": (ROOT / "mcp" / "mcp_server.py").read_text(encoding="utf-8"),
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
        vsize = 142 if wallet_type == "segwit" else 143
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
        assert "No UTXOs found" in page.inner_text("#errorBox")
    assert not site.broadcasts()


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
    assert_broadcast(site, [(UTXO_SATS - 161 * FEE_RATE, script(ADDRESS_1))])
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


PICTURE = "**/assets/bill_template.png"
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
    with site.page() as page:
        held = []
        open_generator(page, site, lambda route: held.append(route))
        page.dblclick("#generateBtn")
        assert_waiting(page)
        wait_until_held(page, held)
        held[0].continue_()
        assert_one_bill(page, ["generateSegwitAddress", "mainnet", False],
                        ["segwit", False, "mainnet"])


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
                  and "/assets/bill_template.png: " in p and "503" in p]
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


TESTS = [
    test_every_page_loads_with_csp,
    test_donation_and_tip_destinations_use_byteapps_address,
    test_new_bill_sweeps_without_sending_key,
    test_legacy_bill_loads_and_clears_key,
    test_second_bill_in_the_same_tab,
    test_testnet4_bill_uses_testnet4_tip_address,
    test_empty_bill_reports_zero_balance,
    test_recover_with_backup_key,
    test_hostile_txid_is_shown_as_text,
    test_early_click_waits_for_the_picture,
    test_double_click_makes_one_wallet,
    test_choices_changed_during_the_wait,
    test_network_option_removed_during_the_wait,
    test_failed_picture_makes_no_wallet,
    test_picture_that_never_arrives,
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
