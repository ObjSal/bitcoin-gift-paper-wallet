#!/usr/bin/env python3
"""
The SegWit bill with a separate backup key (plans/PLAN-segwit-backup-key.md): keys, script,
address, descriptor and signed transactions.

js/bitcoin_crypto.js is compared with fixed vectors, with server/bitcoin_crypto.py and with
Bitcoin Core, and its transactions spend coins on a regtest node of this suite alone.

Requires Bitcoin Core and Node.

Usage:
    python3 tests/test_segwit_backup_key.py
"""

import base64
import contextlib
import http.client
import json
import pathlib
import secrets
import socket
import subprocess
import sys
import tempfile
import time
import traceback
from decimal import Decimal
from unittest import mock

ROOT = pathlib.Path(__file__).resolve().parent.parent
sys.path.insert(0, str(ROOT / "server"))

import bitcoin_crypto as py

# Made-up keys that must never hold coins. These vectors freeze the format: they never change.
# The HMACs were made with openssl, the public keys, addresses and checksums with Bitcoin Core.
VECTORS = json.loads((ROOT / "tests" / "fixtures" / "segwit_backup_vectors.json").read_text())

# Guards against tests silently not running. Update when adding or removing one.
EXPECTED_TESTS = 18

COIN = 100_000_000
FEE_RATE = 7
NETWORKS = ("mainnet", "testnet4", "regtest")
NO_BACKUP_KEY = "This private key has no valid backup key"
WRONG_KEY = "This private key cannot spend from this address"


# ============================================================
# The JavaScript, in Node
# ============================================================

# Keys go in and out by pipe. Bytes are {"hex": "..."} in both directions.
# hmac: what hmacSha256 returns, call by call: "real", "key" (the key it was given) or hex.
# noSigning: a signature ends the call with another error than the expected one.
BRIDGE = r"""
const fs = require('fs');
const { file, calls, hmac, noSigning } = JSON.parse(fs.readFileSync(0, 'utf8'));
let source = fs.readFileSync(file, 'utf8');
const fakes = {};
if (hmac) {
    source += ';{ const real = hmacSha256; hmacSha256 = (key, text) => fakes.hmac(real, key, text); }';
    fakes.hmac = (real, key, text) => {
        const next = hmac.shift();
        if (next === 'real') return real(key, text);
        return next === 'key' ? key.slice() : new Uint8Array(Buffer.from(next, 'hex'));
    };
}
if (noSigning) source += ";ecdsaSign = () => { throw new Error('SIGNED'); };";
const mod = { exports: {} };
new Function('module', 'fakes', source)(mod, fakes);
const into = v => Array.isArray(v) ? v.map(into)
    : v && typeof v === 'object' ? ('hex' in v ? new Uint8Array(Buffer.from(v.hex, 'hex'))
        : Object.fromEntries(Object.entries(v).map(([k, x]) => [k, into(x)]))) : v;
const out = v => v instanceof Uint8Array ? { hex: Buffer.from(v).toString('hex') }
    : v && typeof v === 'object' ? Object.fromEntries(Object.entries(v).map(([k, x]) => [k, out(x)])) : v;
console.log(JSON.stringify(calls.map(([name, args]) => {
    const f = mod.exports[name];
    if (typeof f !== 'function') return { value: f };
    try { return { value: out(f(...into(args))) }; } catch (e) { return { error: e.message }; }
})));
"""


def js_results(calls, **options):
    def encode(value):
        if isinstance(value, bytes):
            return {"hex": value.hex()}
        raise TypeError("not JSON")

    def decode(value):
        return bytes.fromhex(value["hex"]) if set(value) == {"hex"} else value

    request = json.dumps({"file": str(ROOT / "js" / "bitcoin_crypto.js"), "calls": calls, **options},
                         default=encode)
    run = subprocess.run(["node", "-e", BRIDGE], input=request, capture_output=True, text=True, timeout=120)
    assert run.returncode == 0, "the JavaScript could not be loaded"
    return json.loads(run.stdout, object_hook=decode)


def js(name, *args, **options):
    result = js_results([(name, args)], **options)[0]
    assert "error" not in result, f"{name} failed: {result['error']}"
    return result["value"]


def js_error(name, *args, **options):
    result = js_results([(name, args)], **options)[0]
    assert "error" in result, f"{name} did not refuse"
    return result["error"]


# ============================================================
# Bitcoin Core
# ============================================================

class Node:
    """A node with its own port and folder, and the default policy. None of them talks to other nodes."""
    CHAINS = {"regtest": ["-regtest", "-fallbackfee=0.00001"], "testnet4": ["-testnet4"], "mainnet": ["-chain=main"]}

    def __init__(self, folder, network="regtest"):
        with socket.socket() as s:
            s.bind(("127.0.0.1", 0))
            self.port = s.getsockname()[1]
        self.folder = pathlib.Path(folder)
        self.cookie = self.folder / {"mainnet": ""}.get(network, network) / ".cookie"
        self.process = subprocess.Popen(
            ["bitcoind", *self.CHAINS[network], f"-datadir={folder}", "-networkactive=0", "-connect=0",
             "-listen=0", "-dnsseed=0", "-fixedseeds=0", f"-rpcport={self.port}", "-rpcbind=127.0.0.1", "-rpcallowip=127.0.0.1"],
            stdout=subprocess.DEVNULL, stderr=subprocess.DEVNULL)

    def wait(self):
        for _ in range(120):
            assert self.process.poll() is None, "bitcoind ended (is its port taken?)"
            try:
                self.rpc("getblockcount")
                break
            except (OSError, RuntimeError):
                time.sleep(0.25)
        else:
            raise RuntimeError("bitcoind did not start within 30 seconds")

    def start(self):
        self.wait()
        self.rpc("createwallet", "bank")
        self.rpc("generatetoaddress", 101, self.new_address())

    def stop(self):
        self.process.terminate()
        try:
            self.process.wait(30)
        except subprocess.TimeoutExpired:
            self.process.kill()
            self.process.wait()

    def rpc(self, method, *params, wallet=None):
        # The cookie is from our folder, so a node of somebody else refuses us.
        cookie = self.cookie.read_text()
        connection = http.client.HTTPConnection("127.0.0.1", self.port, timeout=60)
        with contextlib.closing(connection):
            connection.request("POST", f"/wallet/{wallet}" if wallet else "/",
                               json.dumps({"method": method, "params": params}),
                               {"Authorization": "Basic " + base64.b64encode(cookie.encode()).decode()})
            answer = json.loads(connection.getresponse().read(), parse_float=Decimal)
        if answer["error"]:
            raise RuntimeError(f"{method}: error {answer['error']['code']}")   # its text can hold a key
        return answer["result"]

    def new_address(self):
        return self.rpc("getnewaddress", wallet="bank")

    def mine(self):
        return self.rpc("generatetoaddress", 1, self.new_address())[0]

    def coins(self, address):
        found = self.rpc("scantxoutset", "start", [f"addr({address})"])["unspents"]
        return [{"txid": c["txid"], "vout": c["vout"], "value_sat": int(c["amount"] * COIN)} for c in found]

    def fund(self, address, amounts):
        for amount in amounts:
            self.rpc("sendtoaddress", address, amount, wallet="bank")
        self.mine()
        coins = self.coins(address)
        assert len(coins) == len(amounts), "setup: the coins did not arrive"
        return coins

    def check(self, tx):
        return self.rpc("testmempoolaccept", [tx])[0]

    def send_and_read(self, tx):
        """Send, mine, and return the transaction as the block has it."""
        txid = self.rpc("sendrawtransaction", tx)
        return self.rpc("getrawtransaction", txid, 1, self.mine())


def key_used(tx, script):
    """Which key spent the coins, read from the public transaction alone."""
    used = set()
    for coin in tx["vin"]:
        *items, last = coin["txinwitness"]
        assert last == script.hex(), "the last item is not the script"
        if len(items) == 1:
            used.add("bill")
        else:
            assert len(items) == 2 and items[1] == "", "an unexpected witness"
            used.add("backup")
    assert len(used) == 1, "two kinds of input in one transaction"
    return used.pop()


# ============================================================
# Without coins
# ============================================================

def test_type_name(_node):
    assert js("SEGWIT_BACKUP_TYPE") == py.SEGWIT_BACKUP_TYPE == "segwit_backup", "the type has another name"


def test_vectors_javascript(_node):
    for v in VECTORS:
        bill, backup = bytes.fromhex(v["bill_private_key"]), bytes.fromhex(v["backup_private_key"])
        bill_pub, backup_pub = bytes.fromhex(v["bill_public_key"]), bytes.fromhex(v["backup_public_key"])
        assert js("deriveSegwitBackupPrivkey", bill).hex() == v["backup_private_key"], "another backup key"
        assert js("buildSegwitBackupScript", bill_pub, backup_pub).hex() == v["script"], "another script"
        for network in NETWORKS:
            expected = {"address": v["address"][network], "script": bytes.fromhex(v["script"]),
                        "scriptpubkey": bytes.fromhex(v["scriptpubkey"]),
                        "billPubkey": bill_pub, "backupPubkey": backup_pub}
            assert js("deriveSegwitBackupAddress", bill_pub, backup_pub, network) == expected, "public keys"
            assert js("deriveSegwitBackupFromBackupKey", backup, bill_pub, network) == expected, "backup key"
            assert js("deriveSegwitBackupFromBillKey", bill, network) == {
                **expected, "backupPrivkey": backup}, "bill's key"
            assert js("segwitBackupPrivateDescriptor", bill_pub, backup, network) == \
                v["private_descriptor"][network], "another private descriptor"
        assert js("segwitBackupDescriptor", bill_pub, backup_pub) == v["descriptor"], "another descriptor"


def test_vectors_python(_node):
    for v in VECTORS:
        bill = bytes.fromhex(v["bill_private_key"])
        backup = py.derive_segwit_backup_privkey(bill)
        assert backup.hex() == v["backup_private_key"], "another backup key"
        for network in NETWORKS:
            made = py.derive_segwit_backup_address(
                py.private_key_to_public_key(bill), py.private_key_to_public_key(backup), network)
            assert made["address"] == v["address"][network], "another address"
            assert made["script"].hex() == v["script"], "another script"
            assert made["scriptpubkey"].hex() == v["scriptpubkey"], "another scriptPubKey"


def check_with_core(node, address, scriptpubkey, descriptor, private_descriptor):
    """Core computes checksums, address and public keys itself, from the WIF and the descriptor."""
    for text in (descriptor, private_descriptor):
        body, checksum = text.split("#")
        info = node.rpc("getdescriptorinfo", body)
        assert info["checksum"] == checksum, "Core computes another checksum"
        assert info["descriptor"] == descriptor, "Core derives another public key"
        assert node.rpc("deriveaddresses", text) == [address], "Core derives another address"
    assert node.rpc("validateaddress", address)["scriptPubKey"] == scriptpubkey, "another scriptPubKey"


def test_vectors_bitcoin_core(node):
    for v in VECTORS:
        check_with_core(node, v["address"]["regtest"], v["scriptpubkey"], v["descriptor"],
                        v["private_descriptor"]["regtest"])
    # From BIP380
    assert js("descriptorChecksum", "raw(deadbeef)") == "89f8spxm", "another checksum"


def test_vectors_and_new_keys_bitcoin_core_other_networks(_node):
    """Core for real bitcoin and for testnet4, without any connection. Only there does Core read the
    WIF of a mainnet backup file and give the addresses that begin with bc1."""
    for network in ("mainnet", "testnet4"):
        with tempfile.TemporaryDirectory(prefix="btc_segwit_backup_") as folder:
            node = Node(folder, network)
            try:
                node.wait()
                about = node.rpc("getnetworkinfo")
                assert (about["networkactive"], about["connections"]) == (False, 0), "the node has a connection"
                for v in VECTORS:
                    check_with_core(node, v["address"][network], v["scriptpubkey"], v["descriptor"],
                                    v["private_descriptor"][network])
                check_new_keys(node, network, 4)
                other = "testnet4" if network == "mainnet" else "mainnet"
                try:
                    node.rpc("getdescriptorinfo", VECTORS[0]["private_descriptor"][other])
                except RuntimeError as error:
                    assert str(error) == "getdescriptorinfo: error -5", "refused for another reason"
                else:
                    raise AssertionError("Core takes a file of another network")
            finally:
                node.stop()


def test_backup_file_of_the_vectors(_node):
    """Names, order and values of the fields, for ever. A later page may add a field: this one ignores it."""
    for v in VECTORS:
        bill_pub, backup = bytes.fromhex(v["bill_public_key"]), bytes.fromhex(v["backup_private_key"])
        for network in NETWORKS:
            address = v["address"][network]
            right = {
                "warning": "Whoever has this file can take the coins on this bill.",
                "address": address, "network": network, "type": "segwit_backup",
                "segwit_backup_private_key_wif": v["private_descriptor"][network].split("pk(")[2].split(")")[0],
                "bill_public_key_hex": v["bill_public_key"], "script_hex": v["script"],
                "private_descriptor": v["private_descriptor"][network]}
            others = [other for other in NETWORKS if other != network]
            made, name, read, *refused = js_results([
                ("buildSegwitBackupFile", [backup, bill_pub, network]), ("segwitBackupFileName", [address]),
                ("readSegwitBackupFile", [{**right, "added_later": 1}]),
                *(("readSegwitBackupFile", [{**right, "network": other}]) for other in others)])
            made = made["value"]
            same = list(made.items()) == list(right.items())
            assert same, f"{network}: another backup file"
            assert name["value"] == f"segwit_backup_key_{address[:12]}.json"
            assert "value" in read, f"{network}: the file is refused"
            read = read["value"]
            same = (read["address"], read["network"], read["backupPrivkey"]) == (address, network, backup)
            assert same, f"{network}: the file is read as something else"
            # Mainnet and the test networks never mix, and nor do two test networks.
            for other, answer in zip(others, refused, strict=True):
                # The keys of two test networks look the same.
                reason = ("its address does not fit its keys" if "mainnet" not in (network, other)
                          else "its backup key is not valid for its network")
                assert answer == {"error": f"This backup file is damaged or was changed: {reason}. Use another "
                                           "copy of the file."}, f"a {network} file is taken for {other}"


def test_new_keys_agree(node):
    """JavaScript == Python == Bitcoin Core for bills made now."""
    check_new_keys(node, "regtest", 12)


def check_new_keys(node, network, count):
    for made in js_results([("generateSegwitBackupAddress", [network])] * count):
        made = made["value"]
        bill, backup = bytes.fromhex(made["private_key_hex"]), bytes.fromhex(made["backup_private_key_hex"])
        bill_pub, backup_pub = py.private_key_to_public_key(bill), py.private_key_to_public_key(backup)
        theirs = py.derive_segwit_backup_address(bill_pub, backup_pub, network)
        agree = made == {
            "address": theirs["address"], "script_hex": theirs["script"].hex(), "type": "segwit_backup",
            "private_key_hex": bill.hex(), "public_key_hex": bill_pub.hex(),
            "private_key_wif": py.private_key_to_wif(bill, network=network),
            "backup_private_key_hex": py.derive_segwit_backup_privkey(bill).hex(),
            "backup_public_key_hex": backup_pub.hex(),
            "backup_private_key_wif": py.private_key_to_wif(backup, network=network)}
        assert agree, "JavaScript and Python disagree"
        check_with_core(node, made["address"], theirs["scriptpubkey"].hex(),
                        js("segwitBackupDescriptor", bill_pub, backup_pub),
                        js("segwitBackupPrivateDescriptor", bill_pub, backup, network))


def test_unusable_backup_key(_node):
    """No bill key is known for these cases, so the HMAC is replaced."""
    bill = bytes.fromhex(VECTORS[1]["bill_private_key"])

    def in_python(value):
        with mock.patch.object(py.hmac, "new") as new:
            new.return_value.digest.return_value = value
            try:
                return py.derive_segwit_backup_privkey(bill)
            except ValueError as error:
                return str(error)

    def number(n):
        return n.to_bytes(32, "big")

    for bad in (number(0), number(py.N), number(py.N + 1), b"\xff" * 32, bill):
        for name, args in (("deriveSegwitBackupPrivkey", [bill]),
                           ("deriveSegwitBackupFromBillKey", [bill, "regtest"])):
            assert js_error(name, *args, hmac=[bad.hex()]) == NO_BACKUP_KEY, "another error"
        assert in_python(bad) == NO_BACKUP_KEY, "Python: another error"
    for good in (number(1), number(py.N - 1)):
        assert js("deriveSegwitBackupPrivkey", bill, hmac=[good.hex()]) == good, "a valid key was refused"
        assert in_python(good) == good, "Python: a valid key was refused"

    # A new bill takes another random key until the backup key is valid. The last key is
    # asked for twice: for the check, and to derive the bill.
    hmac = ["00" * 32, number(py.N).hex(), "key", "real", "real"]
    made = js("generateSegwitBackupAddress", "regtest", hmac=hmac)
    right = py.derive_segwit_backup_privkey(bytes.fromhex(made["private_key_hex"])).hex()
    assert made["backup_private_key_hex"] == right, "a bill was made with an unusable backup key"


def test_bad_keys_refused(_node):
    v = VECTORS[0]
    bill, backup = bytes.fromhex(v["bill_private_key"]), bytes.fromhex(v["backup_private_key"])
    bill_pub, backup_pub = bytes.fromhex(v["bill_public_key"]), bytes.fromhex(v["backup_public_key"])
    wif = py.private_key_to_wif(bill)

    for bad in (bytes(32), py.N.to_bytes(32, "big"), bill[1:], bytes(1) + bill, wif.encode(), wif):
        assert js_error("deriveSegwitBackupPrivkey", bad) == "Invalid private key", "another error"
        assert js_error("deriveSegwitBackupFromBackupKey", bad, bill_pub) == "Invalid private key", \
            "another error"
    # There is no point with x = 5 on the curve.
    not_on_curve = b"\x02" + (5).to_bytes(32, "big")
    for bad in (not_on_curve, bill_pub[1:], b"\x04" + bill_pub[1:], bill_pub + b"\x00"):
        for name, args in (("buildSegwitBackupScript", [bad, backup_pub]),
                           ("buildSegwitBackupScript", [bill_pub, bad]),
                           ("segwitBackupDescriptor", [bad, backup_pub]),
                           ("segwitBackupPrivateDescriptor", [bad, backup]),
                           ("deriveSegwitBackupFromBackupKey", [backup, bad])):
            assert js_error(name, *args) == "Invalid compressed public key", f"{name}: another error"
    assert js_error("deriveSegwitBackupFromBackupKey", bill, bill_pub) == \
        "The backup key is the same as the key of the bill", "another error"
    for name, args in (("deriveSegwitBackupFromBillKey", [bill]), ("generateSegwitBackupAddress", []),
                       ("segwitBackupPrivateDescriptor", [bill_pub, backup])):
        assert js_error(name, *args, "somenet") == "Unknown network: somenet", "another error"


# ============================================================
# With coins
# ============================================================

def new_bill(node, amounts):
    """A funded bill. The backup side gets only what the backup file will hold."""
    made = js("generateSegwitBackupAddress", "regtest")
    bill = js("deriveSegwitBackupFromBillKey", bytes.fromhex(made["private_key_hex"]), "regtest")
    saved = js("deriveSegwitBackupFromBackupKey", bytes.fromhex(made["backup_private_key_hex"]),
               bytes.fromhex(made["public_key_hex"]), "regtest")
    assert bill["address"] == saved["address"] == made["address"], "setup: the sides have other addresses"
    return {
        "bill": bytes.fromhex(made["private_key_hex"]), "backup": bytes.fromhex(made["backup_private_key_hex"]),
        "address": made["address"], "script": saved["script"],
        "pubkeys": [saved["billPubkey"], saved["backupPubkey"]],
        "coins": node.fund(made["address"], amounts)}


def sweep(node, bill, which, tip=None):
    """Build a sweep that pays exactly FEE_RATE for the computed size."""
    destination = node.new_address()
    extra = [{"address": bill["tip_address"], "value": tip}] if tip else None
    addresses = [destination] + ([bill["tip_address"]] if tip else [])
    vsize = js("segwitBackupSweepVsize", which == "backup", len(bill["coins"]), addresses)
    fee = vsize * FEE_RATE
    amount = sum(c["value_sat"] for c in bill["coins"]) - fee - (tip or 0)
    tx = js("buildSignedSegwitBackupSweepTx", bill[which], *bill["pubkeys"], bill["coins"],
            destination, amount, extra)
    return tx, vsize, fee, [(destination, amount)] + ([(bill["tip_address"], tip)] if tip else [])


def check_size(tx, vsize):
    """The computed size is that of the same transaction with the longest signatures, no more."""
    signatures = [len(coin["txinwitness"][0]) // 2 for coin in tx["vin"]]
    assert max(signatures) <= 72, "a signature is longer than the worst case"
    worst = tx["weight"] + sum(72 - length for length in signatures)
    assert vsize == (worst + 3) // 4, "the computed size is not the worst case"
    assert 0 <= vsize - tx["vsize"] <= 1 + len(signatures), "the computed size is far from the real one"


def spend(node, which, amounts, tip=None):
    bill = new_bill(node, amounts)
    bill["tip_address"] = node.rpc("getnewaddress", "", "bech32m", wallet="bank")
    tx, vsize, fee, outputs = sweep(node, bill, which, tip)
    checked = node.check(tx)
    assert checked["allowed"], f"refused: {checked.get('reject-reason')}"
    assert int(checked["fees"]["base"] * COIN) == fee, "another fee"
    mined = node.send_and_read(tx)
    assert mined["confirmations"] == 1, "the transaction is not in a block"
    assert len(mined["vin"]) == len(amounts), "not all coins were moved"
    assert [(o["scriptPubKey"]["address"], int(o["value"] * COIN)) for o in mined["vout"]] == outputs, \
        "another amount or address"
    assert node.coins(bill["address"]) == [], "coins are left on the bill"
    assert key_used(mined, bill["script"]) == which, "the transaction shows the other key"
    check_size(mined, vsize)
    assert FEE_RATE <= fee / mined["vsize"] < FEE_RATE * 1.03, "another fee rate than the chosen one"


def test_spend_with_bill_key_one_coin(node):
    spend(node, "bill", ["1"])


def test_spend_with_bill_key_several_coins(node):
    spend(node, "bill", ["0.1", "0.0200003", "3"], tip=12_345)


def test_spend_with_backup_key_one_coin(node):
    spend(node, "backup", ["1"])


def test_spend_with_backup_key_several_coins(node):
    spend(node, "backup", ["0.1", "0.0200003", "3"], tip=12_345)


def test_size_of_many_coins(node):
    """From 253 coins on, their number takes 3 bytes. The coins are made up; Core only reads the sizes."""
    v = VECTORS[0]
    pubkeys = [bytes.fromhex(v["bill_public_key"]), bytes.fromhex(v["backup_public_key"])]
    taproot = node.rpc("getnewaddress", "", "bech32m", wallet="bank")
    for key, with_backup in ((v["bill_private_key"], False), (v["backup_private_key"], True)):
        coins = [{"txid": "11" * 32, "vout": n, "value_sat": 1000} for n in range(253)]
        tx = js("buildSignedSegwitBackupSweepTx", bytes.fromhex(key), *pubkeys, coins, taproot, 1000)
        check_size(node.rpc("decoderawtransaction", tx), js("segwitBackupSweepVsize", with_backup, 253, [taproot]))
        # An address that is not known yet counts as the longest kind.
        assert js("segwitBackupSweepVsize", with_backup, 253, [None]) == \
            js("segwitBackupSweepVsize", with_backup, 253, [taproot]), "another size without an address"


def test_bitcoin_core_alone(node):
    """Core takes the coins back with the descriptor of the backup file."""
    bill = new_bill(node, ["0.5", "0.25"])
    descriptor = js("segwitBackupPrivateDescriptor", bill["pubkeys"][0], bill["backup"], "regtest")
    node.rpc("createwallet", "recovered", False, True, wallet=None)   # blank
    imported = node.rpc("importdescriptors", [{"desc": descriptor, "timestamp": 0}], wallet="recovered")
    assert imported[0]["success"], "Core did not take the descriptor"
    destination = node.new_address()
    sent = node.rpc("sendall", [destination], None, None, FEE_RATE, wallet="recovered")
    assert sent["complete"], "Core could not sign"
    mined = node.rpc("getrawtransaction", sent["txid"], 1, node.mine())
    assert len(mined["vin"]) == 2, "not all coins were moved"
    assert [o["scriptPubKey"]["address"] for o in mined["vout"]] == [destination], "another address"
    assert node.coins(bill["address"]) == [], "coins are left on the bill"
    assert key_used(mined, bill["script"]) == "backup", "the transaction shows the other key"


def test_refused_spends(node):
    bill = new_bill(node, ["1"])
    destination = node.new_address()

    # A wrong key never signs.
    others = (secrets.token_bytes(32), py.derive_segwit_backup_privkey(bill["backup"]))
    for key in others:
        error = js_error("buildSignedSegwitBackupSweepTx", key, *bill["pubkeys"], bill["coins"], destination,
                         COIN // 2, noSigning=True)
        assert error == WRONG_KEY, "a wrong key was not refused before signing"
    for which in ("bill", "backup"):
        error = js_error("buildSignedSegwitBackupSweepTx", bill[which], *bill["pubkeys"], bill["coins"],
                         destination, COIN // 2, noSigning=True)
        assert error == "SIGNED", "setup: a signature would not be noticed"

    # The empty item of the backup key can be neither a failing signature nor absent.
    tx = sweep(node, bill, "backup")[0]
    signature = node.rpc("decoderawtransaction", tx)["vin"][0]["txinwitness"][0]
    signature = f"{len(signature) // 2:02x}{signature}"
    script = "49" + bill["script"].hex()
    right = f"03{signature}00{script}"
    assert tx.count(right) == 1, "setup: the witness is not [signature, empty item, script]"
    assert node.check(tx)["allowed"], "setup: the unchanged transaction is refused"
    for changed, reason in ((f"03{signature}{signature}{script}", "Signature must be zero"),
                            (f"02{signature}{script}", "script-verify-flag")):
        result = node.check(tx.replace(right, changed))
        assert not result["allowed"], "a changed witness was accepted"
        assert reason in result["reject-reason"], f"refused for another reason: {result['reject-reason']}"
    assert node.coins(bill["address"]) == bill["coins"], "the coins have moved"


def test_bad_coins_and_amounts_refused(node):
    """Refused before anything is signed."""
    v = VECTORS[0]
    pubkeys = [bytes.fromhex(v["bill_public_key"]), bytes.fromhex(v["backup_public_key"])]
    destination = node.new_address()
    coin = {"txid": "11" * 32, "vout": 0, "value_sat": 1000}

    def attempt(coins, value, extra=None):
        errors = {js_error("buildSignedSegwitBackupSweepTx", bytes.fromhex(v[key]), *pubkeys, coins,
                           destination, value, extra, noSigning=True)
                  for key in ("bill_private_key", "backup_private_key")}
        assert len(errors) == 1, "the two keys are refused for different reasons"
        return errors.pop()

    def tip(value):
        return [{"address": destination, "value": value}]

    assert attempt([coin], 1000) == attempt([coin, coin], 1999, tip(1)) == "SIGNED", "setup: a good one is refused"
    assert attempt([], 1000) == "There are no coins to spend"
    bad_coins = [{**coin, "txid": t} for t in ("11" * 31, "11" * 33, "1" * 63, "zz" * 32, "", None, 11)]
    bad_coins += [{**coin, "vout": n} for n in (-1, 2**32, 0.5, "0", None)]
    bad_coins += [{**coin, "value_sat": n} for n in (0, -1, 0.5, "1000", None, 2**53)]
    for bad in bad_coins:
        for coins in ([bad], [coin, bad]):
            assert attempt(coins, 500) == "The list of coins is not valid", f"not refused: {bad}"
    for value in (0, -1, 0.5, "500", None):
        assert attempt([coin], value) == "An amount to send is not valid", f"not refused: {value}"
        assert attempt([coin], 500, tip(value)) == "An amount to send is not valid", f"not refused: tip {value}"
    for value, extra in ((1001, None), (999, tip(2))):
        assert attempt([coin], value, extra) == "The amounts to send are higher than the coins"


def test_p2wsh_destination_matches_bitcoin_core(node):
    for v in VECTORS:
        address = v["address"]["regtest"]
        expected = bytes.fromhex(node.rpc("validateaddress", address)["scriptPubKey"])
        assert js("_addressToScriptpubkey", address) == expected, "another scriptPubKey"
        assert js("verifyAddress", address)["type"] == "p2wsh", "another type"


TESTS = [value for name, value in list(globals().items()) if name.startswith("test_")]


def main():
    passed = 0
    with tempfile.TemporaryDirectory(prefix="btc_segwit_backup_") as folder:
        node = Node(folder)
        try:
            node.start()
            for test in TESTS:
                try:
                    test(node)
                    passed += 1
                    print(f"PASS  {test.__name__}")
                except Exception as error:
                    # The text of other errors can hold a key, so only where it happened.
                    text = str(error) if isinstance(error, (AssertionError, RuntimeError)) else ""
                    print(f"FAIL  {test.__name__}: {type(error).__name__} {text}")
                    for frame in traceback.extract_tb(error.__traceback__):
                        if frame.filename == __file__:
                            print(f"  line {frame.lineno}, in {frame.name}")
        finally:
            node.stop()
    print(f"\n{passed}/{len(TESTS)} passed, {len(TESTS) - passed} failed")
    if len(TESTS) != EXPECTED_TESTS:
        print(f"ERROR: expected {EXPECTED_TESTS} tests, got {len(TESTS)}")
    return 0 if passed == len(TESTS) == EXPECTED_TESTS else 1


if __name__ == "__main__":
    sys.exit(main())
