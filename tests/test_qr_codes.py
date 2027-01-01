#!/usr/bin/env python3
"""QR code tests: what is drawn is read back by an independent reader (jsQR).

- every version 1 to 20, at 4 levels, in 2 modes, from js/qr_generator.js and
  server/qr_generator.py, which must also draw the same code for the same text
- each of those codes, module by module, against digests of an independent encoder
- the two codes cropped from finished bills: the Python ones, and the JavaScript
  one that a click on the real page makes

Every key is made for the run and used for nothing else. Messages never show one.
"""

from __future__ import annotations

import base64
import functools
import hashlib
import http.server
import io
import json
import pathlib
import sys
import threading
import traceback
from urllib.parse import urlencode

from PIL import Image
from playwright.sync_api import sync_playwright

ROOT = pathlib.Path(__file__).resolve().parents[1]
sys.path.insert(0, str(ROOT / "server"))
sys.path.insert(0, str(ROOT / "tests"))

import qr_generator as qr  # noqa: E402
from bill_generator import ADDRESS_QR_BOX, PRIVKEY_QR_BOX, generate_bill_image  # noqa: E402
from bitcoin_crypto import (  # noqa: E402
    generate_segwit_address, generate_taproot_address, private_key_to_wif)
from qr_reader import read_qr_code, read_qr_codes  # noqa: E402

# Made by tests/fixtures/make_qr_digests.py with the "qrcode" package, not needed here.
DIGESTS = ROOT / "tests" / "fixtures" / "qr_digests.json"

LEVELS = {"L": qr.EC_L, "M": qr.EC_M, "Q": qr.EC_Q, "H": qr.EC_H}

# Most bytes that fit in versions 1 to 20 (ISO/IEC 18004), not taken from our tables.
BYTE_CAPACITY = {
    "L": [17, 32, 53, 78, 106, 134, 154, 192, 230, 271,
          321, 367, 425, 458, 520, 586, 644, 718, 792, 858],
    "M": [14, 26, 42, 62, 84, 106, 122, 152, 180, 213,
          251, 287, 331, 362, 412, 450, 504, 560, 624, 666],
    "Q": [11, 20, 32, 46, 60, 74, 86, 108, 130, 151,
          177, 203, 241, 258, 292, 322, 364, 394, 442, 482],
    "H": [7, 14, 24, 34, 44, 58, 64, 84, 98, 119,
          137, 155, 177, 194, 220, 250, 280, 310, 338, 382],
}
ALPHANUMERIC = "0123456789ABCDEFGHIJKLMNOPQRSTUVWXYZ $%*+-./:"
# Every character fits the alphanumeric mode once it is a capital, as in a WIF.
BASE58 = "abcdefghijkmnopqrstuvwxyz123456789ABCDEFGHJKLMNPQRSTUVWXYZ"

LEGACY_ADDRESS = "1A1zP1eP5QGefi2DMPTfTL5SLmv7DivfNa"  # the genesis block's
DONATION_ADDRESS = "bc1qkmg7qek6vuuw6hqp9sm06krzcr7pwd5jhcr43f"
SWEEP_PAGE = "https://byteapps.com/bitcoin-gift-paper-wallet/sweep.html"


def capacity(version, level, mode):
    size = BYTE_CAPACITY[level][version - 1]
    if mode == "byte":
        return size
    # The same bits, with a shorter length field and 11 bits for two characters.
    bits = size * 8 + (8 - 9 if version <= 9 else 16 - 11)
    bits += 4  # that the byte mode leaves unused
    return bits // 11 * 2 + (1 if bits % 11 >= 6 else 0)


def sample(characters, length):
    x, out = 7, ""
    while len(out) < length:
        x = (x * 1103515245 + 12345) & 0x7FFFFFFF
        out += characters[(x >> 8) % len(characters)]
    return out


def all_sizes():
    """(name, version, level, text) with the longest text of each version."""
    for version in range(1, 21):
        for level in LEVELS:
            for mode, characters in (("alphanumeric", ALPHANUMERIC), ("byte", BASE58)):
                yield (f"{version}-{level} {mode}", version, level,
                       sample(characters, capacity(version, level, mode)))


def from_data_url(url):
    return Image.open(io.BytesIO(base64.b64decode(url.split(",", 1)[1]))).convert("RGB")


def js_codes(page, texts):
    """[(matrix, picture)] of (text, level) from the page's own generator."""
    made = page.evaluate("""list => list.map(([text, level]) => {
        try {
            return [QRGenerator.generateQR(text, level),
                    QRGenerator.generateQRDataURL(text, 410, level)];
        } catch { return null; }
    })""", texts)
    return [(m[0], from_data_url(m[1])) if m else (None, None) for m in made]


def python_matrix(text, level):
    try:
        return qr.generate_qr(text, level)
    except ValueError:  # too long
        return None


def check_all_sizes(name, sizes, codes):
    """codes: one (matrix, picture) for each of all_sizes()"""
    wrong = [s[0] for s, (m, _) in zip(sizes, codes) if m is None or len(m) != s[1] * 4 + 17]
    blank = Image.new("RGB", (50, 50), "white")
    read = read_qr_codes([picture or blank for _, picture in codes])
    unread = [s[0] for s, text in zip(sizes, read) if text != s[3]]
    assert not wrong and not unread, (
        f"{name}: {len(wrong)} of the wrong size: {wrong}\n"
        f"{name}: {len(unread)} of {len(sizes)} not read back: {unread}")


# ── Every size ───────────────────────────────────────────────────────────────

def test_python_codes_of_every_size_are_read_back(_page, _base):
    sizes = list(all_sizes())
    assert len(sizes) == 160
    codes = []
    for _, _, level, text in sizes:
        matrix = python_matrix(text, LEVELS[level])
        codes.append((matrix, matrix and qr.qr_to_image(matrix, module_size=4)))
    check_all_sizes("Python", sizes, codes)


def test_js_codes_of_every_size_are_read_back(page, _base):
    sizes = list(all_sizes())
    codes = js_codes(page, [[text, LEVELS[level]] for _, _, level, text in sizes])
    check_all_sizes("JavaScript", sizes, codes)


def test_js_and_python_draw_the_same_code(page, _base):
    sizes = list(all_sizes())
    codes = js_codes(page, [[text, LEVELS[level]] for _, _, level, text in sizes])
    different = [s[0] for s, (matrix, _) in zip(sizes, codes)
                 if matrix is None or matrix != python_matrix(s[3], LEVELS[s[2]])]
    assert not different, f"{len(different)} of {len(sizes)} differ: {different}"


def format_copies(matrix):
    """The 15 format bits, twice, first bit 14: beside the top left mark, then at the edges."""
    n = len(matrix)
    first = [(8, c) for c in (0, 1, 2, 3, 4, 5, 7, 8)] + [(r, 8) for r in (7, 5, 4, 3, 2, 1, 0)]
    second = [(n - 1 - i, 8) for i in range(7)] + [(8, n - 8 + i) for i in range(8)]
    return [[matrix[r][c] for r, c in places] for places in (first, second)]


def mask_of(matrix):
    bits = format_copies(matrix)[0]
    return sum(bit << (2 - i) for i, bit in enumerate(bits[2:5])) ^ 0b101


def digest(matrix):
    """SHA-256 of the rows as lines of 0 and 1; an undrawn module is an error."""
    assert all(module is True or module is False for row in matrix for module in row), \
        "a module is not drawn"
    rows = "\n".join("".join("01"[module] for module in row) for row in matrix)
    return hashlib.sha256(rows.encode()).hexdigest()


def test_every_module_is_as_an_independent_encoder_draws_it(page, _base):
    """A reader repairs small damage; this finds a single wrong module."""
    expected = json.loads(DIGESTS.read_text(encoding="utf-8"))["codes"]
    sizes = list(all_sizes())
    assert list(expected) == [s[0] for s in sizes], "the fixture is for other codes"
    js = js_codes(page, [[text, LEVELS[level]] for _, _, level, text in sizes])
    problems = []
    for (name, _, level, text), (js_matrix, _) in zip(sizes, js):
        for language, m in (("Python", python_matrix(text, LEVELS[level])), ("JavaScript", js_matrix)):
            try:
                assert m is not None, "no code"
                n = len(m)
                assert m[n - 8][8] is True, "the dark module is light"
                first, second = format_copies(m)
                assert first == second, "the two copies of the format differ"
                assert mask_of(m) == expected[name]["mask"], "another mask"
                # Level and mask, their BCH(15,5) check bits, and the fixed XOR pattern.
                data = {"L": 1, "M": 0, "Q": 3, "H": 2}[level] << 3 | mask_of(m)
                rest = data << 10
                for i in range(4, -1, -1):
                    rest ^= (0b10100110111 << i) if rest >> (i + 10) & 1 else 0
                word = (data << 10 | rest) ^ 0b101010000010010
                assert first == [bool(word >> i & 1) for i in range(14, -1, -1)], "wrong format"
                assert digest(m) == expected[name]["sha256"], "another matrix"
            except AssertionError as error:
                problems.append(f"{language} {name}: {error}")
    assert not problems, f"{len(problems)} of {2 * len(sizes)}:\n" + "\n".join(problems[:12])


def test_block_and_alignment_tables(_page, _base):
    for version in range(1, 21):
        for level, number in LEVELS.items():
            total, ec, blocks1, data1, blocks2, data2 = qr.CAPACITY_TABLE[version][number]
            assert blocks1 * (data1 + ec) + blocks2 * (data2 + (ec if blocks2 else 0)) == total, \
                f"{version}-{level}: the blocks do not add up"
        # Alignment marks end 7 modules from the edge, at equal even distances.
        size, count = version * 4 + 17, version // 7 + 2
        step = -(-(version * 4 + 4) // (count * 2 - 2)) * 2
        marks = [] if version == 1 else [6] + [size - 7 - step * i for i in range(count - 1)][::-1]
        assert qr.ALIGNMENT_POSITIONS[version] == marks, f"version {version}: alignment marks"


def test_the_text_is_never_changed(page, _base):
    texts = [generate_segwit_address("mainnet")["private_key_wif"],
             generate_segwit_address("regtest")["private_key_wif"],
             LEGACY_ADDRESS, "hello", "Hello World", "HELLO WORLD", "bitcoin:" + DONATION_ADDRESS]
    js = [picture for _, picture in js_codes(page, [[t, qr.EC_M] for t in texts])]
    python = [qr.generate_qr_image(t) for t in texts]
    for name, pictures in (("JavaScript", js), ("Python", python)):
        changed = [i for i, t in enumerate(texts) if read_qr_code(pictures[i]) != t]
        assert not changed, f"{name}: texts number {changed} came back changed"


def test_text_that_is_not_ascii(page, _base):
    """Its length is that of the UTF-8 bytes: in the length field and for the version."""
    texts = [("10 accents", "é" * 10, 2), ("accents and ASCII", "Señor, 1 café", 2),
             ("bitcoin signs and ASCII", "₿1 for you, ₿2 for me", 2), ("one emoji", "🎁", 1),
             ("version 1, full", "é" * 7, 1), ("one byte more", "é" * 7 + "a", 2),
             ("version 9, full", "é" * 90, 9), ("version 10, longer length field", "é" * 91, 10),
             ("version 20, full", "é" * 333, 20)]
    js = js_codes(page, [[text, qr.EC_M] for _, text, _ in texts])
    problems = []
    for (name, text, version), (js_matrix, js_picture) in zip(texts, js):
        matrix = python_matrix(text, qr.EC_M)
        picture = matrix and qr.qr_to_image(matrix, module_size=4)
        for language, m, drawn in (("JavaScript", js_matrix, js_picture), ("Python", matrix, picture)):
            if m is None or len(m) != version * 4 + 17:
                problems.append(f"{language}, {name}: not version {version}")
            if drawn is None or read_qr_code(drawn) != text:
                problems.append(f"{language}, {name}: not read back")
        if js_matrix != matrix:
            problems.append(f"{name}: JavaScript and Python differ")
    too_long = "é" * 334  # 668 bytes, 666 fit
    if js_codes(page, [[too_long, qr.EC_M]])[0][0] is not None:
        problems.append("JavaScript: a text that is too long was drawn")
    if python_matrix(too_long, qr.EC_M) is not None:
        problems.append("Python: a text that is too long was drawn")
    assert not problems, "\n".join(problems)


# ── Finished bills ───────────────────────────────────────────────────────────

def bill_problems(bill, address_text, private_text):
    """What is wrong with the two codes; never the key itself."""
    problems = []
    for name, box, expected in (("address", ADDRESS_QR_BOX, address_text),
                                ("private key", PRIVKEY_QR_BOX, private_text)):
        text = read_qr_code(bill.crop(box))
        if text is None:
            problems.append(f"{name} code: not readable")
        elif text != expected:
            capitals = " (the same in capitals)" if text == expected.upper() else ""
            problems.append(f"{name} code: another text{capitals}")
    return problems


def python_wallet(kind, network):
    """(address, WIF on the bill, address type, tweaked), as server.py does it."""
    if kind == "segwit":
        wallet = generate_segwit_address(network)
    else:
        wallet = generate_taproot_address(network, backup_key=kind == "tweaked")
    wif = wallet["private_key_wif"]
    if kind == "tweaked":
        wif = private_key_to_wif(bytes.fromhex(wallet["tweaked_private_key_hex"]), network=network)
    return wallet["address"], wif, "segwit" if kind == "segwit" else "taproot", kind == "tweaked"


def test_python_bills_give_back_key_and_address(_page, _base):
    problems = []
    for network in ("mainnet", "testnet4", "regtest"):
        for kind in ("segwit", "taproot", "tweaked"):
            address, wif, address_type, tweaked = python_wallet(kind, network)
            url = SWEEP_PAGE + "#" + urlencode({
                "wif": wif, "network": network,
                "type": "taproot_tweaked" if tweaked else address_type})
            for sweep_url in (None, url):
                bill = generate_bill_image(address, wif, address_type, tweaked, sweep_url)
                problems += [f"{network} {kind}, {'URL' if sweep_url else 'bare key'}: {p}"
                             for p in bill_problems(bill, address.upper(), sweep_url or wif)]
    assert not problems, "\n".join(problems)


def test_js_bills_give_back_url_and_address(page, base):
    problems = []
    # The page offers regtest only when our own server answers; the keys still come from the page.
    page.route(f"{base}/api/health", lambda route: route.fulfill(json={"status": "ok"}))
    for network in ("mainnet", "testnet4", "regtest"):
        for kind in ("segwit", "taproot", "tweaked"):
            page.goto(f"{base}/index.html")
            page.click("#optSegwit" if kind == "segwit" else "#optTaproot")
            if kind == "tweaked":
                page.check("#backupCheckbox")
            page.select_option("#networkSelect", network)
            page.click("#generateBtn")
            page.wait_for_selector("#results.visible")
            page.wait_for_function(
                "() => document.getElementById('billImage').src.startsWith('data:image')")
            rows = dict(page.eval_on_selector_all("#walletDetails .detail-row", """rows => rows.map(
                r => ['.label', '.value'].map(s => r.querySelector(s).textContent.trim()))"""))
            wif = next(v for k, v in rows.items() if k.endswith("(WIF) \u2014 ON BILL"))
            address = next(v for k, v in rows.items() if v.startswith(("bc1", "tb1", "bcrt1")))
            prefix = {"mainnet": "bc1", "testnet4": "tb1", "regtest": "bcrt1"}[network]
            assert address.startswith(prefix), f"{network} {kind}: an address of another network"
            url = f"{base}/sweep.html#" + urlencode({
                "wif": wif, "network": network,
                "type": "taproot_tweaked" if kind == "tweaked" else kind})
            bill = from_data_url(page.get_attribute("#billImage", "src"))
            problems += [f"{network} {kind}: {p}" for p in bill_problems(bill, address.upper(), url)]
    assert not problems, "\n".join(problems)


def test_an_address_where_case_matters_stays_as_it_is(page, _base):
    wif = generate_segwit_address()["private_key_wif"]
    bills = {"Python": generate_bill_image(LEGACY_ADDRESS, wif)}
    bills["JavaScript"] = from_data_url(page.evaluate("""async ([address, wif]) => {
        const template = new Image();
        template.src = 'assets/bill_template.png';
        await template.decode();
        return BillGenerator.generateBillDataURL(template, address, wif, 'segwit', false, 'mainnet');
    }""", [LEGACY_ADDRESS, wif]))
    wrong = [name for name, bill in bills.items()
             if read_qr_code(bill.crop(ADDRESS_QR_BOX)) != LEGACY_ADDRESS]
    assert not wrong, f"address code changed: {wrong}"


def test_donate_page_code(page, base):
    page.goto(f"{base}/donate.html")
    picture = from_data_url(page.get_attribute("#qrCode img", "src"))
    assert read_qr_code(picture) == f"BITCOIN:{DONATION_ADDRESS.upper()}"
    assert page.get_attribute("#qrCode a", "href") == f"bitcoin:{DONATION_ADDRESS}"


TESTS = [value for name, value in list(globals().items()) if name.startswith("test_")]


class Handler(http.server.SimpleHTTPRequestHandler):
    def log_message(self, *_args):
        pass


class Server(http.server.ThreadingHTTPServer):
    def handle_error(self, request, client_address):
        # A page that is closed while it still loads is no error.
        if not isinstance(sys.exc_info()[1], (BrokenPipeError, ConnectionResetError)):
            super().handle_error(request, client_address)


def main():
    server = Server(
        ("127.0.0.1", 0), functools.partial(Handler, directory=str(ROOT)))
    threading.Thread(target=server.serve_forever, daemon=True).start()
    base = f"http://127.0.0.1:{server.server_port}"
    failed = 0
    with sync_playwright() as p:
        browser = p.chromium.launch()
        for test in TESTS:
            page = browser.new_page()
            page.set_default_timeout(30_000)
            page.route(lambda url: not url.startswith(base), lambda route: route.abort())
            try:
                page.goto(f"{base}/index.html")
                test(page, base)
                print(f"PASS  {test.__name__}")
            except AssertionError as error:
                failed += 1
                print(f"FAIL  {test.__name__}\n{error}")
            except Exception:
                failed += 1
                print(f"FAIL  {test.__name__}")
                traceback.print_exc()
            finally:
                page.close()
        browser.close()
    server.shutdown()
    print(f"\n{len(TESTS) - failed}/{len(TESTS)} passed, {failed} failed")
    return 1 if failed else 0


if __name__ == "__main__":
    sys.exit(main())
