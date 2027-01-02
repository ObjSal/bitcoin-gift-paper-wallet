#!/usr/bin/env python3
"""
SegWit bills with a separate backup key, with real testnet4 coins. Started by hand.

Makes four bills on the generator page, saves their keys, pays all of them in one transaction,
and empties each in another way: from the link in its QR code, with the key typed (two ways), and
with the backup file. The transactions come from mempool.space, and their witness must name the
right key. All coins except fees and one tip of 500 sats go back, also after a failure.

It waits for no block. The pages come from this checkout, without the local server mode.
test_segwit_backup_bills.py rehearses it on a regtest node.

Usage:
    python3 tests/test_segwit_backup_bills_testnet4.py --save-to FOLDER [--key-file FILE]
    python3 tests/test_segwit_backup_bills_testnet4.py --save-to FOLDER --finish
        after a run that was stopped: only sends back what is still on the bills in FOLDER

The funding key comes from the environment, TESTNET4_WIF and TESTNET4_ADDRESS (a SegWit address,
tb1q...), or from FILE with the lines TESTNET4_WIF=... and TESTNET4_ADDRESS=... Coins go back to
that address, or to the one given with --return-to.

FOLDER and FILE must lie outside the repository. FOLDER keeps the picture, the key and the backup
file of each bill. No key is printed.
"""

import argparse
import json
import os
import pathlib
import sys
import time
from decimal import Decimal
from urllib.error import HTTPError, URLError
from urllib.request import Request, urlopen

from playwright.sync_api import TimeoutError as PlaywrightTimeout, sync_playwright

from backup_bill_steps import (
    MAINNET_FEES, ROOT, Person, explain, key_used, new_bill, open_coins, script_of, send, wif_to_private_key)
from bitcoin_crypto import (
    bech32_decode, build_signed_segwit_sweep_tx, derive_segwit_address_from_privkey)
from test_pages_static import static_host
from test_segwit_backup_key import js

# For each bill: the way to empty it, the number of coins on it, and the tip
PLAN = [("link", 1, ("sats", 500)), ("second address", 2, "0"), ("kind chosen", 1, "0"), ("file", 1, None)]
WAIT = 180   # seconds for mempool.space to show a transaction
BILL_KEY = "bill_key.json"
MAX_RATE = 50   # sat/vB
DUST = 330   # sats; nodes refuse smaller outputs


class LiveExplorer:
    """The real mempool.space. relay: the browser's requests go through Python, for a
    computer where only Python knows the proxy."""

    path = "/testnet4/api/"

    def __init__(self, relay=False):
        self.relay = relay

    def answer(self, method, path, body=None):
        request = Request(f"https://mempool.space{path}", method=method, data=body and body.encode(),
                          headers={"User-Agent": "test", "Content-Type": "text/plain"})
        try:
            with urlopen(request, timeout=30) as response:
                return response.status, response.read().decode()
        except HTTPError as error:
            return error.code, error.read().decode(errors="replace")


class Testnet4:
    """What the script itself asks the explorer"""

    def __init__(self, explorer):
        self.explorer = explorer

    def ask(self, path):
        """The answer, or None: too many requests, not known yet, or no connection"""
        try:
            status, text = self.explorer.answer("GET", f"/testnet4/api/{path}")
        except (URLError, TimeoutError, ConnectionError):
            return None
        return json.loads(text) if status == 200 else None

    def coins(self, address):
        found = self.ask(f"address/{address}/utxo")
        return None if found is None else {(c["txid"], c["vout"]): c["value"] for c in found}

    def wait(self, ask, good, what):
        end = time.monotonic() + WAIT
        while True:
            answer = ask()
            if answer is not None and good(answer):
                return answer
            assert time.monotonic() < end, f"mempool.space did not show {what} within {WAIT} s"
            time.sleep(3)

    def send(self, tx):
        status, text = self.explorer.answer("POST", "/testnet4/api/tx", tx)
        assert status == 200, f"mempool.space refused a transaction: {text}"
        return text.strip()


class LivePerson(Person):
    """Looks at mempool.space, not at a node"""

    def __init__(self, browser, base, explorer):
        super().__init__(browser, "testnet4", base, explorer)
        self.chain = Testnet4(explorer)
        # mempool.space has several servers: one can show a coin that another does not know yet.
        self.patience = WAIT

    def pass_on(self, route, method, path, body):
        if isinstance(self.explorer, LiveExplorer) and not self.explorer.relay:
            route.continue_()   # the browser asks by itself, as on the live site
        else:
            super().pass_on(route, method, path, body)

    def coins(self, bill):
        return self.chain.wait(lambda: self.chain.coins(bill.address), lambda _coins: True, "a balance")

    def assert_empty(self, bill):
        self.chain.wait(lambda: self.chain.coins(bill.address), lambda coins: not coins, "that the bill is empty")

    def transaction(self, txid):
        tx = self.chain.wait(lambda: self.chain.ask(f"tx/{txid}"), lambda _tx: True, "the transaction")
        return {"txid": tx["txid"], "weight": tx["weight"],   # in the form of Bitcoin Core
                "vin": [{"txid": i["txid"], "vout": i["vout"], "txinwitness": i["witness"]} for i in tx["vin"]],
                "vout": [{"scriptPubKey": {"hex": o["scriptpubkey"]}, "value": Decimal(o["value"]) / 10**8}
                         for o in tx["vout"]]}


def save_new(path, data):
    """Never over another file, and for this user only"""
    with open(os.open(path, os.O_WRONLY | os.O_CREAT | os.O_EXCL, 0o600), "wb") as file:
        file.write(data)
        file.flush()
        os.fsync(file.fileno())


def read_settings(path=None):
    """{name: value} of the two settings, from the file if there is one, else from the environment"""
    if path is None:
        found = os.environ
    else:
        lines = [line.strip().removeprefix("export ") for line in path.read_text().splitlines()]
        found = {name.strip(): value.strip().strip("\"'") for name, equals, value in
                 (line.partition("=") for line in lines if not line.startswith("#")) if equals}
    return {name: found.get(name, "") for name in ("TESTNET4_WIF", "TESTNET4_ADDRESS")}


def funding_key(settings):
    """The private key as bytes, if it opens the address in the settings"""
    try:
        found = wif_to_private_key(settings["TESTNET4_WIF"])
        key = bytes(found["private_key"])
        fits = (not found["mainnet"] and found["compressed"] and settings["TESTNET4_ADDRESS"]
                == derive_segwit_address_from_privkey(key, "testnet4")["address"])
    except Exception:   # its text could say something about the key
        fits = False
    if not fits:
        sys.exit("TESTNET4_WIF is missing, is no key for a test network, or does not open the SegWit "
                 "address TESTNET4_ADDRESS.")
    return key


def save_bill(folder, bill):
    """Everything that opens the bill, before it gets coins"""
    place = folder / bill.address
    place.mkdir(mode=0o700)
    save_new(place / BILL_KEY, json.dumps(
        {"address": bill.address, "network": "testnet4", "type": bill.kind, "bill_private_key_wif": bill.key,
         "sweep_link": bill.link}, indent=2).encode())
    save_new(place / "bill.png", bill.png)
    save_new(place / bill.file_name, bill.file)


def as_list(coins):
    return [{"txid": txid, "vout": vout, "value_sat": value} for (txid, vout), value in coins.items()]


def check_connection(person):
    """Before any coin moves: the sweep page gets the fee rates of testnet4."""
    page = person.page
    page.goto(f"{person.base}/sweep.html")
    page.wait_for_load_state("networkidle")
    page.select_option("#networkSelect", "testnet4")
    try:
        page.wait_for_function("""mainnet => {
            const rate = document.querySelector('[data-speed="low"]').textContent.match(/^Low: ([0-9.]+)$/);
            return rate && Number(rate[1]) !== mainnet;
        }""", arg=MAINNET_FEES["hourFee"])
    except PlaywrightTimeout:
        raise AssertionError("the browser does not reach mempool.space; try --relay. Nothing was sent") from None


def build_payment(chain, key, address, bills, plan, each, rate):
    """One transaction with every coin of the bills, and the rest back to the same address"""
    coins = chain.wait(lambda: chain.coins(address), lambda _coins: True, "the coins of the funding key")
    outputs = [{"address": bill.address, "value": each} for bill, (_way, count, _tip) in zip(bills, plan)
               for _ in range(count)]
    fee = rate * (11 + 69 * len(coins) + 43 * len(outputs) + 31)
    rest = sum(coins.values()) - each * len(outputs) - fee
    assert coins and rest >= DUST, (f"{address} holds {sum(coins.values())} sats, and about "
                                    f"{each * len(outputs) + fee + DUST} are needed. Nothing was sent")
    return build_signed_segwit_sweep_tx(key, as_list(coins), address, rest, outputs)


def rescue(chain, address, wif, back, rate):
    """Coins that are still on a bill go back with the bill's key. Returns their number."""
    coins = chain.wait(lambda: chain.coins(address), lambda _coins: True, "a balance")
    if not coins:
        return 0
    private = bytes(wif_to_private_key(wif)["private_key"])
    parts = js("deriveSegwitBackupFromBillKey", private, "testnet4")
    assert parts["address"] == address, "the saved key belongs to another address"
    amount = sum(coins.values()) - rate * js("segwitBackupSweepVsize", False, len(coins), [back])
    assert amount >= DUST, f"too few sats to move at this rate: {sum(coins.values())}"
    chain.send(js("buildSignedSegwitBackupSweepTx", private, parts["billPubkey"], parts["backupPubkey"],
                  as_list(coins), back, amount, None))
    return len(coins)


def finish(explorer, folder, back, rate=1, say=print):
    """Send back what is still on the bills saved in the folder. True if none is left."""
    chain, good = Testnet4(explorer), True
    saved = sorted(folder.glob(f"*/{BILL_KEY}"))
    for path in saved:
        try:
            bill = json.loads(path.read_text())
            count = rescue(chain, bill["address"], bill["bill_private_key_wif"], back, rate)
            say(f"{path.parent.name}: " + (f"{count} coin(s) sent back to {back}" if count else "empty"))
        except Exception as error:
            good = False
            say(f"Coins may still be on {path.parent.name}. {explain(error)}")
    say(f"{len(saved)} saved bills looked at")
    return good and bool(saved)


def return_rest(chain, key, address, txid, back, rate):
    """The change of the payment goes to another address, if one was given."""
    coins = chain.wait(lambda: chain.coins(address), lambda c: (txid, 0) in c, "the change of the payment")
    amount = sum(coins.values()) - rate * (11 + 69 * len(coins) + 43)
    chain.send(build_signed_segwit_sweep_tx(key, as_list(coins), back, amount))
    return amount


def run(browser, base, explorer, key, back, folder, each=3_000, rate=1, plan=PLAN, say=print):
    """True if every way in worked. Coins that are left go back in any case."""
    chain = Testnet4(explorer)
    address = derive_segwit_address_from_privkey(key, "testnet4")["address"]
    person = LivePerson(browser, base, explorer)
    bills, paid, good = [], None, True
    left = {}   # bills with coins on them: address -> (bill, number of coins)
    try:
        for _ in plan:
            bills.append(new_bill(person))
            save_bill(folder, bills[-1])
        say(f"{len(bills)} bills made and saved in {folder}")
        check_connection(person)
        payment = build_payment(chain, key, address, bills, plan, each, rate)
        # Before it is sent: an error can hide that it arrived.
        left = {bill.address: (bill, count) for bill, (_way, count, _tip) in zip(bills, plan)}
        paid = chain.send(payment)
        say(f"paid: https://mempool.space/testnet4/tx/{paid}")
        for bill, (way, count, tip) in zip(bills, plan):
            try:
                person.asked_again = 0
                chain.wait(lambda b=bill: chain.coins(b.address), lambda c, n=count: len(c) == n, "the coins")
                open_coins(person, bill, way)
                if person.asked_again:
                    say(f"      {way}: the page saw no coins at first, asked again {person.asked_again} time(s)")
                tx = send(person, bill, fee=rate, tip=tip, to=(back, script_of(back)))
                del left[bill.address]
                person.assert_all_well()
                items = {len(i["txinwitness"]) for i in tx["vin"]}
                say(f"PASS  {way}: {count} coin(s), {items.pop()} items in the witness, the "
                    f"{key_used(tx, bytes.fromhex(bill.script))} key. https://mempool.space/testnet4/tx/{tx['txid']}")
            except Exception as error:
                good = False
                say(f"FAIL  {way}: {explain(error, [person])}")
                person.messages.clear()
                person.problems.clear()
        person.assert_never_sent(bills)
    except Exception as error:
        good = False
        say(f"FAIL  {explain(error, [person])}")
    finally:
        for bill, _count in left.values():
            try:
                count = rescue(chain, bill.address, bill.key, back, rate)
                say(f"{bill.address}: " + (f"{count} coin(s) sent back" if count else "no coins seen"))
            except Exception as error:
                say(f"Coins may still be on {bill.address}. {explain(error)}")
        if left:
            good = False
            say("Run this again with --finish to look for coins that are still on a bill.")
        if paid and back != address:
            try:
                say(f"{return_rest(chain, key, address, paid, back, rate):,} sats of change sent to {back}")
            except Exception as error:
                good = False
                say(f"The change is still on {address}, the address of the funding key. {explain(error)}")
        person.context.close()
    return good


def outside(path):
    path = pathlib.Path(path).expanduser().resolve()
    if path == ROOT or ROOT in path.parents:
        raise argparse.ArgumentTypeError("must lie outside the repository")
    return path


def testnet_address(text):
    hrp, _version, _program, _spec = bech32_decode(text)
    if hrp != "tb":
        raise argparse.ArgumentTypeError("not a tb1... address")
    return text.lower()


def main():
    parser = argparse.ArgumentParser(description=__doc__, formatter_class=argparse.RawDescriptionHelpFormatter)
    parser.add_argument("--save-to", type=outside, metavar="FOLDER", required=True)
    parser.add_argument("--key-file", type=outside, metavar="FILE", help="instead of the environment")
    parser.add_argument("--return-to", type=testnet_address, metavar="ADDRESS", help="instead of TESTNET4_ADDRESS")
    parser.add_argument("--finish", action="store_true", help="only send back what is on the saved bills")
    parser.add_argument("--sats", type=int, default=3_000, help="for each of the five coins (3000)")
    parser.add_argument("--rate", type=int, default=1, help="sat/vB for every transaction (1)")
    parser.add_argument("--relay", action="store_true",
                        help="if the browser cannot reach mempool.space but Python can")
    args = parser.parse_args()

    if args.rate > MAX_RATE:
        parser.error(f"a rate above {MAX_RATE} sat/vB looks like a typing error")
    if args.rate < 1 or args.sats < 1_000 + 400 * args.rate:
        parser.error("too few sats for this rate")
    settings = read_settings(args.key_file)
    if args.finish:
        back = args.return_to or testnet_address(settings["TESTNET4_ADDRESS"])
        return 0 if finish(LiveExplorer(), args.save_to, back, args.rate) else 1
    key = funding_key(settings)
    back = args.return_to or settings["TESTNET4_ADDRESS"]
    args.save_to.mkdir(mode=0o700, parents=True, exist_ok=True)
    with static_host() as (base, _served), sync_playwright() as p:
        browser = p.chromium.launch()
        good = run(browser, base, LiveExplorer(args.relay), key, back, args.save_to, args.sats, args.rate)
        browser.close()
    print("\nAll ways passed" if good else "\nFAILED")
    return 0 if good else 1


if __name__ == "__main__":
    sys.exit(main())
