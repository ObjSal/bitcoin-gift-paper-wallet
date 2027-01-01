#!/usr/bin/env python3
"""
Playwright UI test for Bitcoin Gift Wallet — chained sweep and recovery.

Tests the full browser UI flow across 4 pages:
  1. Generate 3 Taproot+backup wallets via the Generator page
  2. Fund Address 1 via the Faucet page (1.0 BTC)
  3. Sweep Address 1 → Address 2 via the Sweep page (tweaked WIF key-path)
  4. Recover Address 2 → Address 3 via the Recovery page (backup key script-path)
  5. Verify the fee chain: 1.0 BTC - sweep_fee - recover_fee = final_amount
  6. Several coins: SegWit, Taproot without and with a backup key, and recovery,
     each address filled and emptied twice
  7. Take the coins of a SegWit bill back with nothing but its downloaded backup
  8. A SegWit bill with a separate backup key: swept from its link and with the key typed,
     and taken back with nothing but its backup file, one and several coins each
  9. The fee rate of taking back a Taproot bill: one and several coins, to each kind of address

Requires:
  - Bitcoin Core (bitcoind + bitcoin-cli) installed and in PATH
  - Python Playwright: pip install playwright && playwright install chromium

Usage:
    python3 test_ui_playwright.py              # headless (CI/CD default)
    python3 test_ui_playwright.py --headed     # visible browser for debugging
"""

import json
import math
import os
import signal
import shutil
import socket
import subprocess
import sys
import time
import traceback
from urllib.request import Request, urlopen
from urllib.error import URLError


# ============================================================
# Configuration
# ============================================================

_TEST_DIR = os.path.dirname(os.path.abspath(__file__))
_PROJECT_ROOT = os.path.dirname(_TEST_DIR)
SCREENSHOT_DIR = os.path.join(_PROJECT_ROOT, "test-screenshots")
SERVER_READY_TIMEOUT = 90   # seconds (bitcoind mines 101 blocks at startup)
ACTION_TIMEOUT = 30_000     # ms — for button clicks that trigger API calls
STEP_TIMEOUT = 15_000       # ms — for card transitions

sys.path.insert(0, os.path.join(_PROJECT_ROOT, "server"))
from bitcoin_crypto import (  # noqa: E402
    derive_segwit_backup_address, generate_segwit_address, generate_taproot_address,
    private_key_to_public_key)


# ============================================================
# Server lifecycle
# ============================================================

def find_free_port():
    """Find an available TCP port."""
    with socket.socket(socket.AF_INET, socket.SOCK_STREAM) as s:
        s.bind(("127.0.0.1", 0))
        return s.getsockname()[1]


def start_server(port):
    """Start server.py --regtest as a subprocess, wait for HTTP readiness.

    Uses os.setsid() to create a new process group so that both the server
    and its child bitcoind can be cleaned up together on shutdown.
    """
    proc = subprocess.Popen(
        [sys.executable, os.path.join(_PROJECT_ROOT, "server", "server.py"), str(port), "--regtest"],
        cwd=_PROJECT_ROOT,
        stdout=subprocess.DEVNULL,
        stderr=subprocess.PIPE,
        start_new_session=True,  # creates new process group (pgid = proc.pid)
    )
    # Poll HTTP endpoint until server is ready
    for i in range(SERVER_READY_TIMEOUT):
        try:
            urlopen(f"http://127.0.0.1:{port}/", timeout=2)
            return proc
        except (URLError, ConnectionRefusedError, OSError):
            time.sleep(1)
        if proc.poll() is not None:
            stderr = proc.stderr.read().decode(errors="replace") if proc.stderr else ""
            raise RuntimeError(
                f"Server exited prematurely (rc={proc.returncode})\n{stderr}")
    proc.kill()
    raise RuntimeError(
        f"Server failed to become ready within {SERVER_READY_TIMEOUT}s")


def stop_server(proc):
    """Gracefully stop the server and its child bitcoind process.

    Sends SIGINT first (triggers KeyboardInterrupt → clean shutdown with
    bitcoind stop + temp dir cleanup). Falls back to killing the entire
    process group if graceful shutdown times out.
    """
    if not proc or proc.poll() is not None:
        return

    pgid = os.getpgid(proc.pid)

    # 1. Send SIGINT → triggers server's KeyboardInterrupt handler
    #    which calls _regtest_node.stop() (stops bitcoind, cleans datadir)
    try:
        os.kill(proc.pid, signal.SIGINT)
        proc.wait(timeout=20)
        print("  Server stopped gracefully.")
        return
    except (subprocess.TimeoutExpired, OSError):
        pass

    # 2. SIGINT didn't work — kill the entire process group
    try:
        os.killpg(pgid, signal.SIGTERM)
        proc.wait(timeout=10)
        print("  Server process group terminated.")
        return
    except (subprocess.TimeoutExpired, OSError):
        pass

    # 3. Last resort — force kill the process group
    try:
        os.killpg(pgid, signal.SIGKILL)
        proc.wait(timeout=5)
        print("  Server process group force-killed.")
    except (OSError, subprocess.TimeoutExpired):
        pass


# ============================================================
# Screenshot helper
# ============================================================

def screenshot(page, name):
    """Save a screenshot checkpoint."""
    os.makedirs(SCREENSHOT_DIR, exist_ok=True)
    path = os.path.join(SCREENSHOT_DIR, f"{name}.png")
    page.screenshot(path=path)
    print(f"    📸 {name}.png")


# ============================================================
# DOM extraction helpers
# ============================================================

def extract_wallet_details(page, kind="taproot_tweaked"):
    """Extract wallet details from #walletDetails after generation.

    Parses .detail-row elements, matching labels by prefix to handle
    unicode em-dash characters in label text.
    """
    details = page.evaluate("""
        () => {
            const rows = document.querySelectorAll('#walletDetails .detail-row');
            const result = {};
            rows.forEach(row => {
                const label = row.querySelector('.label')?.textContent?.trim() || '';
                const value = row.querySelector('.value')?.textContent?.trim() || '';
                if (label) result[label] = value;
            });
            return result;
        }
    """)

    def find_by_prefix(prefix):
        for label, value in details.items():
            if label.startswith(prefix):
                return value
        return None

    address = details.get("Address", "")
    bill_wif = find_by_prefix("Tweaked Private Key (WIF)" if kind == "taproot_tweaked"
                              else "Private Key (WIF)")
    backup_wif = find_by_prefix("Backup Private Key (WIF)")
    internal_pubkey = find_by_prefix("Internal Public Key")

    prefix = "bcrt1q" if kind == "segwit" else "bcrt1p"
    assert address.startswith(prefix), f"Expected a {prefix}... address, got: {address}"
    assert bool(backup_wif) == (kind == "taproot_tweaked"), f"{kind}: backup key"
    assert bill_wif, "Failed to extract bill WIF from wallet details"

    return {
        "address": address,
        "bill_wif": bill_wif,
        "backup_wif": backup_wif,
        "internal_pubkey": internal_pubkey,
    }


def extract_result_data(page):
    """Extract transaction result from #resultBox (.info-label/.info-value pairs).

    Works for both sweep ("Amount Sent") and recovery ("Amount Recovered").
    """
    data = page.evaluate("""
        () => {
            const box = document.getElementById('resultBox');
            const labels = box.querySelectorAll('.info-label');
            const values = box.querySelectorAll('.info-value');
            const result = {};
            for (let i = 0; i < labels.length; i++) {
                result[labels[i].textContent.trim()] = values[i].textContent.trim();
            }
            return result;
        }
    """)

    # Parse "99,999,776 sats (0.99999776 BTC)" → integer sats
    amount_text = data.get("Amount Sent") or data.get("Amount Recovered", "")
    amount_sat = int(amount_text.split(" sats")[0].replace(",", ""))

    fee_text = data.get("Fee", "")
    fee_sat = int(fee_text.split(" sats")[0].replace(",", ""))

    tip_text = data.get("Tip", "")
    tip_sat = int(tip_text.split(" sats")[0].replace(",", "")) if tip_text else 0

    return {
        "txid": data.get("Transaction ID", ""),
        "amount_sat": amount_sat,
        "fee_sat": fee_sat,
        "tip_sat": tip_sat,
        "dest_address": data.get("Destination", ""),
    }


# ============================================================
# Page interaction functions
# ============================================================

def generate_wallet(page, base_url, wallet_index, kind="taproot_tweaked"):
    """Generate a wallet on the Generator page: segwit, taproot, or taproot_tweaked (with backup)."""
    page.goto(f"{base_url}/")
    page.wait_for_load_state("networkidle")

    page.click("#optSegwit" if kind == "segwit" else "#optTaproot")
    if kind != "segwit":
        page.set_checked("#backupCheckbox", kind == "taproot_tweaked")

    # Select regtest network
    page.select_option("#networkSelect", "regtest")

    # Click Generate
    page.click("#generateBtn")

    # Wait for results to appear
    page.wait_for_selector("#results.visible", timeout=ACTION_TIMEOUT)

    # Extract wallet details
    wallet = extract_wallet_details(page, kind)
    screenshot(page, f"step{wallet_index + 1}_generate_wallet_{wallet_index + 1}")

    return wallet


def fund_via_faucet(page, base_url, address):
    """Fund an address with 1.0 BTC via the Faucet page."""
    page.goto(f"{base_url}/faucet.html")
    page.wait_for_load_state("networkidle")

    # Enter address
    page.fill("#addressInput", address)

    # Amount defaults to 1.0 — leave as-is

    # Click Fund
    page.click("#fundBtn")

    # Wait for result card
    page.wait_for_selector("#resultCard.visible", timeout=ACTION_TIMEOUT)

    # Verify result
    result_address = page.text_content("#resultAddress").strip()
    assert result_address == address, \
        f"Faucet result address mismatch: {result_address} != {address}"

    result_status = page.text_content("#resultStatus").strip()
    assert "Confirmed" in result_status, \
        f"Expected 'Confirmed' in faucet status, got: {result_status}"

    screenshot(page, "step4_fund_faucet")


def sweep_funds(page, base_url, bill_wif, expected_source, dest_addr,
                tip=True, label="sweep", kind="taproot_tweaked"):
    """Sweep from bill_wif to dest_addr via the Sweep page.

    If tip=True (default), keeps the default 0.99% tip and verifies it.
    If tip=False, clicks "No Tip" and verifies tip is 0.

    Returns dict with txid, amount_sat, fee_sat, tip_sat, dest_address.
    """
    page.goto(f"{base_url}/sweep.html")
    page.wait_for_load_state("networkidle")

    # --- Step 1: Enter private key ---
    page.fill("#wifInput", bill_wif)

    page.check(f'input[name="addrType"][value="{kind}"]')

    # Select regtest network
    page.select_option("#networkSelect", "regtest")

    # Click Derive Address
    page.click("#btnDerive")
    page.wait_for_selector("#cardStep2:not(.hidden)", timeout=STEP_TIMEOUT)

    # Verify derived address
    derived = page.text_content("#derivedAddress").strip()
    assert derived == expected_source, \
        f"Sweep: derived address mismatch: {derived} != {expected_source}"

    screenshot(page, f"{label}_derived")

    # --- Step 2: Check balance ---
    page.click("#btnCheckBalance")
    page.wait_for_selector("#cardStep3:not(.hidden)", timeout=STEP_TIMEOUT)

    screenshot(page, f"{label}_balance")

    # --- Step 3: Sweep ---
    page.fill("#destAddress", dest_addr)
    # Expand the collapsible fee rate section before filling
    page.click("#feeRateToggle")
    page.fill("#feeRate", "2")
    # Expand the tip section
    page.click("#tipToggle")
    if tip:
        # Verify the default 0.99% tip preset is active
        active_tip = page.text_content('.tip-preset.active')
        assert active_tip and "0.99%" in active_tip, \
            f"Expected default 0.99% tip preset active, got: {active_tip}"
    else:
        # Click "No Tip" to disable the tip
        page.click('.tip-preset[data-pct="0"]')

    page.click("#btnSweep")
    page.wait_for_selector("#cardResult:not(.hidden)", timeout=ACTION_TIMEOUT)

    # Verify "Transaction Confirmed"
    heading = page.text_content("#resultHeading").strip()
    assert "Confirmed" in heading, \
        f"Sweep: expected 'Confirmed', got: {heading}"

    result = extract_result_data(page)

    # Verify destination
    assert result["dest_address"] == dest_addr, \
        f"Sweep destination mismatch: {result['dest_address']} != {dest_addr}"

    screenshot(page, f"{label}_confirmed")
    return result


def recover_funds(page, base_url, backup_wif, internal_pubkey,
                  expected_source, dest_addr, label="recover"):
    """Recover via backup key to dest_addr via the Recovery page.

    Returns dict with txid, amount_sat, fee_sat, tip_sat, dest_address.
    """
    page.goto(f"{base_url}/recover.html")
    page.wait_for_load_state("networkidle")

    # --- Step 1: Enter backup key details ---
    page.fill("#backupWifInput", backup_wif)
    page.fill("#internalPubkeyInput", internal_pubkey)

    # Select regtest network
    page.select_option("#networkSelect", "regtest")

    # Click Reconstruct Address
    page.click("#btnDerive")
    page.wait_for_selector("#cardStep2:not(.hidden)", timeout=STEP_TIMEOUT)

    # Verify reconstructed address
    derived = page.text_content("#derivedAddress").strip()
    assert derived == expected_source, \
        f"Recover: reconstructed address mismatch: {derived} != {expected_source}"

    screenshot(page, f"{label}_derived")

    # --- Step 2: Check balance ---
    page.click("#btnCheckBalance")
    page.wait_for_selector("#cardStep3:not(.hidden)", timeout=STEP_TIMEOUT)

    screenshot(page, f"{label}_balance")

    # --- Step 3: Recover ---
    page.fill("#destAddress", dest_addr)
    page.fill("#feeRate", "2")

    page.click("#btnRecover")
    page.wait_for_selector("#cardResult:not(.hidden)", timeout=ACTION_TIMEOUT)

    # Verify "Transaction Confirmed"
    heading = page.text_content("#resultHeading").strip()
    assert "Confirmed" in heading, \
        f"Recover: expected 'Confirmed', got: {heading}"

    result = extract_result_data(page)

    # Verify destination
    assert result["dest_address"] == dest_addr, \
        f"Recover destination mismatch: {result['dest_address']} != {dest_addr}"

    screenshot(page, f"{label}_confirmed")
    return result


# ============================================================
# Several coins
# ============================================================

COIN = 30_000_000  # sats

# Size of a transaction with n coins and one output of `out` vB.
VSIZE = {
    "segwit": lambda n, out: 11 + n * 69 + out,
    "taproot": lambda n, out: 11 + n * 58 + out,
    "taproot_tweaked": lambda n, out: 11 + n * 58 + out,
    "recovery": lambda n, out: math.ceil(10.5 + n * 74.75 + out),
}


def new_destination(p2wsh=False):
    """(address, size of an output to it in vB)"""
    if not p2wsh:
        return generate_segwit_address("regtest")["address"], 31
    keys = [private_key_to_public_key(os.urandom(32)) for _ in range(2)]
    return derive_segwit_backup_address(*keys, "regtest")["address"], 43


def api(base_url, path, payload):
    request = Request(f"{base_url}{path}", data=json.dumps(payload).encode(),
                      headers={"Content-Type": "application/json"})
    with urlopen(request, timeout=30) as response:
        return json.loads(response.read())


def coins_at(base_url, address):
    """[(txid, sats)] as the node says, in blocks only."""
    found = api(base_url, "/api/utxos", {"address": address, "network": "regtest"})
    return [(c["txid"], c["value_sat"]) for c in found["utxos"]]


def spend_several_coins(page, base_url, kind, index):
    """Fill an address with 3 coins and empty it, then again with 4, to a P2WSH address."""
    wallet = generate_wallet(page, base_url, index,
                             "taproot_tweaked" if kind == "recovery" else kind)
    address = wallet["address"]
    for count in (3, 4):
        for _ in range(count):
            api(base_url, "/api/faucet", {"address": address, "amount": COIN / 1e8})
        assert [sats for _, sats in coins_at(base_url, address)] == [COIN] * count, \
            f"{kind}: the address does not hold {count} coins"
        destination, out = new_destination(p2wsh=count == 4)
        label = f"step12_{kind}_{count}_coins"
        if kind == "recovery":
            result = recover_funds(page, base_url, wallet["backup_wif"],
                                   wallet["internal_pubkey"], address, destination, label=label)
        else:
            result = sweep_funds(page, base_url, wallet["bill_wif"], address, destination,
                                 tip=False, label=label, kind=kind)
        fee = VSIZE[kind](count, out) * 2
        assert result["fee_sat"] == fee, f"{kind}: fee {result['fee_sat']}, expected {fee}"
        assert result["amount_sat"] == COIN * count - fee, f"{kind}: amount {result['amount_sat']}"
        # One transaction took every coin and is in a block.
        assert coins_at(base_url, destination) == [(result["txid"], result["amount_sat"])], \
            f"{kind}: another amount arrived"
        assert coins_at(base_url, address) == [], f"{kind}: coins are left"
        print(f"  {kind}: {count} coins, {result['amount_sat']:,} sats, fee {fee}")


def take_back_with_backup_file(page, base_url, index):
    """Only the downloaded file goes from the generator to the sweep page."""
    wallet = generate_wallet(page, base_url, index, "segwit")
    with page.expect_download() as download:
        page.click("#downloadBillKeyBtn")
    with open(download.value.path(), encoding="utf-8") as file:
        backup = json.load(file)
    same = backup["bill_private_key_wif"] == wallet["bill_wif"]
    assert same, "the backup holds another key than the bill"
    assert (backup["address"], backup["network"]) == (wallet["address"], "regtest")
    del wallet

    api(base_url, "/api/faucet", {"address": backup["address"], "amount": COIN / 1e8})
    destination = generate_segwit_address("regtest")["address"]
    result = sweep_funds(page, base_url, backup["bill_private_key_wif"], backup["address"],
                         destination, tip=False, label="step13_backup_file", kind=backup["type"])
    assert coins_at(base_url, destination) == [(result["txid"], result["amount_sat"])]
    assert coins_at(base_url, backup["address"]) == [], "coins are left"
    print(f"  {result['amount_sat']:,} sats came back")


def node(*command):
    """Ask the node of server.py."""
    done = subprocess.run(
        ["bitcoin-cli", "-regtest", "-rpcport=18443", "-rpcuser=test", "-rpcpassword=test", *command],
        capture_output=True, text=True, timeout=30)
    assert done.returncode == 0, f"bitcoin-cli {command[0]} failed"
    return done.stdout.strip()


def spend_backup_key_bill(page, base_url, how, count):
    """A SegWit bill with a separate backup key, made and downloaded on the generator page."""
    page.goto(f"{base_url}/")
    page.wait_for_load_state("networkidle")
    page.evaluate("""() => {
        const draw = QRGenerator.generateQR;
        window.__qr = [];
        QRGenerator.generateQR = (text, ...rest) => { window.__qr.push(text); return draw(text, ...rest); };
    }""")
    page.select_option("#networkSelect", "regtest")
    page.check("#segwitBackupCheckbox")
    page.click("#generateBtn")
    page.wait_for_selector("#results.visible", timeout=ACTION_TIMEOUT)
    wallet = extract_wallet_details(page, "segwit")
    address, wif = wallet["address"], wallet["bill_wif"]
    link, = [text for text in page.evaluate("() => window.__qr") if "sweep.html" in text]
    with page.expect_download() as download:
        page.click("#downloadSegwitBackupBtn")
    with open(download.value.path(), encoding="utf-8") as saved:
        file = saved.read()
    script = json.loads(file)["script_hex"]
    clean = wif not in file
    assert clean, "the backup file holds the bill's key"
    for _ in range(count):
        api(base_url, "/api/faucet", {"address": address, "amount": COIN / 1e8})
    destination, _out = new_destination(p2wsh=count > 1)

    page.goto("about:blank")
    if how == "file":
        page.goto(f"{base_url}/recover.html")
        page.wait_for_load_state("networkidle")
        with page.expect_file_chooser() as chooser:
            page.click("text=Import Backup Recovery")
        chooser.value.set_files({"name": "backup.json", "mimeType": "application/json",
                                 "buffer": file.encode()})
    elif how == "link":
        page.goto(link)
        page.wait_for_load_state("networkidle")
        page.click("#btnDerive")
    else:
        page.goto(f"{base_url}/sweep.html")
        page.wait_for_load_state("networkidle")
        page.fill("#wifInput", wif)
        page.select_option("#networkSelect", "regtest")
        page.click("#btnDerive")
        page.click("#btnCheckBalance")
        page.click("#btnOtherAddress")
    if how != "typed":
        page.wait_for_selector("#cardStep2:not(.hidden)", timeout=STEP_TIMEOUT)
        page.click("#btnCheckBalance")
    page.wait_for_selector("#cardStep3:not(.hidden)", timeout=STEP_TIMEOUT)
    assert page.text_content("#derivedAddress") == address, f"{how}: another address"

    page.fill("#destAddress", destination)
    if how != "file":
        page.click("#feeRateToggle")
        page.click("#tipToggle")
        page.click('.tip-preset[data-pct="0"]')
    page.fill("#feeRate", "7")
    page.click("#btnRecover" if how == "file" else "#btnSweep")
    page.wait_for_selector("#cardResult:not(.hidden)", timeout=ACTION_TIMEOUT)
    result = extract_result_data(page)

    # The rest is read from the block.
    tx = json.loads(node("getrawtransaction", result["txid"], "1", node("getbestblockhash")))
    assert len(tx["vin"]) == count, f"{how}: not all coins were moved"
    witness = [coin["txinwitness"] for coin in tx["vin"]]
    for items in witness:
        assert items[1:] == (["", script] if how == "file" else [script]), f"{how}: signed by another key"
    fee = COIN * count - result["amount_sat"]
    assert coins_at(base_url, destination) == [(result["txid"], result["amount_sat"])], f"{how}: another amount"
    assert coins_at(base_url, address) == [], f"{how}: coins are left"
    worst = (tx["weight"] + sum(72 - len(items[0]) // 2 for items in witness) + 3) // 4
    assert fee == result["fee_sat"] == worst * 7, f"{how}: fee {fee}, shown {result['fee_sat']}"
    assert 7 <= fee / tx["vsize"] < 7 * 1.03, f"{how}: another fee rate than the chosen one"
    print(f"  {how}: {count} coins, {result['amount_sat']:,} sats, fee {fee}, "
          f"spent by the {'backup' if how == 'file' else 'bill'} key")


def spend_after_both_were_empty(page, base_url):
    """The second address was looked at too, then coins arrive at the first: an ordinary SegWit spend."""
    bill = generate_segwit_address("regtest")
    destination, _out = new_destination()
    page.goto(f"{base_url}/sweep.html")
    page.wait_for_load_state("networkidle")
    page.fill("#wifInput", bill["private_key_wif"])
    page.select_option("#networkSelect", "regtest")
    page.click("#btnDerive")
    page.click("#btnCheckBalance")
    page.click("#btnOtherAddress")
    page.wait_for_selector("#errorBox:has-text('none at the second address')", timeout=STEP_TIMEOUT)
    api(base_url, "/api/faucet", {"address": bill["address"], "amount": COIN / 1e8})
    page.click("#btnCheckBalance")
    page.wait_for_selector("#cardStep3:not(.hidden)", timeout=STEP_TIMEOUT)
    page.fill("#destAddress", destination)
    page.click("#btnSweep")
    page.wait_for_selector("#cardResult:not(.hidden)", timeout=ACTION_TIMEOUT)
    result = extract_result_data(page)
    assert coins_at(base_url, destination) == [(result["txid"], result["amount_sat"])], "another amount"
    assert coins_at(base_url, bill["address"]) == [], "coins are left"
    print(f"  first address after both were empty: {result['amount_sat']:,} sats")


def check_taproot_recovery_fee(page, base_url):
    """At 1 sat/vB, the lowest rate the node relays, a fee that is too low is refused."""
    destinations = {
        "witness_v0_keyhash": lambda: new_destination()[0],
        "witness_v1_taproot": lambda: generate_taproot_address("regtest")["address"],
        "witness_v0_scripthash": lambda: new_destination(p2wsh=True)[0]}
    wrong = []
    for kind, make_destination in destinations.items():
        for count, rate in ((n, r) for n in (1, 2, 5) for r in (1, 7)):
            bill = generate_taproot_address("regtest", backup_key=True)
            for _ in range(count):
                api(base_url, "/api/faucet", {"address": bill["address"], "amount": COIN / 1e8})
            page.goto(f"{base_url}/recover.html")
            page.wait_for_load_state("networkidle")
            page.fill("#backupWifInput", bill["backup_private_key_wif"])
            page.fill("#internalPubkeyInput", bill["internal_pubkey_hex"])
            page.select_option("#networkSelect", "regtest")
            page.click("#btnDerive")
            page.click("#btnCheckBalance")
            page.wait_for_selector("#cardStep3:not(.hidden)", timeout=STEP_TIMEOUT)
            page.fill("#destAddress", make_destination())
            page.fill("#feeRate", str(rate))
            shown = page.inner_text("#feeAmount")
            page.click("#btnRecover")
            page.wait_for_selector("#cardResult:not(.hidden)", timeout=ACTION_TIMEOUT)
            result = extract_result_data(page)
            tx = json.loads(node("getrawtransaction", result["txid"], "1", node("getbestblockhash")))
            assert len(tx["vin"]) == count and tx["vout"][0]["scriptPubKey"]["type"] == kind
            fee = COIN * count - round(tx["vout"][0]["value"] * 1e8)
            assert shown == f"{fee:,} sats" and result["fee_sat"] == fee, f"shown {shown}, paid {fee}"
            if fee != tx["vsize"] * rate:
                wrong.append(f"{kind}, {count} coins: {fee / tx['vsize']:.2f} instead of {rate} sat/vB")
    assert not wrong, "; ".join(wrong)
    print("  18 recoveries paid exactly the chosen rate")


# ============================================================
# Main test
# ============================================================

def main():
    # Check prerequisites
    for binary in ["bitcoind", "bitcoin-cli"]:
        if shutil.which(binary) is None:
            print(f"ERROR: '{binary}' not found in PATH. "
                  f"Install Bitcoin Core: brew install bitcoin")
            sys.exit(1)

    try:
        from playwright.sync_api import sync_playwright
    except ImportError:
        print("ERROR: playwright not installed.")
        print("  pip install playwright && playwright install chromium")
        sys.exit(1)

    headed = "--headed" in sys.argv

    print("=" * 60)
    print("Bitcoin Gift Wallet — Playwright UI Test")
    print("  Chained: Faucet → Sweep → Recovery")
    print("=" * 60)

    port = find_free_port()
    server_proc = None
    pw = None
    browser = None
    dialogs = []

    try:
        # Start regtest server
        print(f"\n--- Starting regtest server on port {port} ---")
        server_proc = start_server(port)
        base_url = f"http://127.0.0.1:{port}"
        print(f"  Server ready at {base_url}")

        # Launch browser
        pw = sync_playwright().start()
        browser = pw.chromium.launch(headless=not headed)
        page = browser.new_page()

        # Register dialog handler (capture unexpected alert() errors)
        def on_dialog(dialog):
            dialogs.append(dialog.message)
            dialog.dismiss()
        page.on("dialog", on_dialog)

        # ---- Step 1-3: Generate 6 Taproot+backup wallets ----
        print("\n--- Steps 1-3: Generate 6 Taproot+backup wallets ---")
        wallets = []
        for i in range(6):
            w = generate_wallet(page, base_url, i)
            wallets.append(w)
            print(f"  Wallet {i+1}: {w['address'][:20]}...{w['address'][-8:]}")

        addr1, addr2, addr3, addr4, addr5, addr6 = \
            (w["address"] for w in wallets)

        # ---- Step 4: Fund Address 1 via Faucet ----
        print("\n--- Step 4: Fund Address 1 via Faucet (1.0 BTC) ---")
        fund_via_faucet(page, base_url, addr1)
        print(f"  Funded: 1.0 BTC → Address 1")

        # ---- Step 5: Sweep Address 1 → Address 2 (with 0.99% tip) ----
        print("\n--- Step 5: Sweep Address 1 → Address 2 (with 0.99% tip) ---")
        sweep_result = sweep_funds(
            page, base_url,
            wallets[0]["bill_wif"],
            addr1, addr2,
            tip=True, label="step5_sweep_tip",
        )
        print(f"  Amount: {sweep_result['amount_sat']:,} sats")
        print(f"  Fee:    {sweep_result['fee_sat']:,} sats")
        print(f"  Tip:    {sweep_result['tip_sat']:,} sats")

        # ---- Step 6: Recover Address 2 → Address 3 ----
        print("\n--- Step 6: Recover Address 2 → Address 3 ---")
        recover_result = recover_funds(
            page, base_url,
            wallets[1]["backup_wif"],
            wallets[1]["internal_pubkey"],
            addr2, addr3,
            label="step6_recover",
        )
        print(f"  Amount: {recover_result['amount_sat']:,} sats")
        print(f"  Fee:    {recover_result['fee_sat']:,} sats")

        # ---- Step 7: Verify fee chain (with tip) ----
        print("\n--- Step 7: Verify Fee Chain (with tip) ---")
        initial_sats = 100_000_000
        sweep_fee = sweep_result["fee_sat"]
        sweep_tip = sweep_result["tip_sat"]
        recover_fee = recover_result["fee_sat"]
        total_deductions = sweep_fee + sweep_tip + recover_fee
        expected_final = initial_sats - total_deductions

        # Verify tip is 0.99% of the funded amount
        expected_tip = int(initial_sats * 0.99 / 100)
        assert sweep_tip == expected_tip, \
            (f"Tip mismatch: expected {expected_tip} (0.99% of {initial_sats}), "
             f"got {sweep_tip}")

        assert recover_result["amount_sat"] == expected_final, \
            (f"Fee chain mismatch: expected {expected_final}, "
             f"got {recover_result['amount_sat']} "
             f"(1.0 BTC - {sweep_fee} fee - {sweep_tip} tip - {recover_fee} fee)")

        # Print summary table
        print(f"\n  {'Step':<10} {'From':<12} {'To':<12} "
              f"{'Amount':>15} {'Fee':>10} {'Tip':>10}")
        print(f"  {'-'*10} {'-'*12} {'-'*12} {'-'*15} {'-'*10} {'-'*10}")
        print(f"  {'Faucet':<10} {'coinbase':<12} {'Address 1':<12} "
              f"{'100,000,000':>15} {'—':>10} {'—':>10}")
        print(f"  {'Sweep':<10} {'Address 1':<12} {'Address 2':<12} "
              f"{sweep_result['amount_sat']:>15,} {sweep_fee:>10,} {sweep_tip:>10,}")
        print(f"  {'Recover':<10} {'Address 2':<12} {'Address 3':<12} "
              f"{recover_result['amount_sat']:>15,} {recover_fee:>10,} {'—':>10}")
        print(f"\n  Total deductions: {total_deductions:,} sats"
              f" (fees: {sweep_fee + recover_fee:,}, tip: {sweep_tip:,})")
        print(f"  Fee chain: 100,000,000 - {sweep_fee:,} - {sweep_tip:,}"
              f" - {recover_fee:,} = {expected_final:,} ✓")

        # ---- Step 8: Fund Address 4 for no-tip test ----
        print("\n--- Step 8: Fund Address 4 via Faucet (1.0 BTC) ---")
        fund_via_faucet(page, base_url, addr4)
        print(f"  Funded: 1.0 BTC → Address 4")

        # ---- Step 9: Sweep Address 4 → Address 5 (no tip) ----
        print("\n--- Step 9: Sweep Address 4 → Address 5 (no tip) ---")
        sweep_notip = sweep_funds(
            page, base_url,
            wallets[3]["bill_wif"],
            addr4, addr5,
            tip=False, label="step9_sweep_notip",
        )
        print(f"  Amount: {sweep_notip['amount_sat']:,} sats")
        print(f"  Fee:    {sweep_notip['fee_sat']:,} sats")
        print(f"  Tip:    {sweep_notip['tip_sat']:,} sats")

        # ---- Step 10: Recover Address 5 → Address 6 ----
        print("\n--- Step 10: Recover Address 5 → Address 6 ---")
        recover_notip = recover_funds(
            page, base_url,
            wallets[4]["backup_wif"],
            wallets[4]["internal_pubkey"],
            addr5, addr6,
            label="step10_recover_notip",
        )
        print(f"  Amount: {recover_notip['amount_sat']:,} sats")
        print(f"  Fee:    {recover_notip['fee_sat']:,} sats")

        # ---- Step 11: Verify fee chain (no tip) ----
        print("\n--- Step 11: Verify Fee Chain (no tip) ---")
        assert sweep_notip["tip_sat"] == 0, \
            f"Expected no tip, got {sweep_notip['tip_sat']} sats"

        sweep_fee2 = sweep_notip["fee_sat"]
        recover_fee2 = recover_notip["fee_sat"]
        total_fees2 = sweep_fee2 + recover_fee2
        expected_final2 = initial_sats - total_fees2

        assert recover_notip["amount_sat"] == expected_final2, \
            (f"Fee chain mismatch (no tip): expected {expected_final2}, "
             f"got {recover_notip['amount_sat']} "
             f"(1.0 BTC - {sweep_fee2} - {recover_fee2})")

        # Print summary table
        print(f"\n  {'Step':<10} {'From':<12} {'To':<12} "
              f"{'Amount':>15} {'Fee':>10} {'Tip':>10}")
        print(f"  {'-'*10} {'-'*12} {'-'*12} {'-'*15} {'-'*10} {'-'*10}")
        print(f"  {'Faucet':<10} {'coinbase':<12} {'Address 4':<12} "
              f"{'100,000,000':>15} {'—':>10} {'—':>10}")
        print(f"  {'Sweep':<10} {'Address 4':<12} {'Address 5':<12} "
              f"{sweep_notip['amount_sat']:>15,} {sweep_fee2:>10,} {'0':>10}")
        print(f"  {'Recover':<10} {'Address 5':<12} {'Address 6':<12} "
              f"{recover_notip['amount_sat']:>15,} {recover_fee2:>10,} {'—':>10}")
        print(f"\n  Total fees: {total_fees2:,} sats (no tip)")
        print(f"  Fee chain: 100,000,000 - {sweep_fee2:,} - {recover_fee2:,}"
              f" = {expected_final2:,} ✓")

        # ---- Step 12: Several coins, every kind of spending ----
        print("\n--- Step 12: Several coins, each address used twice ---")
        for i, kind in enumerate(VSIZE):
            spend_several_coins(page, base_url, kind, 11 + i)

        # ---- Step 13: The backup file of a SegWit bill ----
        print("\n--- Step 13: SegWit coins back with only the backup file ---")
        take_back_with_backup_file(page, base_url, 15)

        # ---- Step 14: A SegWit bill with a separate backup key ----
        print("\n--- Step 14: SegWit bill with a separate backup key ---")
        for how in ("link", "typed", "file"):
            for count in (1, 3):
                spend_backup_key_bill(page, base_url, how, count)
        spend_after_both_were_empty(page, base_url)

        # ---- Step 15: The fee rate of a Taproot recovery ----
        print("\n--- Step 15: Fee rate of taking back a Taproot bill ---")
        check_taproot_recovery_fee(page, base_url)

        # Check for unexpected dialogs
        assert not dialogs, f"Unexpected dialogs: {dialogs}"

        print(f"\n{'='*60}")
        print("PASS: All UI test steps completed successfully")
        print(f"{'='*60}")
        sys.exit(0)

    except Exception as e:
        print(f"\n{'='*60}")
        print(f"FAIL: {e}")
        traceback.print_exc()
        if dialogs:
            print(f"\nCaptured dialogs: {dialogs}")
        print(f"{'='*60}")
        sys.exit(1)

    finally:
        if browser:
            browser.close()
        if pw:
            pw.stop()
        stop_server(server_proc)


if __name__ == "__main__":
    main()
