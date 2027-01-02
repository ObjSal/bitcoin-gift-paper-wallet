"""What a person does with a SegWit bill that has a separate backup key, step by step.

Used by test_segwit_backup_bills.py (regtest node, for bills of every network) and by test_segwit_backup_bills_testnet4.py
(real testnet4, started by hand). Each step uses the real pages. What was paid, to whom and
with which key is read from the transaction, not from the page.
"""

import hashlib
import io
import json
import pathlib
import re
import sys
import threading
import time
import traceback
from dataclasses import dataclass
from decimal import Decimal
from urllib.parse import parse_qs, urlsplit

from PIL import Image

from qr_reader import ADDRESS_QR_BOX, PRIVKEY_QR_BOX, read_qr_code

ROOT = pathlib.Path(__file__).resolve().parent.parent
sys.path.insert(0, str(ROOT / "server"))

import server as app
from bitcoin_crypto import (
    _address_to_scriptpubkey, base58_encode, bech32_encode, private_key_to_public_key, wif_to_private_key)
from test_segwit_backup_key import key_used
from test_ui_playwright import extract_result_data

# Where a tip must go. Written here again on purpose: a changed address on the page is a failure.
TIP_ADDRESS = {"mainnet": "bc1qkmg7qek6vuuw6hqp9sm06krzcr7pwd5jhcr43f",
               "regtest": "bcrt1qrx4ree6dujheqmpd62cnws9zs0eak8v7vtuhv9",
               "testnet4": "tb1q2ylq48ne37ng9clds23xjcrxp8hmn707j5vpyk"}
# sat/vB of the three buttons
FEES = {"regtest": {"low": 1, "med": 1, "high": 1}, "testnet4": {"low": 3, "med": 5, "high": 8},
        "mainnet": {"low": 2, "med": 6, "high": 9}}
# What a page with a test bill gets for mainnet. It must never use them.
MAINNET_FEES = {"fastestFee": 99, "halfHourFee": 98, "hourFee": 97}
# In an address, and in a path of mempool.space
PREFIX = {"mainnet": "bc", "testnet4": "tb", "regtest": "bcrt"}
EXPLORER_PATH = {"mainnet": "/", "testnet4": "/testnet4/"}

KIND_NAME = "SegWit (backup key)"
NO_COINS = "No coins found at this address."

# A key as WIF or hex, or anything else so long. Transaction ids go too, which costs little.
SECRET = re.compile(r"(?<![0-9A-Za-z])(?:[5KL9c][1-9A-HJ-NP-Za-km-z]{50,51}|[0-9a-fA-F]{64,})(?![0-9A-Za-z])")


def explain(error, people=()):
    """What went wrong and where, without any key."""
    # Not the text of other errors: that of Playwright can hold a key.
    what = str(error) if isinstance(error, AssertionError) else type(error).__name__
    lines = [what] + [f"  {pathlib.Path(f.filename).name} line {f.lineno}, in {f.name}"
                      for f in traceback.extract_tb(error.__traceback__)
                      if pathlib.Path(f.filename).parent == ROOT / "tests"]
    lines += [f"  the page said: {m}" for p in people for m in p.messages]
    return SECRET.sub("<hidden>", "\n".join(lines))


# ============================================================
# The regtest node of server.py
# ============================================================

# One at a time: the node scans only once at a time, and two payments could pick the same coin.
NODE = threading.RLock()


def rpc(*command, wallet=None):
    with NODE:
        answer = app._regtest_node._cli(*command, wallet=wallet)
    try:
        return json.loads(answer, parse_float=Decimal)
    except json.JSONDecodeError:
        return answer


def mine():
    with NODE:
        app._regtest_node.mine()


def script_of(address):
    return bytes(_address_to_scriptpubkey(address)).hex()


def coins_at(script):
    """{(txid, number of the output): sats}, those in blocks only."""
    found = rpc("scantxoutset", "start", json.dumps([f"raw({script})"]))
    return {(c["txid"], c["vout"]): int(c["amount"] * 10**8) for c in found["unspents"]}


def fund(bill, *amounts):
    """An output script is the same on every network, so this also works for a mainnet or testnet4 bill."""
    address = rpc("decodescript", bill.output_script)["address"]
    for sats in amounts:
        with NODE:
            app._regtest_node.fund_address(address, str(Decimal(sats) / 10**8))


def destination(kind, network):
    """(address, its output script) of an address that the node made."""
    def new(name):
        return rpc("getnewaddress", "", name, wallet=app._regtest_node.wallet_name)

    if kind == "P2WSH":
        key = rpc("getaddressinfo", new("bech32"), wallet=app._regtest_node.wallet_name)["pubkey"]
        address = rpc("createmultisig", "1", json.dumps([key]), "bech32")["address"]
    else:
        address = new({"P2WPKH": "bech32", "P2TR": "bech32m", "P2PKH": "legacy", "P2SH": "p2sh-segwit"}[kind])
    about = rpc("validateaddress", address)
    if network == "mainnet" and not about["iswitness"]:
        script = bytes.fromhex(about["scriptPubKey"])
        data = b"\x00" + script[3:23] if kind == "P2PKH" else b"\x05" + script[2:22]
        address = base58_encode(data + hashlib.sha256(hashlib.sha256(data).digest()).digest()[:4])
    elif network != "regtest" and about["iswitness"]:
        version = about["witness_version"]
        address = bech32_encode(PREFIX[network], version, bytes.fromhex(about["witness_program"]),
                                "bech32m" if version else "bech32")
    return address, about["scriptPubKey"]


class NodeExplorer:
    """Answers as mempool.space does for one network, with what the regtest node says."""

    def __init__(self, mines=False, network="testnet4"):
        self.network, self.path = network, f"{EXPLORER_PATH[network]}api/"
        self.mines = mines   # a block after every transaction

    def answer(self, method, path, body=None):
        """(status, text)"""
        assert path.startswith(self.path), "the explorer was asked for another network"
        what = path.removeprefix(self.path).split("/")
        if (method, what) == ("GET", ["v1", "fees", "recommended"]):
            fees = FEES[self.network]
            return 200, json.dumps({"fastestFee": fees["high"], "halfHourFee": fees["med"], "hourFee": fees["low"]})
        if method == "GET" and what[0] == "address" and what[2:] == ["utxo"]:
            assert what[1].startswith(f"{PREFIX[self.network]}1"), "the explorer was asked for an address of another network"
            # A coin is gone as soon as a transaction that spends it is known.
            return 200, json.dumps([
                {"txid": txid, "vout": vout, "value": value, "status": {"confirmed": True}}
                for (txid, vout), value in coins_at(script_of(what[1])).items()
                if rpc("gettxout", txid, str(vout), "true")])
        if method == "GET" and what[0] == "tx":
            tx = rpc("getrawtransaction", what[1], "1")
            return 200, json.dumps({
                "txid": tx["txid"], "weight": tx["weight"],
                "vin": [{"txid": i["txid"], "vout": i["vout"], "witness": i["txinwitness"]} for i in tx["vin"]],
                "vout": [{"scriptpubkey": o["scriptPubKey"]["hex"], "value": int(o["value"] * 10**8)}
                         for o in tx["vout"]]})
        assert (method, what) == ("POST", ["tx"]), "the explorer was asked for something else"
        try:
            txid = rpc("sendrawtransaction", body)
        except RuntimeError as error:
            reason = str(error).split("error message:")[-1].strip()
            return 400, "sendrawtransaction RPC error: " + json.dumps({"message": reason})
        if self.mines:
            mine()
        return 200, txid


# ============================================================
# A person with a browser
# ============================================================

class Person:
    """One browser profile. Keeps what its pages asked for and said, and its bills."""

    def __init__(self, browser, network, base, explorer=None):
        self.network, self.base, self.explorer = network, base, explorer
        self.patience = 0       # seconds to ask again for coins that the page does not see yet
        self.asked_again = 0
        self.context = browser.new_context()
        self.context.set_default_timeout(20_000)
        self.bills = []
        self.sent = []          # every request: address without the fragment, and body
        self.broadcasts = []    # was each transaction accepted?
        self.looked_up = []     # addresses, in the order of the requests to the explorer
        self.messages = []
        self.problems = []
        self.context.route("**/*", self._route)
        self.page = self.context.new_page()
        self.page.on("dialog", lambda d: (self.messages.append(d.message), d.dismiss()))
        self.page.on("pageerror", lambda e: self.problems.append("an error in the code of the page"))
        self.page.on("console", lambda m: self.problems.append(f"console: {m.text}")
                     if m.type == "error" and not m.text.startswith("Failed to load resource") else None)
        self.page.on("response", lambda r: self.broadcasts.append(r.ok)
                     if r.request.method == "POST" and r.url.endswith(("/api/broadcast", "/api/tx")) else None)

    def _route(self, route):
        request = route.request
        url = urlsplit(request.url)
        self.sent.append(f"{url._replace(fragment='').geturl()} {request.post_data or ''}")
        host = f"{url.scheme}://{url.netloc}"
        if self.base.startswith(host):
            route.continue_()
        elif host != "https://mempool.space":
            self.problems.append(f"a request to {host}")
            route.abort()
        elif url.path == "/api/v1/fees/recommended" and self.network != "mainnet":   # a page starts with mainnet
            route.fulfill(json=MAINNET_FEES)
        elif self.explorer and re.fullmatch(
                rf"GET {self.explorer.path}(v1/fees/recommended|address/{PREFIX[self.network]}1[0-9a-z]+/utxo)"
                rf"|POST {self.explorer.path}tx", f"{request.method} {url.path}"):
            if "/address/" in url.path:
                self.looked_up.append(url.path.split("/")[-2])
            self.pass_on(route, request.method, url.path, request.post_data)
        else:
            self.problems.append(f"a request to mempool.space for another network: {request.method}")
            route.abort()

    def pass_on(self, route, method, path, body):
        status, text = self.explorer.answer(method, path, body)
        route.fulfill(status=status, body=text,
                      content_type="text/plain" if path.endswith("/tx") else "application/json")

    def coins(self, bill):
        return coins_at(bill.output_script)

    def assert_empty(self, bill):
        assert self.coins(bill) == {}, "coins are left on the bill"

    def transaction(self, txid):
        """As the block has it, in the form of Bitcoin Core"""
        if self.network != "regtest":
            mine()
        tx = rpc("getrawtransaction", txid, "1")
        assert tx.get("confirmations", 0) >= 1, "the transaction is not in a block"
        return tx

    def expect_message(self, *parts):
        """Exactly one message, with these texts in it."""
        for _ in range(200):
            if self.messages:
                break
            self.page.wait_for_timeout(50)
        assert len(self.messages) == 1, f"{len(self.messages)} messages instead of one"
        text = self.messages.pop()
        assert all(part in text for part in parts), f"another message: {text}"
        return text

    def assert_all_well(self):
        self.page.wait_for_load_state("networkidle")
        assert not self.messages, "an unexpected message"   # explain() shows it
        assert not self.problems, f"{self.problems}"

    def assert_never_sent(self, bills):
        leaked = any(key in sent for bill in bills for key in secrets_of(bill) for sent in self.sent)
        assert not leaked, "a request holds a key"


# ============================================================
# The bill, as a person gets it
# ============================================================

@dataclass(repr=False)   # so that no error shows a key
class Bill:
    kind: str
    network: str
    address: str
    key: str              # as WIF, from the code on the picture
    link: str
    png: bytes
    picture: Image.Image
    output_script: str
    script: str = ""      # the rest only for a bill with a separate backup key
    file: bytes = b""
    file_name: str = ""


def press_download(page, button):
    with page.expect_download() as download:
        page.get_by_role("button", name=button, exact=True).click()
    return download.value.suggested_filename, pathlib.Path(download.value.path()).read_bytes()


def details(page):
    return dict(page.eval_on_selector_all("#walletDetails .detail-row", """rows => rows.map(r => [
        r.querySelector('.label').textContent.trim(), r.querySelector('.value').textContent.trim()])"""))


# The texts that the page writes on the picture
WATCH_TEXTS = """() => {
    const write = CanvasRenderingContext2D.prototype.fillText;
    window.__texts = [];
    CanvasRenderingContext2D.prototype.fillText = function (text, ...rest) {
        window.__texts.push(text);
        return write.call(this, text, ...rest);
    };
}"""


def open_generator(person, kind="segwit_backup"):
    page = person.page
    page.goto(f"{person.base}/index.html")
    page.wait_for_load_state("networkidle")
    page.evaluate(WATCH_TEXTS)
    page.click("#optTaproot" if kind.startswith("taproot") else "#optSegwit")
    page.select_option("#networkSelect", person.network)
    if kind == "segwit_backup":
        page.check("#segwitBackupCheckbox")
    if kind == "taproot_tweaked":
        page.check("#backupCheckbox")


def press_generate(person, kind="segwit_backup", network=None, button="#generateBtn"):
    """Press the button and take the bill home: the picture, and the file if there is one."""
    page, network = person.page, network or person.network
    page.evaluate("() => { window.__texts.length = 0; }")
    page.click(button)
    page.wait_for_function("() => window.__texts.length > 2")
    page.wait_for_selector("#generateBtn:not([disabled])")

    picture_name, png = press_download(page, "Download Bill")
    picture = Image.open(io.BytesIO(png)).convert("RGB")
    address_code = read_qr_code(picture.crop(ADDRESS_QR_BOX))
    link = read_qr_code(picture.crop(PRIVKEY_QR_BOX))
    readable = bool(address_code and link)
    assert readable, "a code on the picture cannot be read"
    address = address_code.lower()
    assert picture_name == f"bitcoin_bill_{address[:12]}.png", "the picture has another name"
    opens_sweep = link.startswith(f"{person.base}/sweep.html#")
    assert opens_sweep, "the code does not open the sweep page"
    parts = {k: v[0] for k, v in parse_qs(urlsplit(link).fragment).items()}
    assert (parts["type"], parts["network"]) == (kind, network), "the link names another kind of bill or network"
    bill = Bill(kind, network, address, parts["wif"], link, png, picture, script_of(address))
    person.bills.append(bill)

    texts, rows = page.evaluate("() => window.__texts"), details(page)
    printed = bill.key in texts and address in texts and rows["Address"] == address
    assert printed, "the texts on the bill differ from its codes"
    assert ("collect.byteapps.com" in texts) == (kind == "segwit_backup"), "the bill marks another kind"
    if kind == "segwit_backup":
        read_backup(bill, *press_download(page, "Download Backup Key"))
    return bill


def read_backup(bill, name, data):
    """Keep the file and check that it belongs to this bill, without the code of the site."""
    file = json.loads(data)
    key = bytes(wif_to_private_key(bill.key)["private_key"])
    assert name == f"segwit_backup_key_{bill.address[:12]}.json", "the file has another name"
    assert (file["address"], file["network"], file["type"]) == (bill.address, bill.network, bill.kind), \
        "the file is for another bill"
    fits = file["bill_public_key_hex"] == bytes(private_key_to_public_key(key)).hex()
    assert fits, "the file holds another public key than that of the bill"
    fits = "0020" + hashlib.sha256(bytes.fromhex(file["script_hex"])).hexdigest() == bill.output_script
    assert fits, "the script in the file does not give the address on the bill"
    apart = bill.key.encode() not in data and key.hex().encode() not in data
    assert apart, "the backup file holds the key of the bill"
    bill.script, bill.file, bill.file_name = file["script_hex"], data, name


def new_bill(person, kind="segwit_backup"):
    open_generator(person, kind)
    return press_generate(person, kind)


def backup_key(bill):
    return json.loads(bill.file)["segwit_backup_private_key_wif"]


def secrets_of(bill):
    keys = [bill.key] + ([backup_key(bill)] if bill.file else [])
    return keys + [bytes(wif_to_private_key(k)["private_key"]).hex() for k in keys]


# ============================================================
# The ways in. Each ends with a press on "Check Balance" or "Check Second Address".
# ============================================================

def check_balance(person, bill):
    page = person.page
    page.wait_for_selector("#cardStep2:not(.hidden)")
    assert page.inner_text("#derivedAddress").strip() == bill.address, "the page shows another address"
    page.click("#btnCheckBalance")


def open_link(person, bill):
    person.page.goto(bill.link)
    person.page.wait_for_load_state("networkidle")
    person.page.click("#btnDerive")
    check_balance(person, bill)


def type_key(person, key, kind=None):
    page = person.page
    page.goto("about:blank")
    page.goto(f"{person.base}/sweep.html")
    page.wait_for_load_state("networkidle")
    page.locator("#wifInput").press_sequentially(key)
    if kind:
        page.check(f'input[name="addrType"][value="{kind}"]')
    page.select_option("#networkSelect", person.network)
    page.click("#btnDerive")
    page.wait_for_selector("#cardStep2:not(.hidden)")


def assert_no_coins(person, text=NO_COINS):
    page = person.page
    page.wait_for_selector("#errorBox:not(.hidden)")
    assert page.inner_text("#errorBox").strip() == text, "another answer than that there are no coins"
    assert not page.is_visible("#cardStep3") and not page.is_visible("#cardResult"), "the page went on"
    assert not page.is_visible("#balanceInfo"), "the page shows a balance"


# What the page says when it sees no coins: for the address of the bill, the same after the kind was
# chosen by hand, and for the second address
NO_COINS_YET = (
    NO_COINS, NO_COINS + ' If your bill has no backup key, press "Start Over" and choose "SegWit" instead.',
    "No coins at this address, and none at the second address of this key. Check that the network is right. "
    "If the coins were only just sent, wait a minute, then check again.")


def wait_for_coins(person, button, pause=3):
    """Until the page shows the coins. A patient person presses the button again if it sees none yet."""
    page, end = person.page, time.monotonic() + person.patience
    while person.patience:
        page.wait_for_selector("#cardStep3:not(.hidden), #errorBox:not(.hidden)")
        if page.is_visible("#cardStep3") or time.monotonic() > end \
                or page.inner_text("#errorBox").strip() not in NO_COINS_YET:
            break
        page.wait_for_timeout(pause * 1000)
        person.asked_again += 1
        page.click(button)
    page.wait_for_selector("#cardStep3:not(.hidden)")


def press_second_address(person, bill):
    page = person.page
    page.get_by_role("button", name="Check Second Address").click()
    wait_for_coins(person, "#btnOtherAddress")
    page.wait_for_selector("#foundNote:not(.hidden)")
    assert page.inner_text("#foundAddress").strip() == bill.address, "coins at another second address"


def type_and_look_at_second(person, bill):
    before = len(person.looked_up)
    type_key(person, bill.key)
    assert person.page.inner_text("#derivedAddress").strip() != bill.address, "already the second address"
    person.page.click("#btnCheckBalance")
    assert_no_coins(person)
    assert bill.address not in person.looked_up[before:], "the second address was asked for without a press"
    press_second_address(person, bill)


def type_and_choose_kind(person, bill):
    type_key(person, bill.key, "segwit_backup")
    check_balance(person, bill)


def choose_file(person, bill):
    with person.page.expect_file_chooser() as chooser:
        person.page.get_by_role("button", name="Import Backup Recovery").click()
    chooser.value.set_files({"name": bill.file_name, "mimeType": "application/json", "buffer": bill.file})
    check_balance(person, bill)


def import_file(person, bill):
    person.page.goto("about:blank")
    person.page.goto(f"{person.base}/recover.html")
    person.page.wait_for_load_state("networkidle")
    choose_file(person, bill)


WAYS = {"link": open_link, "second address": type_and_look_at_second,
        "kind chosen": type_and_choose_kind, "file": import_file}


def open_coins(person, bill, way):
    WAYS[way](person, bill)
    wait_for_coins(person, "#btnCheckBalance")


# ============================================================
# Sending
# ============================================================

def sats(text):
    """The first number in a text such as '1,234 sats (...)'"""
    return int(text.split(" sats")[0].replace(",", ""))


def fill_in(person, address, fee, tip):
    """fee: a number, or the name of a button. tip: a button in percent, ('sats', n), or None for no change.

    Returns the button that sends."""
    page = person.page
    page.fill("#destAddress", address)
    on_recover = page.url.endswith("/recover.html")
    if not on_recover and not page.is_visible("#feeRate"):
        page.click("#feeRateToggle")
    if isinstance(fee, int):
        page.fill("#feeRate", str(fee))
    else:
        page.click(f'[data-{"fee" if on_recover else "speed"}="{fee}"]')
    if on_recover:
        assert tip is None and page.locator("[id^=tip]").count() == 0, "the recover page has a tip now: test it"
        return "#btnRecover"
    if tip is not None:
        if not page.is_visible("#tipSats"):
            page.click("#tipToggle")
        if isinstance(tip, tuple):
            page.fill("#tipSats", str(tip[1]))
        else:
            page.click(f'.tip-preset[data-pct="{tip}"]')
    return "#btnSweep"


def expected_tip(tip, total):
    wanted = tip[1] if isinstance(tip, tuple) else int(total * Decimal("0.99" if tip is None else tip) / 100)
    return wanted if wanted >= 294 else 0   # a smaller one is left out: nodes refuse it


def check_transaction(tx, bill, coins, to, tip, rate):
    """Coins, outputs, amounts and fee, from the transaction alone"""
    assert {(i["txid"], i["vout"]) for i in tx["vin"]} == set(coins), "other coins were moved"
    outputs = [(o["scriptPubKey"]["hex"], int(o["value"] * 10**8)) for o in tx["vout"]]
    fee = sum(coins.values()) - sum(value for _script, value in outputs)
    rest = sum(coins.values()) - fee - tip
    assert outputs == [(to, rest)] + [(script_of(TIP_ADDRESS[bill.network]), tip)] * (tip > 0), \
        "other outputs or amounts"
    if bill.script:
        # A signature can be a byte or two shorter than the longest one, which the page pays for.
        longest = (tx["weight"] + sum(72 - len(i["txinwitness"][0]) // 2 for i in tx["vin"]) + 3) // 4
        assert fee == longest * rate, f"fee {fee}, the chosen rate gives {longest * rate}"
    else:
        size = Decimal(tx["weight"]) / 4
        assert rate <= fee / size < rate * Decimal("1.06"), "another fee rate than the chosen one"
    return rest, fee


def send(person, bill, kind="P2WPKH", fee=2, tip=None, to=None):
    """Press the button that sends, and check the result. Returns the transaction."""
    page = person.page
    coins = person.coins(bill)
    total = sum(coins.values())
    address, to_script = to or destination(kind, person.network)
    button = fill_in(person, address, fee, tip)
    promised = sats(page.inner_text("#receiveAmount"))
    before = len(person.broadcasts)
    page.click(button)
    for _ in range(400):
        if person.messages or page.is_visible("#cardResult"):
            break
        page.wait_for_timeout(50)
    assert page.is_visible("#cardResult"), "the page did not send the coins"
    shown = extract_result_data(page)
    assert person.broadcasts[before:] == [True], "not exactly one transaction"

    on_recover = button == "#btnRecover"
    tip_sats = 0 if on_recover else expected_tip(tip, total)
    rate = fee if isinstance(fee, int) else FEES[person.network][fee]
    tx = person.transaction(shown["txid"])
    paid, fee_sats = check_transaction(tx, bill, coins, to_script, tip_sats, rate)
    assert promised == shown["amount_sat"] == paid, "the page shows another amount than arrived"
    assert (shown["tip_sat"], shown["fee_sat"]) == (tip_sats, fee_sats), \
        "the page shows another fee or tip than was paid"
    assert shown["dest_address"] == address, "the page shows another destination"
    person.assert_empty(bill)
    if bill.script:
        who, right = key_used(tx, bytes.fromhex(bill.script)), "backup" if on_recover else "bill"
        assert who == right, f"the transaction names the {who} key, the {right} key was used"
    heading = page.inner_text("#resultHeading").strip()
    link = page.locator("#resultBox a")
    if person.network != "regtest":
        assert heading == "Transaction Broadcast", "another heading"
        assert link.get_attribute("href") == f"https://mempool.space{EXPLORER_PATH[person.network]}tx/{tx['txid']}", \
            "another link"
    else:
        assert heading == "Transaction Confirmed" and link.count() == 0, "another heading, or a link"
    return tx
