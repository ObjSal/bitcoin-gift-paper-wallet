#!/usr/bin/env python3
"""QR code tests: what is drawn is read back by an independent reader (jsQR).

- every version 1 to 20, at 4 levels, in 2 modes, from js/qr_generator.js
- each of those codes, module by module, against digests of an independent encoder
- the two codes cropped from finished bills that a click on the real page makes
- the two codes, the texts and the mark of a backup key on a bill of every design and type
- the codes for donations: on the page and in the picture of the README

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
import re
import sys
import threading
import traceback
from urllib.parse import urlencode

from PIL import Image, ImageDraw
from playwright.sync_api import sync_playwright

ROOT = pathlib.Path(__file__).resolve().parents[1]
sys.path.insert(0, str(ROOT / "server"))
sys.path.insert(0, str(ROOT / "tests"))

from bitcoin_crypto import generate_segwit_address  # noqa: E402
from qr_reader import (  # noqa: E402
    ADDRESS_QR_BOX, BOXES, DEFAULT_DESIGN, LAYOUTS, PRIVKEY_QR_BOX, read_qr_code, read_qr_codes)

# Guards against tests silently not running. Update when adding or removing one.
EXPECTED_TESTS = 14

# Made by tests/fixtures/make_qr_digests.py with the "qrcode" package, not needed here.
DIGESTS = ROOT / "tests" / "fixtures" / "qr_digests.json"

LEVELS = {"L": 0, "M": 1, "Q": 2, "H": 3}  # EC_L to EC_H of js/qr_generator.js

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


def test_js_codes_of_every_size_are_read_back(page, _base):
    sizes = list(all_sizes())
    assert len(sizes) == 160
    codes = js_codes(page, [[text, LEVELS[level]] for _, _, level, text in sizes])
    wrong = [s[0] for s, (m, _) in zip(sizes, codes) if m is None or len(m) != s[1] * 4 + 17]
    blank = Image.new("RGB", (50, 50), "white")
    read = read_qr_codes([picture or blank for _, picture in codes])
    unread = [s[0] for s, text in zip(sizes, read) if text != s[3]]
    assert not wrong and not unread, (
        f"{len(wrong)} of the wrong size: {wrong}\n"
        f"{len(unread)} of {len(sizes)} not read back: {unread}")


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
    codes = js_codes(page, [[text, LEVELS[level]] for _, _, level, text in sizes])
    problems = []
    for (name, _, level, _), (m, _) in zip(sizes, codes):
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
            problems.append(f"{name}: {error}")
    assert not problems, f"{len(problems)} of {len(sizes)}:\n" + "\n".join(problems[:12])


def test_the_text_is_never_changed(page, _base):
    texts = [generate_segwit_address("mainnet")["private_key_wif"],
             generate_segwit_address("regtest")["private_key_wif"],
             LEGACY_ADDRESS, "hello", "Hello World", "HELLO WORLD", "bitcoin:" + DONATION_ADDRESS]
    codes = js_codes(page, [[t, LEVELS["M"]] for t in texts])
    changed = [i for i, t in enumerate(texts) if read_qr_code(codes[i][1]) != t]
    assert not changed, f"texts number {changed} came back changed"


def test_text_that_is_not_ascii(page, _base):
    """Its length is that of the UTF-8 bytes: in the length field and for the version."""
    texts = [("10 accents", "é" * 10, 2), ("accents and ASCII", "Señor, 1 café", 2),
             ("bitcoin signs and ASCII", "₿1 for you, ₿2 for me", 2), ("one emoji", "🎁", 1),
             ("version 1, full", "é" * 7, 1), ("one byte more", "é" * 7 + "a", 2),
             ("version 9, full", "é" * 90, 9), ("version 10, longer length field", "é" * 91, 10),
             ("version 20, full", "é" * 333, 20)]
    codes = js_codes(page, [[text, LEVELS["M"]] for _, text, _ in texts])
    problems = []
    for (name, text, version), (matrix, picture) in zip(texts, codes):
        if matrix is None or len(matrix) != version * 4 + 17:
            problems.append(f"{name}: not version {version}")
        if picture is None or read_qr_code(picture) != text:
            problems.append(f"{name}: not read back")
    too_long = "é" * 334  # 668 bytes, 666 fit
    if js_codes(page, [[too_long, LEVELS["M"]]])[0][0] is not None:
        problems.append("a text that is too long was drawn")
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


def test_js_bills_give_back_url_and_address(page, base):
    problems = []
    # The page offers regtest only when our own server answers; the keys still come from the page.
    page.route(f"{base}/api/health", lambda route: route.fulfill(json={"status": "ok"}))
    for network in ("mainnet", "testnet4", "regtest"):
        for kind in ("segwit", "taproot", "tweaked", "segwit_backup"):
            page.goto(f"{base}/index.html")
            page.click("#optSegwit" if kind.startswith("segwit") else "#optTaproot")
            if kind == "tweaked":
                page.check("#backupCheckbox")
            page.select_option("#networkSelect", network)
            if kind == "segwit_backup":
                page.check("#segwitBackupCheckbox")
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
            # The sweep page, opened with the code on the picture, shows the address on the bill.
            page.goto("about:blank")
            page.goto(read_qr_code(bill.crop(PRIVKEY_QR_BOX)) or url)
            page.click("#btnDerive")
            page.wait_for_selector("#cardStep2:not(.hidden)")
            if page.inner_text("#derivedAddress").strip() != address:
                problems.append(f"{network} {kind}: the code opens another address")
    assert not problems, "\n".join(problems)


def test_an_address_where_case_matters_stays_as_it_is(page, _base):
    wif = generate_segwit_address()["private_key_wif"]
    bill = from_data_url(page.evaluate("""async ([address, wif]) => {
        const template = await BillGenerator.loadBillTemplate();
        return BillGenerator.generateBillDataURL(template, address, wif, 'segwit', false, 'mainnet');
    }""", [LEGACY_ADDRESS, wif]))
    assert read_qr_code(bill.crop(ADDRESS_QR_BOX)) == LEGACY_ADDRESS, "address code changed"


# ── Every design ─────────────────────────────────────────────────────────────

KINDS = ("segwit", "taproot", "taproot_tweaked", "segwit_backup")
# Wider and longer than any real one
WIDEST = {"segwit": ("bcrt1q" + "w" * 38, "K" + "W" * 51), "taproot": ("bcrt1p" + "8x7" * 4 + "m" * 46, "c" + "m" * 51),
          "taproot_tweaked": ("bcrt1p" + "w" * 58, "K" + "W" * 51),
          "segwit_backup": ("bcrt1q" + "m" * 58, "K" + "W" * 51)}

# Draws one bill of each [design, kind, address, key], and notes what is put on the canvas and where.
# Without an address, a wallet is made for the run.
DRAW = """async bills => {
    const proto = CanvasRenderingContext2D.prototype, { fillText, fillRect, fill } = proto;
    const pictures = {}, drawn = [];
    for (const { id, picture } of BillGenerator.DESIGNS) pictures[id] = await BillGenerator.loadBillTemplate(picture);
    const hex = text => Uint8Array.from(text.match(/../g), b => parseInt(b, 16));
    let now;
    proto.fillText = function (text, x, y) {
        const m = this.measureText(text);
        const width = letters => this.measureText(letters).width;
        now.texts.push({ text, joined: Math.abs(width('8x7') - width('8') - width('x') - width('7')) > 0.5,
            box: [x - m.actualBoundingBoxLeft, y - m.actualBoundingBoxAscent,
            x + m.actualBoundingBoxRight, y + m.actualBoundingBoxDescent] });
        fillText.call(this, text, x, y);
    };
    proto.fillRect = function (x, y, w, h) {
        if (this.fillStyle === '#000000') now.modules.push([x, y, x + w, y + h]);
        else if (this.fillStyle !== 'rgba(0, 0, 0, 0)') now.painted++;
        fillRect.call(this, x, y, w, h);
    };
    proto.fill = function (...args) {
        const { e, f } = this.getTransform();
        now.keys.push([e, f, this.fillStyle]);
        fill.apply(this, args);
    };
    try {
        for (let [design, kind, address, wif] of bills) {
            const tweaked = kind === 'taproot_tweaked', type = tweaked ? 'taproot' : kind;
            if (!address) {
                const wallet = kind === 'segwit' ? BitcoinCrypto.generateSegwitAddress('mainnet')
                    : kind === 'segwit_backup' ? BitcoinCrypto.generateSegwitBackupAddress('mainnet')
                    : BitcoinCrypto.generateTaprootAddress('mainnet', tweaked);
                address = wallet.address;
                wif = tweaked ? BitcoinCrypto.privateKeyToWif(hex(wallet.tweaked_private_key_hex), true, 'mainnet')
                    : wallet.private_key_wif;
            }
            now = { design, kind, address, wif, texts: [], modules: [], keys: [], painted: 0 };
            now.picture = BillGenerator.generateBillDataURL(
                pictures[design], address, wif, type, tweaked, 'mainnet', design);
            drawn.push(now);
        }
    } finally { Object.assign(proto, { fillText, fillRect, fill }); }
    return drawn;
}"""


def inside(inner, outer, edge=0):
    """Within the box, up to half a pixel for the smooth edges of letters"""
    return (inner[0] >= outer[0] + edge - 0.5 and inner[1] >= outer[1] + edge - 0.5
            and inner[2] <= outer[2] - edge + 0.5 and inner[3] <= outer[3] - edge + 0.5)


def apart(a, b):
    return a[2] <= b[0] or b[2] <= a[0] or a[3] <= b[1] or b[3] <= a[1]


def drawing_problems(bill, base):
    """What is wrong on a bill, without its key"""
    boxes, kind, texts = BOXES[bill["design"]], bill["kind"], bill["texts"]
    url = f"{base}/sweep.html#" + urlencode({"wif": bill["wif"], "network": "mainnet", "type": kind})
    picture = from_data_url(bill["picture"])
    problems = []
    for name, box, expected in (("address", "addressQr", bill["address"].upper()), ("key", "privkeyQr", url)):
        if read_qr_code(picture.crop(boxes[box])) != expected:
            problems.append(f"{name} code: not readable or another text")
        modules = [m for m in bill["modules"] if inside(m, boxes[box])]
        size = min(m[2] - m[0] for m in modules)
        if not all(inside(m, boxes[box], 3 * size) for m in modules):
            problems.append(f"{name} code: less than 3 light modules around it")
    if len(bill["modules"]) != sum(inside(m, boxes[b]) for m in bill["modules"] for b in ("addressQr", "privkeyQr")):
        problems.append("a module outside the two boxes")
    if bill["painted"]:
        problems.append("something is painted over the picture")

    tweaked, backup = kind == "taproot_tweaked", kind == "segwit_backup"
    expected = (["(tweaked)"] * tweaked + ["collect.byteapps.com"] * backup + [bill["wif"]]
                + [" (tweaked)"] * tweaked + [bill["address"]])
    if [t["text"] for t in texts[:-1]] != expected or not re.fullmatch(
            r"\d{4}-\d\d-\d\d \d\d:\d\d:\d\d UTC", texts[-1]["text"]):
        return problems + ["other texts than expected"]
    if any(t["joined"] for t in texts):
        problems.append("the font shows 8x7 as a multiplication")
    places = [t["box"] for t in texts]
    address, key = places[-2], places[expected.index(bill["wif"])]
    if not inside(address, boxes["addressText"]):
        problems.append("the address leaves its box")
    if not inside(key, boxes["keyText"]):
        problems.append("the key leaves its box")
    if tweaked:
        if not inside(places[2], boxes["keyText"]) or not places[2][0] >= key[2]:
            problems.append("(tweaked) is not right after the key")
        if not inside(places[0], boxes["privkeyQr"]) or not all(apart(places[0], m) for m in bill["modules"]):
            problems.append("(tweaked) is over the key's code or leaves its plate")
    if len(bill["keys"]) != 2 * backup:
        problems.append("the mark of a backup key is missing or wrong")
    line = LAYOUTS[bill["design"]]["backupAddress"]
    if backup and not inside(places[0], (line["x1"], line["baseline"] - line["size"], line["x2"], line["baseline"] + 8)):
        problems.append("the address to collect at leaves its place")
    for i, place in enumerate(places):
        others = places[:i] + list(boxes.values()) if i == len(places) - 1 else places[:i]
        if not inside(place, (0, 0, 1843, 784)) or not all(apart(place, other) for other in others):
            problems.append(f"text {i} is over another text or box")
    return problems


def test_every_design_and_type(page, base):
    """Codes, texts and mark, with a key made for the run and with the widest letters"""
    assert list(BOXES) == ["genesis", "cypherpunk", "terminal"] and DEFAULT_DESIGN == "genesis"
    bills = [[design, kind, *texts] for design in BOXES for kind in KINDS for texts in ((None, None), WIDEST[kind])]
    drawn = page.evaluate(DRAW, bills)
    assert len(drawn) == 24
    problems = [f"{b['design']} {b['kind']}: {p}" for b in drawn for p in drawing_problems(b, base)]
    assert not problems, "\n".join(problems)


def test_plates_of_the_pictures_are_light(page, _base):
    """Nothing is painted under the codes and texts, so the boxes have to be on the light plates."""
    designs = page.evaluate("() => BillGenerator.DESIGNS")
    assert [d["id"] for d in designs] == list(BOXES)
    for design in designs:
        picture = Image.open(ROOT / design["picture"]).convert("L")
        assert picture.size == (1843, 784), f"{design['id']}: another size"
        for name, (x1, y1, x2, y2) in BOXES[design["id"]].items():
            plate = picture.crop((x1, y1, x2, y2))
            if name.endswith("Qr"):  # the corners may be cut, 14 px at most
                for corner in ([(0, 0), (14, 0), (0, 14)],
                               [(x2 - x1, y2 - y1), (x2 - x1 - 15, y2 - y1), (x2 - x1, y2 - y1 - 15)]):
                    ImageDraw.Draw(plate).polygon(corner, fill=255)
            assert plate.getextrema()[0] >= 200, f"{design['id']} {name}: not on a light plate"


def test_design_is_the_default_or_a_known_one(page, _base):
    """Without a design the default one is drawn; an unknown one is an error and leaves the canvas as it was."""
    result = page.evaluate("""async wif => {
        const draw = (canvas, picture, ...design) => { BillGenerator.generateBillOnCanvas(
            canvas, picture, 'bc1qtest', wif, 'segwit', false, 'mainnet', ...design); return canvas.toDataURL(); };
        const fresh = () => document.createElement('canvas');
        const genesis = await BillGenerator.loadBillTemplate();
        const canvas = fresh(), refused = [];
        const now = Date; window.Date = class extends now { constructor() { super(0); } };
        const before = draw(canvas, genesis);
        const same = before === draw(fresh(), genesis, 'genesis') && before !== draw(fresh(), genesis, 'terminal');
        window.Date = now;
        for (const design of ['', 'Genesis', 'toString', '__proto__', null, 0]) {
            try { draw(canvas, genesis, design); } catch (e) { refused.push(e.message); }
            try { BillGenerator.generateBillDataURL(genesis, 'bc1qtest', wif, 'segwit', false, 'mainnet', design); }
            catch (e) { refused.push(e.message); }
        }
        return { same, src: genesis.src, refused, untouched: canvas.toDataURL() === before };
    }""", generate_segwit_address()["private_key_wif"])
    assert result["same"], "without a design, another one is drawn"
    assert result["src"].endswith("/assets/bills/genesis.png"), "another picture is the default"
    assert len(result["refused"]) == 12 and len(set(result["refused"])) == 1, "an unknown design was drawn"
    assert result["refused"][0].startswith("Unknown design."), "another error"
    assert result["untouched"], "the canvas was changed"


def grey_steps(picture, box):
    darkest, lightest = picture.crop(box).getextrema()
    return lightest - darkest


def test_background_of_other_texts_is_even(page, _base):
    """The address to collect at and the time have no plate: no lettering or line of the picture is under them."""
    for design in page.evaluate("() => BillGenerator.DESIGNS"):
        picture = Image.open(ROOT / design["picture"]).convert("L")
        collect, time = (LAYOUTS[design["id"]][name] for name in ("backupAddress", "timestamp"))
        line = lambda text, x1, x2, below: (x1, text["baseline"] - text["size"], x2, text["baseline"] + below)
        for name, box in (("backupAddress", line(collect, collect["x1"], collect["x2"], 8)),
                          ("timestamp", line(time, time["right"] - 250, time["right"], 4))):
            steps = grey_steps(picture, box)
            assert steps <= 30, f"{design['id']} {name}: {steps} steps of grey in the background"
        # The same measure finds lettering: "Scan to take the coins", a line higher.
        above = {**collect, "baseline": collect["baseline"] - 32}
        assert grey_steps(picture, line(above, collect["x1"], collect["x2"], 8)) > 100, "the measure is blind"


def test_the_key_is_on_the_right_and_the_address_on_the_left(_page, _base):
    """So a bill can be folded or held with the key covered."""
    middle = 1843 / 2
    for design, boxes in BOXES.items():
        for name in ("keyText", "privkeyQr"):
            assert boxes[name][0] >= middle, f"{design}: {name} is not in the right half"
        assert boxes["addressQr"][2] <= middle, f"{design}: the address's code is not in the left half"
        address, key = boxes["addressText"], boxes["keyText"]
        assert address[0] < middle, f"{design}: the address does not start in the left half"
        assert apart(address, key), f"{design}: the address and the key overlap"


def test_the_densest_code(page, _base):
    """The live site's longest link: readable on each design, and 4 of its modules are light around both codes."""
    drawn = page.evaluate("""async wif => {
        const link = BillGenerator.buildSweepQrContent(wif, 'testnet4', 'taproot', true, BillGenerator.SWEEP_PAGE_URL);
        const draw = QRGenerator.generateQR, { fillRect } = CanvasRenderingContext2D.prototype;
        const made = [];
        let modules;
        QRGenerator.generateQR = (content, level) => draw(content.includes('#wif=') ? link : content, level);
        CanvasRenderingContext2D.prototype.fillRect = function (x, y, w, h) {
            if (this.fillStyle === '#000000') modules.push([x, y, x + w, y + h]);
            fillRect.call(this, x, y, w, h);
        };
        try {
            for (const { id, picture } of BillGenerator.DESIGNS) {
                modules = [];
                const bill = BillGenerator.generateBillDataURL(await BillGenerator.loadBillTemplate(picture),
                    'tb1p' + 'q'.repeat(58), wif, 'taproot', true, 'testnet4', id);
                made.push({ id, picture, bill, modules });
            }
        } finally {
            QRGenerator.generateQR = draw;
            CanvasRenderingContext2D.prototype.fillRect = fillRect;
        }
        return { made, link, count: draw(link, QRGenerator.EC_M).length };
    }""", generate_segwit_address("testnet4")["private_key_wif"])
    assert drawn["link"].startswith("https://byteapps.com/bitcoin-gift-paper-wallet/sweep.html#wif=")
    assert len(drawn["made"]) == 3
    for made in drawn["made"]:
        design, boxes = made["id"], BOXES[made["id"]]
        same = read_qr_code(from_data_url(made["bill"]).crop(boxes["privkeyQr"])) == drawn["link"]
        assert same, f"{design}: the code is not readable"
        code = {}  # from the first to the last dark module
        for name in ("addressQr", "privkeyQr"):
            places = list(zip(*(m for m in made["modules"] if inside(m, boxes[name]))))
            code[name] = [min(places[0]), min(places[1]), max(places[2]), max(places[3])]
        module = (code["privkeyQr"][2] - code["privkeyQr"][0]) / drawn["count"]
        picture = Image.open(ROOT / made["picture"]).convert("L")
        for name, (x1, y1, x2, y2) in code.items():
            edge = round(4 * module)
            around = picture.crop((x1 - edge, y1 - edge, x2 + edge, y2 + edge))
            if design == "cypherpunk":  # cut corners, more than 2 modules from the nearest dark one
                w, h = around.size
                for corner in ([(0, 0), (14, 0), (0, 14)], [(w, h), (w - 15, h), (w, h - 15)]):
                    ImageDraw.Draw(around).polygon(corner, fill=255)
            assert around.getextrema()[0] >= 200, f"{design} {name}: less than 4 light modules around it"


def test_donate_page_code(page, base):
    page.goto(f"{base}/donate.html")
    picture = from_data_url(page.get_attribute("#qrCode img", "src"))
    assert read_qr_code(picture) == f"BITCOIN:{DONATION_ADDRESS.upper()}"
    assert page.get_attribute("#qrCode a", "href") == f"bitcoin:{DONATION_ADDRESS}"


def test_donation_picture(_page, _base):
    """assets/donate_qr.png, which the README shows. In capitals: the same bech32 address."""
    picture = Image.open(ROOT / "assets" / "donate_qr.png").convert("RGB")
    assert read_qr_code(picture) == DONATION_ADDRESS.upper()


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
    if len(TESTS) != EXPECTED_TESTS:
        print(f"ERROR: expected {EXPECTED_TESTS} tests, got {len(TESTS)}")
    return 1 if failed or len(TESTS) != EXPECTED_TESTS else 0


if __name__ == "__main__":
    sys.exit(main())
