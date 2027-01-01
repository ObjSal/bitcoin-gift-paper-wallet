#!/usr/bin/env python3
"""
The rescue steps of docs/broken_private_key_qr.md, with real coins on regtest.

Each test makes a bill with one of the two old bugs, shows that the bug is there,
and then follows the document on the real pages until the coins have moved.

Requires Bitcoin Core, Node, Pillow and Playwright.

Usage:
    python3 tests/test_broken_bill_rescue.py
"""

import pathlib
import re
import secrets
import subprocess
import sys
import threading
import traceback
from urllib.parse import urlencode

from playwright.sync_api import sync_playwright

from qr_reader import ADDRESS_QR_BOX, PRIVKEY_QR_BOX, read_qr_code

ROOT = pathlib.Path(__file__).resolve().parent.parent
DOCUMENT = ROOT / "docs" / "broken_private_key_qr.md"
sys.path.insert(0, str(ROOT / "server"))

import server as app
from bitcoin_crypto import generate_segwit_address, generate_taproot_address, private_key_to_wif
from test_qr_codes import from_data_url
from test_ui_playwright import extract_result_data, find_free_port

# Guards against tests silently not running. Update when adding or removing one.
EXPECTED_TESTS = 5

ONE_BTC = 100_000_000


class OwnNode:
    """Stands in for subprocess in server.py, which always uses port 18443.
    Another node may be running there, so every command goes to a free port.
    """

    def __init__(self):
        self.port = f"-rpcport={find_free_port()}"
        # Another node on our port refuses this password, so it never gets a command.
        self.password = f"-rpcpassword={secrets.token_hex(16)}"
        self.bitcoind = None

    def __getattr__(self, name):
        # Nothing else, so that no other way to run a command gets past this class.
        if name in ("PIPE", "DEVNULL", "TimeoutExpired"):
            return getattr(subprocess, name)
        raise AttributeError(f"{name} is not passed on to subprocess")

    def check_running(self):
        running = self.bitcoind is not None and self.bitcoind.poll() is None
        assert running, "our own bitcoind is not running (is its port taken?)"

    def _command(self, cmd):
        if cmd[0] == "bitcoind":
            # One address only: with a second one, bitcoind runs on when the first is taken.
            return cmd + [self.port, self.password, "-listen=0",
                          "-rpcbind=127.0.0.1", "-rpcallowip=127.0.0.1"]
        self.check_running()   # else another program answers, and could get our "stop"
        ours = {"-rpcport=18443": self.port, "-rpcpassword=test": self.password}
        cmd = [ours.get(arg, arg) for arg in cmd]
        assert self.port in cmd and self.password in cmd, "a command for another node"
        return cmd

    def run(self, cmd, **kwargs):
        return subprocess.run(self._command(cmd), **kwargs)

    def Popen(self, cmd, **kwargs):
        process = subprocess.Popen(self._command(cmd), **kwargs)
        if cmd[0] == "bitcoind":
            self.bitcoind = process
        return process


class Handler(app.WalletHandler):
    def log_message(self, *_args):
        pass


# ============================================================
# Steps. No message shows a key.
# ============================================================

def open_page(page, url):
    page.goto(url)
    page.wait_for_load_state("networkidle")
    page.select_option("#networkSelect", "regtest")


def draw_bill(page, base, address, key, kind, code=None):
    """A bill from js/bill_generator.js. The old bug: another text, code, in the private key code."""
    page.goto(f"{base}/index.html")
    return from_data_url(page.evaluate("""async ([address, key, type, tweaked, code]) => {
        const draw = QRGenerator.generateQR;
        QRGenerator.generateQR = (text, level) =>
            draw(code !== null && text.includes('#wif=') ? code : text, level);
        const template = await BillGenerator.loadBillTemplate();
        return BillGenerator.generateBillDataURL(template, address, key, type, tweaked, 'regtest');
    }""", [address, key, kind.split("_")[0], kind == "taproot_tweaked", code]))


def shown_address(page):
    page.click("#btnDerive")
    page.wait_for_selector("#cardStep2:not(.hidden)")
    return page.text_content("#derivedAddress").strip()


def enter_key(page, base, key, kind):
    open_page(page, f"{base}/sweep.html")
    page.locator("#wifInput").press_sequentially(key)
    page.check(f'input[name="addrType"][value="{kind}"]')


def check_rejected(page, base, text, kind):
    """The page refuses this text: one message, and no address."""
    enter_key(page, base, text, kind)
    page.click("#btnDerive")
    assert len(page.messages) == 1 and page.messages[0].startswith("Error: "), "the text was not refused"
    assert not page.is_visible("#cardStep2"), "the page shows an address for a text that is no key"
    page.messages.clear()


def send_all(page, address, send_button):
    """From the page with the right address on it until the coins are in our wallet."""
    wallet = app._regtest_node
    coins = app.fetch_utxos(address, "regtest")
    assert [c["value_sat"] for c in coins] == [ONE_BTC], "setup: the bill does not hold 1 BTC"
    destination = wallet.get_new_address()

    page.click("#btnCheckBalance")
    page.wait_for_selector("#cardStep3:not(.hidden)")
    page.fill("#destAddress", destination)
    if not page.is_visible("#feeRate"):
        page.click("#feeRateToggle")
    page.fill("#feeRate", "2")
    page.click(send_button)
    page.wait_for_selector("#cardResult:not(.hidden)")
    shown = extract_result_data(page)

    # What the node says, not what the page says.
    tx = app.json.loads(wallet._cli("gettransaction", shown["txid"], wallet=wallet.wallet_name))
    assert tx["confirmations"] >= 1, "the transaction is not in a block"
    received = [round(d["amount"] * ONE_BTC) for d in tx["details"]
                if d["category"] == "receive" and d["address"] == destination]
    assert received == [shown["amount_sat"]], "another amount arrived"
    assert received[0] + shown["fee_sat"] + shown["tip_sat"] == ONE_BTC, "the amounts do not add up"
    assert shown["fee_sat"] < 1000 and shown["tip_sat"] <= ONE_BTC // 100, "fee or tip too high"
    assert app.fetch_utxos(address, "regtest") == [], "coins are left on the bill"


# ============================================================
# Problem 1: the key is in capitals
# ============================================================

def rescue_capitals(page, base, kind):
    if kind == "segwit":
        wallet = generate_segwit_address("regtest")
    else:
        wallet = generate_taproot_address("regtest", backup_key=kind == "taproot_tweaked")
    printed = wallet["private_key_wif"]
    if kind == "taproot_tweaked":
        printed = private_key_to_wif(bytes.fromhex(wallet["tweaked_private_key_hex"]), network="regtest")

    # The old bug: the right key as text, the capitals in the code.
    bill = draw_bill(page, base, wallet["address"], printed, kind, code=printed.upper())
    address = read_qr_code(bill.crop(ADDRESS_QR_BOX)).lower()
    code = read_qr_code(bill.crop(PRIVKEY_QR_BOX))
    is_broken = code == printed.upper() != printed
    assert is_broken, "setup: the code does not hold the key in capitals"
    app._regtest_node.fund_address(address)
    check_rejected(page, base, code, kind)

    # Steps 1 to 4 of the document.
    enter_key(page, base, printed, kind)
    assert shown_address(page) == address, "the page does not show the address of the bill"
    send_all(page, address, "#btnSweep")


def test_capitals_segwit(page, base):
    rescue_capitals(page, base, "segwit")


def test_capitals_taproot(page, base):
    rescue_capitals(page, base, "taproot")


def test_capitals_taproot_tweaked(page, base):
    rescue_capitals(page, base, "taproot_tweaked")


# ============================================================
# Problem 2: a Taproot bill with a backup key holds the wrong key
# ============================================================

def untweaked_bill(page, base):
    """A funded bill with the old bug. Returns its address and what its .json file held."""
    saved = generate_taproot_address("regtest", backup_key=True)
    link = f"{base}/sweep.html#" + urlencode({
        "wif": saved["private_key_wif"], "network": "regtest", "type": "taproot_tweaked"})
    bill = draw_bill(page, base, saved["address"], saved["private_key_wif"], "taproot_tweaked")
    address = read_qr_code(bill.crop(ADDRESS_QR_BOX)).lower()
    code = read_qr_code(bill.crop(PRIVKEY_QR_BOX))
    is_link = code == link
    assert is_link, "setup: the code does not hold the link"
    app._regtest_node.fund_address(address)

    # The link opens, but the page shows another, empty address.
    open_page(page, code)
    assert page.is_checked('input[value="taproot_tweaked"]'), "setup: the link did not choose the type"
    other = shown_address(page)
    assert other.startswith("bcrt1p") and other != address, "setup: the wrong key opens the bill"
    page.click("#btnCheckBalance")
    page.wait_for_selector("#errorBox:not(.hidden)")
    assert "No UTXOs found" in page.text_content("#errorBox"), "setup: the other address is not empty"
    return address, saved


def documented_conversion(key_hex):
    """Run the Python code of the document, for regtest, and return what it prints."""
    blocks = re.findall(r"^ *python3 - <<'PY'\n(.*?)^ *PY$", DOCUMENT.read_text(encoding="utf-8"),
                        re.DOTALL | re.MULTILINE)
    assert len(blocks) == 1, "the document does not have exactly one Python block"
    code = re.sub("^  ", "", blocks[0], flags=re.MULTILINE)   # the indent of the list
    assert code.count('network="mainnet"') == 1, "the network is not in the code exactly once"
    code = code.replace('network="mainnet"', 'network="regtest"')
    # In a session without a terminal, getpass reads the key from stdin.
    run = subprocess.run([sys.executable, "-c", code], cwd=ROOT, input=key_hex + "\n",
                         capture_output=True, text=True, start_new_session=True, timeout=60)
    assert run.returncode == 0, "the code of the document failed"
    is_hidden = key_hex not in run.stdout + run.stderr
    assert is_hidden, "the code of the document shows the key that was entered"
    return run.stdout.strip()


def test_untweaked_key_json_file(page, base):
    address, saved = untweaked_bill(page, base)
    key = documented_conversion(saved["tweaked_private_key_hex"])
    enter_key(page, base, key, "taproot_tweaked")
    assert shown_address(page) == address, "the page does not show the address of the bill"
    send_all(page, address, "#btnSweep")


def test_untweaked_key_backup_key(page, base):
    address, saved = untweaked_bill(page, base)
    open_page(page, f"{base}/recover.html")
    page.locator("#backupWifInput").press_sequentially(saved["backup_private_key_wif"])
    page.fill("#internalPubkeyInput", saved["internal_pubkey_hex"])
    assert shown_address(page) == address, "the page does not show the address of the bill"
    send_all(page, address, "#btnRecover")


TESTS = [value for name, value in list(globals().items()) if name.startswith("test_")]


def main():
    passed = 0
    app.subprocess = OwnNode()
    app._regtest_node = app.RegtestNode()
    web = None
    try:
        app._regtest_node.start()
        app.subprocess.check_running()
        web = app.ReusableTCPServer(("127.0.0.1", 0), Handler)
        threading.Thread(target=web.serve_forever, daemon=True).start()
        base = f"http://127.0.0.1:{web.server_port}"
        with sync_playwright() as p:
            browser = p.chromium.launch()
            for test in TESTS:
                page = browser.new_page()
                page.set_default_timeout(30_000)
                page.route(lambda url: not url.startswith(base + "/"), lambda route: route.abort())
                page.messages = []
                page.on("dialog", lambda d, m=page.messages: (m.append(d.message), d.dismiss()))
                try:
                    test(page, base)
                    assert not page.messages, "the page showed an unexpected message"
                    passed += 1
                    print(f"PASS  {test.__name__}")
                except AssertionError as error:
                    print(f"FAIL  {test.__name__}\n{error}")
                except Exception as error:
                    # Only where it happened: the text of a Playwright error can hold a key.
                    print(f"FAIL  {test.__name__}: {type(error).__name__}")
                    for frame in traceback.extract_tb(error.__traceback__):
                        if frame.filename == __file__:
                            print(f"  line {frame.lineno}, in {frame.name}")
                finally:
                    page.close()
            browser.close()
    finally:
        try:
            if web:
                web.shutdown()
                web.server_close()
        finally:
            app._regtest_node.stop()
    print(f"\n{passed}/{len(TESTS)} passed, {len(TESTS) - passed} failed")
    if len(TESTS) != EXPECTED_TESTS:
        print(f"ERROR: expected {EXPECTED_TESTS} tests, got {len(TESTS)}")
    return 0 if passed == len(TESTS) == EXPECTED_TESTS else 1


if __name__ == "__main__":
    sys.exit(main())
