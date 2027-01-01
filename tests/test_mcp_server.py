#!/usr/bin/env python3
"""
Tests for the Python MCP server.

Uses the MCP SDK client to connect over stdio and exercise all 9 tools.

Usage:
    python3 tests/test_mcp_server.py
"""

import asyncio
import base64
import json
import os
import re
import sys
from contextlib import asynccontextmanager
from datetime import timedelta

PROJECT_ROOT = os.path.dirname(os.path.dirname(os.path.abspath(__file__)))
PYTHON_SERVER = os.path.join(PROJECT_ROOT, "tests", "mocks", "mcp_server_mock_mempool.py")
BILLS_DIR = os.path.join(PROJECT_ROOT, "generated-bills")

from mcp import ClientSession, McpError
from mcp.client.stdio import stdio_client, StdioServerParameters
from PIL import Image

from qr_reader import read_qr_code

sys.path.insert(0, os.path.join(PROJECT_ROOT, "server"))
from bill_generator import ADDRESS_QR_BOX, PRIVKEY_QR_BOX
from bitcoin_crypto import (
    derive_segwit_address_from_privkey,
    derive_taproot_address_from_tweaked_privkey,
    taproot_tweak_seckey,
    wif_to_private_key,
)


# Guards against tests silently not running. Update when adding or removing one.
EXPECTED_TESTS = 26

DONATION_ADDRESS = "bc1qkmg7qek6vuuw6hqp9sm06krzcr7pwd5jhcr43f"

with open(os.path.join(PROJECT_ROOT, "mcp", "manifest.json"), encoding="utf-8") as _mf:
    MANIFEST_VERSION = json.load(_mf)["version"]

passed = 0
failed = 0


def pass_test(name):
    global passed
    passed += 1
    print(f"  PASS: {name}")


def fail_test(name, err):
    global failed
    failed += 1
    while hasattr(err, "exceptions"):  # an error inside a client session comes in groups
        err = err.exceptions[0]
    print(f"  FAIL: {name} — {err}")


def address_opened_by(wif, kind):
    """The mainnet address that sweep.html shows for this key and type, or None if it is no key."""
    try:
        key = wif_to_private_key(wif)["private_key"]
    except (TypeError, ValueError):
        return None
    if kind == "segwit":
        return derive_segwit_address_from_privkey(key)["address"]
    if kind == "taproot":
        key = taproot_tweak_seckey(key, None)
    return derive_taproot_address_from_tweaked_privkey(key)["address"]


async def call_tool_json(session, name, args=None):
    result = await session.call_tool(name, args or {})
    assert result.content and len(result.content) > 0, "Empty content"
    return json.loads(result.content[0].text)


# ── Bill names ────────────────────────────────────────────────────────────────
# These servers name every bill after one second in 2001, so names must collide.

FIXED_CLOCK_SERVER = os.path.join(PROJECT_ROOT, "tests", "mocks", "mcp_server_fixed_clock.py")
FIXED_TIME = "20010203_040506"


def fixed_time_files():
    return sorted(f for f in os.listdir(BILLS_DIR) if FIXED_TIME in f)


def remove_fixed_time_files():
    for f in fixed_time_files():
        os.unlink(os.path.join(BILLS_DIR, f))


def bill_names(kind, first, last):
    return [f"wallet_{kind}_{FIXED_TIME}" + ("" if n == 1 else f"-{n}") for n in range(first, last + 1)]


def read_bytes(path):
    with open(path, "rb") as f:
        return f.read()


def bills_file(name, data=None):
    """The bytes of a file in the bills folder, after writing data to it if given."""
    path = os.path.join(BILLS_DIR, name)
    if data is not None:
        with open(path, "wb") as f:
            f.write(data)
    return read_bytes(path)


@asynccontextmanager
async def fixed_clock_session(**env):
    params = StdioServerParameters(
        command=sys.executable,
        args=[FIXED_CLOCK_SERVER],
        cwd=PROJECT_ROOT,
        env={**os.environ, "TEST_NOW": "2001-02-03T04:05:06", **env},
    )
    async with stdio_client(params) as (read, write):
        async with ClientSession(read, write) as session:
            await session.initialize()
            yield session


async def make_bill(session, kind):
    """Make a bill and keep the bytes of its two files as they are right after the call."""
    if kind == "segwit":
        r = await call_tool_json(session, "generate_segwit_wallet")
    else:
        r = await call_tool_json(
            session, "generate_taproot_wallet", {"backup_key": kind == "taproot_tweaked"})
    return r, kind, read_bytes(r["bill_image"]), read_bytes(r["metadata_json"])


def check_bills(bills, names):
    """The bills have exactly these names, each picture belongs to its JSON, and no file has changed."""
    made = sorted(os.path.basename(r["bill_image"])[:-len(".png")] for r, *_ in bills)
    assert made == sorted(names), f"names: {', '.join(made)}"
    for r, kind, png, metadata in bills:
        name = os.path.basename(r["bill_image"])[:-len(".png")]
        assert r["metadata_json"] == r["bill_image"][:-len(".png")] + ".json", f"{name}: another name for the JSON"
        # A message never shows the key, so compare first.
        same = read_bytes(r["bill_image"]) == png
        assert same, f"{name}: the picture was overwritten"
        same = read_bytes(r["metadata_json"]) == metadata
        assert same, f"{name}: the JSON was overwritten"
        meta = json.loads(metadata)
        with Image.open(r["bill_image"]) as bill:
            address = read_qr_code(bill.crop(ADDRESS_QR_BOX))
            key = read_qr_code(bill.crop(PRIVKEY_QR_BOX))
        assert address == meta["address"].upper(), f"{name}: picture and JSON have other addresses"
        same = key == meta["private_key_wif"] == r["private_key_wif"]
        assert same, f"{name}: picture, JSON and result have other keys"
        assert address_opened_by(key, kind) == meta["address"] == r["address"], (
            f"{name}: the key opens another address")


async def run_bill_name_tests():
    if os.path.isdir(BILLS_DIR):
        remove_fixed_time_files()

    # ── test_same_second ──────────────────────────────────────────────────────
    try:
        async with fixed_clock_session() as session:
            bills = []
            for kind in ("segwit", "taproot", "taproot_tweaked", "segwit", "taproot", "segwit"):
                bills.append(await make_bill(session, kind))
            check_bills(bills, bill_names("segwit", 1, 3) + bill_names("taproot", 1, 3))

            r = bills[5][0]
            file = os.path.basename(r["bill_image"])
            wallets = (await call_tool_json(session, "list_generated_wallets"))["wallets"]
            listed = {w["bill"]: w["address"] for w in wallets if FIXED_TIME in w["metadata_json"]}
            assert len(listed) == 6, f"{len(listed)} of 6 bills listed"
            assert listed[file] == r["address"], "Listed with another address"
            wallets = (await call_tool_json(session, "check_all_balances", {"network": "mainnet"}))["wallets"]
            assert sum(FIXED_TIME in w["file"] for w in wallets) == 6, "A balance is missing"
            opened = await session.call_tool("open_wallet_bill", {"filename": file})
            same = base64.b64decode(opened.content[1].data) == bills[5][2]
            assert same, "Another picture opened"
        pass_test("bills of the same second get names of their own (6 bills)")
    except Exception as e:
        fail_test("bills of the same second", e)
    remove_fixed_time_files()

    # ── test_same_time ────────────────────────────────────────────────────────
    try:
        async with fixed_clock_session() as a, fixed_clock_session() as b:
            bills = await asyncio.gather(*(
                make_bill(a if i % 2 else b, "taproot" if i % 4 < 2 else "taproot_tweaked")
                for i in range(12)))
            check_bills(bills, bill_names("taproot", 1, 12))
        pass_test("bills made at the same time get names of their own (2 servers, 12 bills)")
    except Exception as e:
        fail_test("bills made at the same time", e)
    remove_fixed_time_files()

    # ── test_lone_files ───────────────────────────────────────────────────────
    try:
        first, second, third = bill_names("segwit", 1, 3)
        bills_file(f"{first}.json", b'{"lone": "json"}')
        bills_file(f"{second}.png", b"lone picture")
        async with fixed_clock_session() as session:
            check_bills([await make_bill(session, "segwit")], [third])
        assert bills_file(f"{first}.json") == b'{"lone": "json"}', "The lone JSON was changed"
        same = bills_file(f"{second}.png") == b"lone picture"
        assert same, "The lone picture was changed"
        assert len(fixed_time_files()) == 4, f"Files: {', '.join(fixed_time_files())}"
        pass_test("a lone JSON or a lone picture takes the name too")
    except Exception as e:
        fail_test("lone files", e)
    remove_fixed_time_files()

    # ── test_rivals ───────────────────────────────────────────────────────────
    # Another file takes the name after any check and before the server's open.
    try:
        first, second, third = bill_names("segwit", 1, 3)
        rivals = [f"{first}.json", f"{second}.png"]
        for stuck in ("", ".json"):
            async with fixed_clock_session(TEST_RIVALS=",".join(rivals), TEST_STUCK=stuck) as session:
                check_bills([await make_bill(session, "segwit")], [third])
            for file in rivals:
                same = bills_file(file) == b"rival"
                assert same, f"{file} was changed"
            # The JSON that claimed the second name is gone, unless it cannot be deleted.
            files = fixed_time_files()
            assert len(files) == (5 if stuck else 4), f"Files: {', '.join(files)}"
            remove_fixed_time_files()
        pass_test("a file that appears just before the open is never overwritten")
    except Exception as e:
        fail_test("a file that appears just before the open", e)
    remove_fixed_time_files()

    # ── test_failed_json, test_failed_picture ─────────────────────────────────
    # What goes wrong, the error, whether the JSON stays, the size of the picture
    # that stays (None: none), and which files cannot be deleted.
    failures = {
        "a failed JSON leaves no file": [
            ("json-write-fail", "File too large", False, None, ""),
            ("json-write-fail", "File too large", False, 0, ".png"),
            ("json-sync-fail", "Input/output error", False, None, ""),
        ],
        "a failed picture or a crash never costs the key": [
            ("json-sync-crash", "closed", True, 0, ""),
            ("picture-write-fail", "File too large", True, None, ""),
            ("picture-write-fail", "File too large", True, 20000, ".png"),
            ("picture-sync-fail", "Input/output error", True, None, ""),
            ("picture-write-crash", "closed", True, 20000, ""),
        ],
    }
    for name, cases in failures.items():
        try:
            first, second = bill_names("segwit", 1, 2)
            for mode, expected, json_stays, picture_size, stuck in cases:
                async with fixed_clock_session(TEST_DISK=mode, TEST_STUCK=stuck) as session:
                    try:
                        result = await session.call_tool(
                            "generate_segwit_wallet", {}, read_timeout_seconds=timedelta(seconds=20))
                        assert result.isError, f"{mode}: no error"
                        error = result.content[0].text
                    except McpError as e:
                        error = str(e)
                shown = re.search("bc1|[KL][1-9A-HJ-NP-Za-km-z]{51}", error)
                assert not shown, f"{mode}: the error shows the wallet"
                assert expected in error, f"{mode}: another error"
                left = [f"{first}.json"] * json_stays + [f"{first}.png"] * (picture_size is not None)
                assert fixed_time_files() == left, f"{mode}: left {', '.join(fixed_time_files())}"
                if picture_size is not None:
                    size = len(bills_file(f"{first}.png"))
                    assert size == picture_size, f"{mode}: a picture of {size} bytes"
                if json_stays:
                    data = bills_file(f"{first}.json")
                    meta = json.loads(data)
                    opened = address_opened_by(meta["private_key_wif"], "segwit")
                    assert opened == meta["address"], f"{mode}: no key in the JSON"
                    async with fixed_clock_session() as session:
                        check_bills([await make_bill(session, "segwit")], [second])
                    same = bills_file(f"{first}.json") == data
                    assert same, f"{mode}: the next bill changed the JSON"
                remove_fixed_time_files()
            pass_test(name)
        except Exception as e:
            fail_test(name, e)
        remove_fixed_time_files()


async def run_tests():
    global passed, failed

    print("=" * 60)
    print("Testing Python MCP server")
    print("=" * 60)

    server_params = StdioServerParameters(
        command=sys.executable,
        args=[PYTHON_SERVER],
        cwd=PROJECT_ROOT,
    )

    async with stdio_client(server_params) as (read, write):
        async with ClientSession(read, write) as session:
            init_result = await session.initialize()

            generated_files = []

            # ── test_initialize_version ───────────────────────────────
            try:
                info = init_result.serverInfo
                assert info is not None, "Missing serverInfo"
                assert info.version == MANIFEST_VERSION, (
                    f"Expected server version {MANIFEST_VERSION}, got {info.version}")
                assert info.name == "bitcoin-gift-wallet", f"Bad server name: {info.name}"
                pass_test(f"initialize version matches manifest ({MANIFEST_VERSION})")
            except Exception as e:
                fail_test("initialize version", e)

            # ── test_donate_qr ────────────────────────────────
            try:
                qr_path = os.path.join(PROJECT_ROOT, "assets", "donate_qr.png")
                # In capitals, which is the same bech32 address.
                assert read_qr_code(Image.open(qr_path)) == DONATION_ADDRESS.upper(), (
                    "donate_qr.png does not hold the mainnet donation address")
                pass_test("donate_qr.png reads back as the mainnet address")
            except Exception as e:
                fail_test("donate_qr.png", e)

            # ── test_list_tools ───────────────────────────────────────
            try:
                result = await session.list_tools()
                names = {t.name for t in result.tools}
                expected = {
                    "generate_segwit_wallet",
                    "generate_taproot_wallet",
                    "check_balance",
                    "check_all_balances",
                    "sweep_wallet",
                    "recover_wallet",
                    "open_wallet_app",
                    "list_generated_wallets",
                    "open_wallet_bill",
                }
                assert names == expected, f"Expected {expected}, got {names}"
                pass_test(f"list_tools returns all {len(expected)} tools")
            except Exception as e:
                fail_test("list_tools", e)

            # ── test_generate_segwit_mainnet ──────────────────────────
            segwit_bill = None
            segwit_address = None
            try:
                r = await call_tool_json(session, "generate_segwit_wallet", {
                    "network": "mainnet", "open_preview": False,
                })
                assert r["type"] == "SegWit P2WPKH", f"Wrong type: {r['type']}"
                assert r["address"].startswith("bc1q"), f"Bad address: {r['address']}"
                assert r["private_key_wif"][0] in ("K", "L"), f"Bad WIF: {r['private_key_wif']}"
                assert os.path.exists(r["bill_image"]), f"Bill not found: {r['bill_image']}"
                with open(r["bill_image"], "rb") as f:
                    assert f.read(4) == b"\x89PNG", "Not a valid PNG"
                # Verify metadata JSON is always saved
                assert "metadata_json" in r and os.path.exists(r["metadata_json"]), "Metadata JSON not found"
                with open(r["metadata_json"]) as f:
                    meta = json.load(f)
                assert meta["address"] == r["address"], "Metadata address mismatch"
                assert meta["network"] == "mainnet", "Metadata network mismatch"
                segwit_bill = r["bill_image"]
                segwit_address = r["address"]
                generated_files.extend([r["bill_image"], r["metadata_json"]])
                pass_test("generate_segwit_wallet (mainnet + metadata JSON)")
            except Exception as e:
                fail_test("generate_segwit_wallet (mainnet)", e)

            # ── test_generate_segwit_testnet4 ─────────────────────────
            try:
                r = await call_tool_json(session, "generate_segwit_wallet", {
                    "network": "testnet4", "open_preview": False,
                })
                assert r["address"].startswith("tb1q"), f"Bad address: {r['address']}"
                assert r["private_key_wif"].startswith("c"), f"Bad WIF: {r['private_key_wif']}"
                assert os.path.exists(r["bill_image"])
                assert "metadata_json" in r and os.path.exists(r["metadata_json"])
                generated_files.extend([r["bill_image"], r["metadata_json"]])
                pass_test("generate_segwit_wallet (testnet4)")
            except Exception as e:
                fail_test("generate_segwit_wallet (testnet4)", e)

            # ── test_generate_taproot_no_backup ───────────────────────
            try:
                r = await call_tool_json(session, "generate_taproot_wallet", {
                    "network": "mainnet", "backup_key": False, "open_preview": False,
                })
                assert r["type"] == "Taproot P2TR", f"Wrong type: {r['type']}"
                assert r["address"].startswith("bc1p"), f"Bad address: {r['address']}"
                assert r["has_backup_key"] is False
                assert "backup_private_key_wif" not in r
                assert os.path.exists(r["bill_image"])
                assert "metadata_json" in r and os.path.exists(r["metadata_json"])
                generated_files.extend([r["bill_image"], r["metadata_json"]])
                pass_test("generate_taproot_wallet (no backup + metadata JSON)")
            except Exception as e:
                fail_test("generate_taproot_wallet (no backup)", e)

            # ── test_generate_taproot_with_backup ─────────────────────
            try:
                r = await call_tool_json(session, "generate_taproot_wallet", {
                    "network": "mainnet", "backup_key": True, "open_preview": False,
                })
                assert r["address"].startswith("bc1p"), f"Bad address: {r['address']}"
                assert r["has_backup_key"] is True
                assert "backup_private_key_wif" in r, "Missing backup WIF"
                assert r["backup_private_key_wif"][0] in ("K", "L"), "Bad backup WIF"
                assert os.path.exists(r["bill_image"])
                assert "metadata_json" in r and os.path.exists(r["metadata_json"])
                with open(r["metadata_json"]) as f:
                    meta = json.load(f)
                assert meta["backup_private_key_wif"] == r["backup_private_key_wif"], "Metadata backup WIF mismatch"
                generated_files.extend([r["bill_image"], r["metadata_json"]])
                pass_test("generate_taproot_wallet (with backup)")
            except Exception as e:
                fail_test("generate_taproot_wallet (with backup)", e)

            # ── test_generate_taproot_testnet4 ────────────────────────
            try:
                r = await call_tool_json(session, "generate_taproot_wallet", {
                    "network": "testnet4", "open_preview": False,
                })
                assert r["address"].startswith("tb1p"), f"Bad address: {r['address']}"
                assert os.path.exists(r["bill_image"])
                generated_files.extend([r["bill_image"], r["metadata_json"]])
                pass_test("generate_taproot_wallet (testnet4)")
            except Exception as e:
                fail_test("generate_taproot_wallet (testnet4)", e)

            # ── test_default_parameters ───────────────────────────────
            try:
                r = await call_tool_json(session, "generate_segwit_wallet", {})
                assert r["address"].startswith("bc1q"), f"Default should be mainnet: {r['address']}"
                assert os.path.exists(r["bill_image"])
                generated_files.extend([r["bill_image"], r["metadata_json"]])
                pass_test("default parameters (empty args → mainnet segwit)")
            except Exception as e:
                fail_test("default parameters", e)

            # ── test_check_balance ────────────────────────────────────
            if segwit_address:
                try:
                    r = await call_tool_json(session, "check_balance", {
                        "address": segwit_address, "network": "mainnet",
                    })
                    assert r["address"] == segwit_address, "Address mismatch"
                    assert r["network"] == "mainnet", "Network mismatch"
                    assert isinstance(r["balance_btc"], (int, float)), "Missing balance_btc"
                    assert isinstance(r["balance_sats"], (int, float)), "Missing balance_sats"
                    assert isinstance(r["utxo_count"], int), "Missing utxo_count"
                    assert isinstance(r["utxos"], list), "utxos should be list"
                    assert r["balance_sats"] == 0, f"Fresh wallet should have 0, got {r['balance_sats']}"
                    pass_test("check_balance (fresh wallet → 0 sats)")
                except Exception as e:
                    fail_test("check_balance", e)

            # ── test_check_all_balances ───────────────────────────────
            try:
                r = await call_tool_json(session, "check_all_balances", {"network": "mainnet"})
                assert isinstance(r["total_wallets"], int), "Missing total_wallets"
                assert isinstance(r["total_balance_btc"], (int, float)), "Missing total_balance_btc"
                assert isinstance(r["total_balance_sats"], (int, float)), "Missing total_balance_sats"
                assert isinstance(r["wallets"], list), "wallets should be list"
                assert r["total_wallets"] >= 1, "Should have at least 1 wallet"
                w = r["wallets"][0]
                assert w.get("address"), "Wallet missing address"
                assert w.get("network"), "Wallet missing network"
                assert isinstance(w.get("balance_sats"), (int, float)), "Wallet missing balance_sats"
                pass_test(f"check_all_balances ({r['total_wallets']} mainnet wallets)")
            except Exception as e:
                fail_test("check_all_balances", e)

            # ── test_sweep_wallet_no_funds ────────────────────────────
            try:
                gen = await call_tool_json(session, "generate_segwit_wallet", {
                    "network": "mainnet", "open_preview": False,
                })
                generated_files.extend([gen["bill_image"], gen["metadata_json"]])

                r = await call_tool_json(session, "sweep_wallet", {
                    "wif": gen["private_key_wif"],
                    "destination": "bc1qw508d6qejxtdg4y5r3zarvary0c5xw7kv8f3t4",
                    "network": "mainnet",
                })
                assert r.get("error") == "No funds found", f"Expected 'No funds found', got: {r.get('error')}"
                assert "checked_addresses" in r, "Missing checked_addresses"
                pass_test("sweep_wallet (no funds → error)")
            except Exception as e:
                fail_test("sweep_wallet (no funds)", e)

            # ── test_recover_wallet_no_funds ──────────────────────────
            try:
                gen = await call_tool_json(session, "generate_taproot_wallet", {
                    "network": "mainnet", "backup_key": True, "open_preview": False,
                })
                generated_files.extend([gen["bill_image"], gen["metadata_json"]])

                r = await call_tool_json(session, "recover_wallet", {
                    "backup_wif": gen["backup_private_key_wif"],
                    "internal_pubkey_hex": gen["internal_pubkey_hex"],
                    "destination": "bc1qw508d6qejxtdg4y5r3zarvary0c5xw7kv8f3t4",
                    "network": "mainnet",
                })
                assert r.get("error") == "No funds found", f"Expected 'No funds found', got: {r.get('error')}"
                assert r.get("address"), "Missing reconstructed address"
                assert r["address"] == gen["address"], f"Address mismatch: {r['address']} vs {gen['address']}"
                pass_test("recover_wallet (no funds → error, address matches)")
            except Exception as e:
                fail_test("recover_wallet (no funds)", e)

            # ── test_list_generated_wallets ────────────────────────────
            try:
                r = await call_tool_json(session, "list_generated_wallets", {"open_folder": False})
                assert isinstance(r["count"], int), "Missing count"
                assert r["count"] >= 1, "Should have at least 1 wallet"
                assert isinstance(r["wallets"], list), "wallets should be list"
                w = r["wallets"][0]
                assert w.get("metadata_json"), "Missing metadata_json"
                assert w.get("address"), "Missing address in list"
                assert w.get("type"), "Missing type in list"
                assert w.get("network"), "Missing network in list"
                pass_test(f"list_generated_wallets ({r['count']} wallets with metadata)")
            except Exception as e:
                fail_test("list_generated_wallets", e)

            # ── test_open_wallet_bill_not_found ───────────────────────
            try:
                r = await call_tool_json(session, "open_wallet_bill", {"filename": "nonexistent.png"})
                assert "error" in r, f"Expected error, got: {r}"
                pass_test("open_wallet_bill (not found → error)")
            except Exception as e:
                fail_test("open_wallet_bill (not found)", e)

            # ── test_open_wallet_bill_outside_folder ──────────────────
            try:
                for filename in ("../README.md", "..\\README.md", os.path.abspath(__file__), ".", ""):
                    r = await call_tool_json(session, "open_wallet_bill", {"filename": filename})
                    assert "error" in r, f"Opened {filename!r}: {r}"
                pass_test("open_wallet_bill (outside the bills folder → error)")
            except Exception as e:
                fail_test("open_wallet_bill (outside the bills folder)", e)

            # ── test_open_wallet_bill_exists ──────────────────────────
            if segwit_bill:
                try:
                    basename = os.path.basename(segwit_bill)
                    r = await call_tool_json(session, "open_wallet_bill", {"filename": basename})
                    assert r["status"] == "opened", f"Expected opened, got: {r}"
                    pass_test("open_wallet_bill (existing file)")
                except Exception as e:
                    fail_test("open_wallet_bill (existing file)", e)

            # ── test_open_wallet_app ──────────────────────────────────
            try:
                for page in ["index", "sweep", "recover"]:
                    r = await call_tool_json(session, "open_wallet_app", {"page": page})
                    assert r["status"] == "opened", f"Failed to open {page}"
                    assert r["page"] == page
                pass_test("open_wallet_app (all 3 pages)")
            except Exception as e:
                fail_test("open_wallet_app", e)

            # ── test_bill_key_opens_bill_address ──────────────────────
            try:
                for kind, tool, args in (
                    ("segwit", "generate_segwit_wallet", {}),
                    ("taproot", "generate_taproot_wallet", {"backup_key": False}),
                    ("taproot_tweaked", "generate_taproot_wallet", {"backup_key": True}),
                ):
                    r = await call_tool_json(session, tool, {
                        "network": "mainnet", "open_preview": False, **args,
                    })
                    generated_files.extend([r["bill_image"], r["metadata_json"]])
                    with Image.open(r["bill_image"]) as bill:
                        address = read_qr_code(bill.crop(ADDRESS_QR_BOX))
                        key = read_qr_code(bill.crop(PRIVKEY_QR_BOX))
                    with open(r["metadata_json"]) as f:
                        meta = json.load(f)
                    # A message never shows the key. This server puts the bare key into the code.
                    assert address is not None, f"{kind}: the address code is not readable"
                    assert key is not None, f"{kind}: the private key code is not readable"
                    opened = address_opened_by(key, kind)
                    assert opened is not None, f"{kind}: the private key code holds no valid key"
                    assert opened.upper() == address, f"{kind}: the key opens another address"
                    for name, data in (("result", r), ("metadata", meta)):
                        assert data["address"].upper() == address, f"{kind}: another address in the {name}"
                        same = data["private_key_wif"] == key
                        assert same, f"{kind}: another key in the {name}"
                pass_test("the key in the bill's QR code opens the bill's address (3 types)")
            except Exception as e:
                fail_test("bill key and address", e)

            # ── test_address_uniqueness ───────────────────────────────
            try:
                addresses = set()
                for _ in range(5):
                    r = await call_tool_json(session, "generate_segwit_wallet", {
                        "network": "mainnet", "open_preview": False,
                    })
                    assert r["address"] not in addresses, f"Duplicate: {r['address']}"
                    addresses.add(r["address"])
                    generated_files.extend([r["bill_image"], r["metadata_json"]])
                pass_test("address uniqueness (5 consecutive wallets)")
            except Exception as e:
                fail_test("address uniqueness", e)

            # ── Cleanup generated test files ──────────────────────────
            for f in generated_files:
                try:
                    os.unlink(f)
                except OSError:
                    pass

    await run_bill_name_tests()

    print(f"\n{'=' * 60}")
    print(f"Results: {passed}/{passed + failed} passed, {failed} failed")
    print("=" * 60)

    if passed + failed != EXPECTED_TESTS:
        print(f"ERROR: expected {EXPECTED_TESTS} tests, got {passed + failed}")
    return failed == 0 and passed + failed == EXPECTED_TESTS


if __name__ == "__main__":
    success = asyncio.run(run_tests())
    sys.exit(0 if success else 1)
