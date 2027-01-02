#!/usr/bin/env python3
"""
SegWit bills with a separate backup key, used as their owner would use them.

Each test makes its bills on the generator page, reads the codes from the picture that was
downloaded, and moves real coins on a regtest node through the sweep and recover pages.
What was paid, to whom and with which key is read from the block. Steps: backup_bill_steps.py.

The mainnet and testnet4 tests use the pages as the live site serves them, without the local server.
An output script is the same on every network, so the coins lie on the regtest node, and
NodeExplorer answers for mempool.space, for both networks, with what that node says.

Requires Bitcoin Core, Node, Pillow, Playwright and pypdfium2.

Usage:
    python3 tests/test_segwit_backup_bills.py
    python3 tests/test_segwit_backup_bills.py race tip   # only tests with these words in their name
"""

import base64
import io
import json
import pathlib
import queue
import subprocess
import sys
import tempfile
import threading
import time
import unittest.mock

import pypdfium2
from PIL import Image, ImageEnhance, ImageFilter
from playwright.sync_api import sync_playwright

import test_segwit_backup_bills_testnet4 as by_hand
from backup_bill_steps import (
    KIND_NAME, PREFIX, NO_COINS, NODE, Bill, NodeExplorer, Person, app, assert_no_coins, backup_key, check_balance,
    choose_file, coins_at, destination, details, explain, extract_result_data, fill_in, fund, import_file,
    key_used, mine, new_bill, open_coins, open_generator, open_link, press_download, press_generate,
    press_second_address, private_key_to_public_key, rpc, sats, script_of, send, type_key, wif_to_private_key)
from bitcoin_crypto import generate_segwit_address
from qr_reader import ADDRESS_QR_BOX, PRIVKEY_QR_BOX, read_qr_code
from test_broken_bill_rescue import Handler, OwnNode
from test_pages_static import static_host
from test_qr_codes import Server

# Guards against tests silently not running. Update when adding or removing one.
EXPECTED_TESTS = 40
WORKERS = 4   # browsers at the same time

COIN = 1_234_567  # sats
TOO_LITTLE = "Insufficient funds for this fee rate"
TIP_LEFT_OUT = "No tip: the smallest is 294 sats"
ERROR_COLOUR = "rgb(232, 160, 160)"   # the text of the error boxes


def too_small_rest(left, limit):
    return f"Only {left} sats left after the fee. The smallest amount that can be sent is {limit}."


def assert_problem(page, text, button):
    """The box says it in the colour of an error, and the button that sends is off."""
    shown = page.inner_text("#receiveAmount").strip()
    assert shown == text, f"another text: {shown}"
    assert page.locator("#receiveAmount").evaluate("e => getComputedStyle(e).color") == ERROR_COLOUR, "another colour"
    assert page.is_disabled(button), "the button can be pressed"


# ============================================================
# Every way in, to every kind of address
# ============================================================

# A spend each: kind of address, number of coins, fee, and the tip on the sweep page
SPENDS = [("P2WPKH", 1, 1, "0"), ("P2WSH", 3, 7, "0.5"), ("P2TR", 1, "low", None),
          ("P2WPKH", 4, 11, "0.1"), ("P2WSH", 1, 2, ("sats", 54_321)), ("P2TR", 3, 23, ("sats", 294))]
MAINNET_SPENDS = [("P2WSH", 2, "low", None), ("P2WPKH", 1, 3, "0"), ("P2TR", 1, "high", ("sats", 294))]
TESTNET4_SPENDS = [("P2WPKH", 1, "low", None), ("P2WSH", 3, "high", "0"), ("P2TR", 2, 4, ("sats", 5_000))]


def refused_destinations(person, bill, button):
    """Old kinds of address, and one of another network. Nothing is sent, and the page goes on."""
    page = person.page
    prefix = f"{PREFIX[person.network]}1"
    other = {"regtest": "testnet4", "testnet4": "mainnet", "mainnet": "testnet4"}[person.network]
    for kind, network in (("P2PKH", person.network), ("P2SH", person.network), ("P2WPKH", other)):
        page.fill("#destAddress", destination(kind, network)[0])
        page.click(button)
        person.expect_message(f'This is not a valid "{prefix}..." address' if kind != "P2WPKH" else
                              f'Expected a "{prefix}..." address')
        assert page.is_visible("#cardStep3") and not page.is_visible("#cardResult"), f"{kind}: the page went on"
    assert not person.broadcasts, "a transaction was sent to an address that was refused"


def all_spends(meet, way, turn, network="regtest", spends=SPENDS):
    """The same bill is filled and emptied again and again, each time on a fresh page."""
    person = meet(network)
    bill = new_bill(person)
    for number, (kind, count, _fee, _tip) in enumerate(spends):
        # Another fee and tip for each way in, so that the ways together meet all of them
        _kind, _count, fee, tip = spends[(number + turn) % len(spends)]
        fund(bill, *(COIN + 1000 * n for n in range(count)))
        open_coins(person, bill, way)
        assert person.page.is_visible("#balanceDisplay"), "no balance to be seen"
        shown = sats(person.page.text_content("#balanceDisplay"))
        assert shown == sum(coins_at(bill.output_script).values()), "another balance"
        if number == 0:
            refused_destinations(person, bill, "#btnRecover" if way == "file" else "#btnSweep")
        send(person, bill, kind, fee, None if way == "file" else tip)


def test_way_link(meet):
    all_spends(meet, "link", 0)


def test_way_second_address(meet):
    all_spends(meet, "second address", 1)


def test_way_kind_chosen(meet):
    all_spends(meet, "kind chosen", 2)


def test_way_file(meet):
    all_spends(meet, "file", 3)


# Mainnet bills, as the live page makes them. Their coins are on the regtest node: a script is the same there.

def test_mainnet_link(meet):
    all_spends(meet, "link", 0, "mainnet", MAINNET_SPENDS)


def test_mainnet_second_address(meet):
    all_spends(meet, "second address", 1, "mainnet", MAINNET_SPENDS[:2])


def test_mainnet_kind_chosen(meet):
    all_spends(meet, "kind chosen", 0, "mainnet", MAINNET_SPENDS[1:])


def test_mainnet_file(meet):
    all_spends(meet, "file", 0, "mainnet", MAINNET_SPENDS)


def test_testnet4_link(meet):
    all_spends(meet, "link", 0, "testnet4", TESTNET4_SPENDS)


def test_testnet4_second_address(meet):
    all_spends(meet, "second address", 1, "testnet4", TESTNET4_SPENDS)


def test_testnet4_kind_chosen(meet):
    all_spends(meet, "kind chosen", 2, "testnet4", TESTNET4_SPENDS)


def test_testnet4_file(meet):
    all_spends(meet, "file", 1, "testnet4", TESTNET4_SPENDS)


# ============================================================
# The bill on paper. new_bill() has compared picture, texts and file.
# ============================================================

def sweep_from_reading(person, bill, address_code, link):
    """The coins go by what was read from the paper."""
    assert address_code == bill.address.upper(), "another address was read"
    same = link == bill.link
    assert same, "another link was read"
    bill.link = link
    fund(bill, COIN)
    open_coins(person, bill, "link")
    hidden = "wif" not in person.page.evaluate("() => location.href")
    assert hidden, "the key stays in the address bar"
    send(person, bill)


def photo(picture, box):
    """A stand-in for a phone camera aimed at one code: small, tilted, blurred, grey, and a JPEG."""
    edge = 25
    left, top, right, bottom = box
    view = picture.crop((max(left - edge, 0), max(top - edge, 0), right + edge, bottom + edge))
    view = view.resize((view.width * 6 // 10, view.height * 6 // 10), Image.BILINEAR)
    view = view.rotate(4, Image.BICUBIC, expand=True, fillcolor=(120, 110, 100))
    view = ImageEnhance.Contrast(view.filter(ImageFilter.GaussianBlur(0.8))).enhance(0.6)
    saved = io.BytesIO()
    view.save(saved, "JPEG", quality=60)
    return Image.open(saved).convert("RGB")


def test_bill_from_a_photo(meet):
    for network in ("regtest", "testnet4"):
        person = meet(network)
        bill = new_bill(person)
        sweep_from_reading(person, bill, *(read_qr_code(photo(bill.picture, box))
                                           for box in (ADDRESS_QR_BOX, PRIVKEY_QR_BOX)))


def printed_codes(pdf, dpi=300):
    """The texts of the two codes, from the PDF as a black and white printer puts it on paper"""
    document = pypdfium2.PdfDocument(pdf)
    found = []
    for page in document:
        for item in page.get_objects(filter=[pypdfium2.raw.FPDF_PAGEOBJ_IMAGE]):
            place = item.get_bounds()
            outer = item.container
            while outer:   # a group in the PDF has its own coordinates
                place, outer = outer.get_matrix().on_rect(*place), outer.container
            left, bottom, right, top = place
            if right - left > 300:   # points: the bill, not an icon
                found.append((page, (left, page.get_height() - top, right, page.get_height() - bottom)))
    assert len(found) == 1, f"{len(found)} pictures of a bill on paper instead of one"
    page, area = found[0]
    assert area[0] >= 0 and area[1] >= 0 and area[2] <= page.get_width() and area[3] <= page.get_height(), \
        "the bill is cut off at the edge of the paper"
    scale = dpi / 72
    paper = page.render(scale=scale).to_pil().convert("L").crop(tuple(round(v * scale) for v in area))
    ratio = paper.width / 1843   # boxes are in pixels of the picture
    return [read_qr_code(paper.crop(tuple(round(v * ratio) for v in box)))
            for box in (ADDRESS_QR_BOX, PRIVKEY_QR_BOX)]


def test_bill_from_a_printed_pdf(meet):
    """The site has no print button and no print styles. So: the browser prints the page with the
    bill on it, and the downloaded picture at 156 mm, the width of a banknote."""
    for network in ("regtest", "testnet4"):
        person = meet(network)
        bill = new_bill(person)
        person.page.wait_for_function("() => document.getElementById('billImage').naturalWidth === 1843")
        if network == "regtest":
            pdf = person.page.pdf(format="A4")
        else:
            person.page.goto("about:blank")
            person.page.set_content('<img style="width: 156mm" src="data:image/png;base64,'
                                    + base64.b64encode(bill.png).decode() + '">')
            person.page.evaluate("() => document.images[0].decode()")
            pdf = person.page.pdf(format="A4")
        sweep_from_reading(person, bill, *printed_codes(pdf))


# ============================================================
# Too few coins
# ============================================================

def test_coins_below_the_fee(meet):
    """All ways in: the page says so, and the button that sends cannot be pressed."""
    person = meet("regtest")
    page = person.page
    bill = new_bill(person)
    fund(bill, 400)
    for way in ("link", "second address", "kind chosen", "file"):
        open_coins(person, bill, way)
        button = fill_in(person, destination("P2WPKH", "regtest")[0], 5, None)
        assert_problem(page, TOO_LITTLE, button)
    assert not person.broadcasts
    # More coins, and the page takes all of them.
    fund(bill, COIN)
    open_coins(person, bill, "link")
    send(person, bill, fee=5, tip="0")


def test_tip_above_the_coins(meet):
    person = meet("regtest")
    page = person.page
    bill = new_bill(person)
    fund(bill, COIN)
    open_coins(person, bill, "link")
    address = destination("P2TR", "regtest")[0]
    for tip in (COIN, COIN - 50, 10 * COIN):
        button = fill_in(person, address, 2, ("sats", tip))
        assert_problem(page, TOO_LITTLE, button)
    assert not person.broadcasts
    send(person, bill, tip=("sats", 1_000))


# ============================================================
# The smallest amounts that a node takes, for every kind of bill
# ============================================================

DUST_LIMIT = {"P2WPKH": 294, "P2WSH": 330, "P2TR": 330}   # sats; the node confirms them below
OUTPUT = {"P2WPKH": 31, "P2WSH": 43, "P2TR": 43}          # vB
# vB of a transaction with one coin and one output, for which the page asks the fee
SIZE = {"segwit": lambda out: 80 + out, "taproot": lambda out: 69 + out, "taproot_tweaked": lambda out: 69 + out,
        "segwit_backup": lambda out: 51 + out + 38, "recover segwit_backup": lambda out: 51 + out + 38,
        "recover taproot_tweaked": lambda out: 51 + out + 35}


def small_bill(person, way):
    """(bill, what opens it on a fresh page)"""
    bill = new_bill(person, way.split()[-1])
    if not way.startswith("recover"):
        def open_bill():
            person.page.goto("about:blank")
            open_coins(person, bill, "link")
    elif bill.kind == "segwit_backup":
        def open_bill():
            open_coins(person, bill, "file")
    else:
        _name, data = press_download(person.page, "Download Backup Recovery")

        def open_bill():
            page = person.page
            page.goto("about:blank")
            page.goto(f"{person.base}/recover.html")
            page.wait_for_load_state("networkidle")
            page.set_input_files("#importFileInput",
                                 {"name": "backup.json", "mimeType": "application/json", "buffer": data})
            page.wait_for_selector("#importStatus:has-text('Imported')")
            page.click("#btnDerive")
            check_balance(person, bill)
            page.wait_for_selector("#cardStep3:not(.hidden)")
    return bill, open_bill


def assert_node_refuses(person, button):
    """Without the limit of the page, the same transaction is sent, and the node calls it dust."""
    page = person.page
    page.evaluate("() => { BitcoinCrypto.dustLimit = () => 0; updateFeeEstimate(); }")
    before = len(person.broadcasts)
    page.click(button)
    person.expect_message("Broadcast failed", "dust")
    assert person.broadcasts[before:] == [False]


def smallest_rest(meet, way, kinds, network="regtest"):
    person = meet(network)
    page = person.page
    bill, open_bill = small_bill(person, way)
    for kind in kinds:
        size, limit = SIZE[way](OUTPUT[kind]), DUST_LIMIT[kind]
        tip = None if way.startswith("recover") else "0"
        fund(bill, 2 * size + limit - 1)
        open_bill()
        button = fill_in(person, destination(kind, network)[0], 2, tip)
        problem = too_small_rest(limit - 1, limit)
        assert_problem(page, problem, button)
        # Past the button: refused before anything is signed
        page.evaluate("""button => {
            window.__signed = 0;
            for (const name of Object.keys(BitcoinCrypto).filter(n => n.startsWith('buildSigned'))) {
                const real = BitcoinCrypto[name];
                BitcoinCrypto[name] = (...args) => { window.__signed++; return real(...args); };
            }
            document.querySelector(button).disabled = false;
        }""", button)
        page.click(button)
        assert person.expect_message() == problem, f"{kind}: the message is not the text in the box"
        assert page.evaluate("() => window.__signed") == 0, f"{kind}: signed before it was refused"
        assert_node_refuses(person, button)
        # At the limit, with another fee: the rest arrives
        open_bill()
        send(person, bill, kind, 1, tip)
        fund(bill, 2 * size + limit)
        open_bill()
        tx = send(person, bill, kind, 2, tip)
        assert int(tx["vout"][0]["value"] * 10**8) == limit, f"{kind}: setup: another rest than the limit"


def test_smallest_rest_of_a_sweep(meet):
    smallest_rest(meet, "segwit_backup", ("P2WPKH", "P2WSH", "P2TR"))


def test_smallest_rest_with_the_backup_file(meet):
    smallest_rest(meet, "recover segwit_backup", ("P2WPKH", "P2WSH", "P2TR"), "testnet4")


def test_smallest_rest_of_other_bills(meet):
    for way, kind in (("segwit", "P2WSH"), ("taproot", "P2WPKH"), ("taproot_tweaked", "P2TR")):
        smallest_rest(meet, way, [kind])


def test_smallest_rest_of_a_taproot_recovery(meet):
    smallest_rest(meet, "recover taproot_tweaked", ("P2WPKH", "P2TR"))


def smallest_tip(meet, kind, network="regtest"):
    """A tip below the limit is left out, with its cost: the recipient gets the sats."""
    person = meet(network)
    page = person.page
    bill, open_bill = small_bill(person, kind)
    # 0.99% of these is 293 and 294 sats
    for total, tip, paid in ((29_696, None, 0), (29_697, None, 294),
                             (COIN, ("sats", 293), 0), (COIN, ("sats", 294), 294)):
        fund(bill, total)
        open_bill()
        if tip is None:
            assert page.input_value("#tipSats") == (str(paid) if paid else ""), "another tip in the field"
        else:
            page.click("#tipToggle")
            page.fill("#tipSats", str(tip[1]))
            page.click("#tipToggle")
        for is_open in (False, True):   # left out: explained in both states
            if is_open:
                page.click("#tipToggle")
            summary = page.inner_text("#tipSummary") if page.is_visible("#tipSummary") else None
            assert (summary == TIP_LEFT_OUT) == (paid == 0), f"{total} sats: the heading says {summary}"
            assert page.is_visible("#tipLeftOut") == (is_open and not paid), "the text under the field"
        if not paid and tip:
            button = fill_in(person, destination("P2WPKH", network)[0], 2, tip)
            assert_node_refuses(person, button)
            open_bill()
        tx = send(person, bill, "P2WPKH", 2, tip)   # checks amounts, fee, and what the page shows
        assert len(tx["vout"]) == (2 if paid else 1)


def test_smallest_tip(meet):
    smallest_tip(meet, "segwit_backup", "testnet4")


def test_smallest_tip_from_other_bills(meet):
    for kind in ("segwit", "taproot", "taproot_tweaked"):
        smallest_tip(meet, kind)


def test_no_tip_is_not_called_too_small(meet):
    """Each button, on a bill for which every tip is too small"""
    person = meet("regtest")
    page = person.page
    bill = new_bill(person)
    fund(bill, 20_000)
    open_coins(person, bill, "link")
    for is_open in (True, False):
        for percent in ("0.99", "0.5", "0.1", "0"):
            fill_in(person, destination("P2WPKH", "regtest")[0], 1, percent)
            if not is_open:
                page.click("#tipToggle")
            left_out = percent != "0"
            assert page.text_content("#tipSummary") == (TIP_LEFT_OUT if left_out else "No tip"), f"{percent}%"
            assert page.is_visible("#tipSummary") == (left_out or not is_open)
            assert page.is_visible("#tipLeftOut") == (left_out and is_open)
    send(person, bill, fee=1)


def test_tip_address_that_cannot_be_read(meet):
    """It cannot happen with the page as it is. If it ever does, the coins still move, without a tip."""
    person = meet("regtest")
    page = person.page
    bill = new_bill(person)
    for tip in ("0", "0.99", ("sats", 5_000)):
        fund(bill, COIN)
        open_coins(person, bill, "link")
        address, to = destination("P2WPKH", "regtest")
        page.evaluate("() => { document.getElementById('tipAddress').value = 'not an address'; }")
        page.click(fill_in(person, address, 2, tip))
        page.wait_for_selector("#cardResult:not(.hidden)")
        assert extract_result_data(page)["tip_sat"] == 0
        assert list(coins_at(to).values()) == [COIN - 2 * SIZE["segwit_backup"](31)], f"{tip}: another amount"
        assert page.text_content("#tipSummary") == "No tip"


def test_script_refuses_a_rate_that_is_a_typing_error(meet):
    for rate, refused in ((51, True), (100, True), (50, False)):
        with tempfile.TemporaryDirectory() as folder:
            # Without a key, so that nothing can be sent in any case
            (pathlib.Path(folder) / "key").write_text("")
            run = subprocess.run(
                [sys.executable, by_hand.__file__, "--save-to", folder, "--key-file", f"{folder}/key",
                 "--rate", str(rate), "--sats", "100000"], capture_output=True, text=True, timeout=60)
        assert run.returncode != 0 and ("typing error" in run.stderr) == refused, f"rate {rate}"
        assert refused or "TESTNET4_WIF is missing" in run.stderr


def test_tip_that_leaves_too_little(meet):
    """"Lower the tip." only where that helps"""
    person = meet("regtest")
    page = person.page
    bill = new_bill(person)
    fund(bill, 800)
    open_coins(person, bill, "link")
    address = destination("P2WPKH", "regtest")[0]
    # 120 vB without a tip, 31 more with one
    button = fill_in(person, address, 1, ("sats", 400))
    assert_problem(page, "Only 249 sats left after the fee and the tip. Lower the tip.", button)
    button = fill_in(person, address, 3, ("sats", 294))   # without it 440 are left
    assert_problem(page, "Only 53 sats left after the fee and the tip. Lower the tip.", button)
    send(person, bill, fee=1, tip="0")
    # To P2WSH: 132 vB without a tip, 31 more with one. Of 458 sats, 326 are left without the tip: too few.
    fund(bill, 458)
    open_coins(person, bill, "link")
    button = fill_in(person, destination("P2WSH", "regtest")[0], 1, ("sats", 294))
    assert_problem(page, "Only 1 sats left after the fee and the tip. The smallest amount that can be sent is 330.",
                   button)
    send(person, bill, fee=1, tip="0")
    fund(bill, 462)   # now 330 are left without it
    open_coins(person, bill, "link")
    button = fill_in(person, destination("P2WSH", "regtest")[0], 1, ("sats", 294))
    assert_problem(page, "Only 5 sats left after the fee and the tip. Lower the tip.", button)
    send(person, bill, "P2WSH", fee=1, tip="0")


def sticking_out(page):
    """What is wider than the window or than the inside of its card"""
    return page.evaluate("""() => {
        const wrong = [];
        if (document.documentElement.scrollWidth > innerWidth) wrong.push('the page itself');
        for (const card of document.querySelectorAll('.card')) {
            const box = card.getBoundingClientRect(), style = getComputedStyle(card);
            for (const el of card.querySelectorAll('*')) {
                const r = el.getBoundingClientRect();
                if (r.width && (r.right > box.right - parseFloat(style.paddingRight) + 1
                        || r.left < box.left + parseFloat(style.paddingLeft) - 1)) {
                    wrong.push(`${el.tagName} ${el.id}: ${Math.round(r.right - box.right)} px past the card`);
                }
            }
        }
        return wrong;
    }""")


def test_nothing_sticks_out_on_a_phone(meet):
    person = meet("testnet4")
    page = person.page
    bill = new_bill(person)
    fund(bill, 700)
    wrong = []
    for way in ("link", "second address", "file"):
        open_coins(person, bill, way)
        for width in (360, 390, 820):
            page.set_viewport_size({"width": width, "height": 800})
            for fee, tip in ((1, ("sats", 200)), (3, None)) if way != "file" else ((1, None), (3, None)):
                fill_in(person, destination("P2WSH", "testnet4")[0], fee, tip)
                wrong += [f"{way}, {width} px: {what}" for what in sticking_out(page)]
    assert not wrong, "\n".join(sorted(set(wrong)))


# ============================================================
# Two keys for one bill
# ============================================================

def test_bill_key_then_backup_key(meet):
    giver, recipient = meet("regtest"), meet("regtest")
    bill = new_bill(giver)
    fund(bill, COIN, 2 * COIN)
    open_coins(recipient, bill, "link")
    send(recipient, bill, "P2TR")
    # The giver looks: empty. New coins arrive, and the same page takes them back.
    import_file(giver, bill)
    assert_no_coins(giver)
    fund(bill, COIN)
    giver.page.click("#btnCheckBalance")
    giver.page.wait_for_selector("#cardStep3:not(.hidden)")
    send(giver, bill, "P2WSH")


def test_backup_key_then_bill_key(meet):
    giver, recipient = meet("testnet4"), meet("testnet4")
    bill = new_bill(giver)
    fund(bill, COIN)
    open_coins(giver, bill, "file")
    send(giver, bill)
    open_link(recipient, bill)
    assert_no_coins(recipient)
    fund(bill, COIN, COIN)
    recipient.page.click("#btnCheckBalance")
    recipient.page.wait_for_selector("#cardStep3:not(.hidden)")
    send(recipient, bill)


def assert_lost(person, *reasons):
    """The transaction was refused: one message, and no sign of success."""
    text = person.expect_message("Broadcast failed")
    assert any(r in text for r in reasons), f"another reason: {text}"
    page = person.page
    page.wait_for_selector("#btnSweep:not([disabled]):visible, #btnRecover:not([disabled]):visible")
    assert not page.is_visible("#cardResult"), "a false success"
    assert person.broadcasts[-1] is False


def test_race_for_the_same_coins(meet):
    """Both have the coins on the screen. One is first, and its transaction is in a block."""
    for network, first, second in (("regtest", "link", "file"), ("testnet4", "file", "second address")):
        winner, loser = meet(network), meet(network)
        bill = new_bill(winner)
        fund(bill, COIN, COIN)
        open_coins(winner, bill, first)
        open_coins(loser, bill, second)
        send(winner, bill)
        address, script = destination("P2WPKH", network)
        loser.page.click(fill_in(loser, address, 50, None))
        assert_lost(loser, "bad-txns-inputs-missingorspent")
        assert coins_at(script) == {}
        # Again from the start: the page says that nothing is there.
        (import_file if second == "file" else open_link)(loser, bill)
        assert_no_coins(loser)


def test_race_before_the_first_block(meet):
    """The first transaction waits for a block. The same fee rate loses, a higher one replaces it:
    until then neither of the two can be sure of the coins."""
    giver, recipient = meet("testnet4"), meet("testnet4")
    bill = new_bill(giver)
    fund(bill, COIN)
    open_coins(recipient, bill, "link")
    open_coins(giver, bill, "file")
    theirs, to_recipient = destination("P2WPKH", "testnet4")
    ours, to_giver = destination("P2WPKH", "testnet4")

    with NODE:   # so that no other test mines a block now
        recipient.page.click(fill_in(recipient, theirs, 4, "0"))
        recipient.page.wait_for_selector("#cardResult:not(.hidden)")
        giver.page.click(fill_in(giver, ours, 4, None))
        assert_lost(giver, "insufficient fee", "txn-mempool-conflict")
        giver.page.click(fill_in(giver, ours, 9, None))
        giver.page.wait_for_selector("#cardResult:not(.hidden)")
        mine()
    assert coins_at(to_recipient) == {} and len(coins_at(to_giver)) == 1, "the lower fee won"
    tx = rpc("getrawtransaction", extract_result_data(giver.page)["txid"], "1")
    assert key_used(tx, bytes.fromhex(bill.script)) == "backup"


# ============================================================
# Mix-ups
# ============================================================

def test_file_of_another_bill(meet):
    person = meet("regtest")
    open_generator(person)
    empty, full = press_generate(person), press_generate(person, button=".new-btn")
    fund(full, COIN)
    import_file(person, empty)
    assert_no_coins(person)
    assert list(coins_at(full.output_script).values()) == [COIN]
    # The right file, on the page that is still open
    person.page.click("#cardStep2 >> text=Start Over")
    choose_file(person, full)
    person.page.wait_for_selector("#cardStep3:not(.hidden)")
    send(person, full)


def test_key_without_the_second_address(meet):
    """As an ordinary SegWit, Taproot or tweaked bill, the key shows other addresses, without coins."""
    person = meet("testnet4")
    page = person.page
    bill = new_bill(person)
    fund(bill, COIN)
    for kind in ("segwit", "taproot", "taproot_tweaked"):
        type_key(person, bill.key, kind)
        assert page.inner_text("#derivedAddress").strip() != bill.address
        page.click("#btnCheckBalance")
        assert_no_coins(person)
        offered = page.is_visible("#otherAddressOffer")
        assert offered == (kind == "segwit"), f"{kind}: offer of a second address"
        if offered:
            words = " ".join(page.inner_text("#otherAddressOffer").split())
            assert "two keys" in words and f'or the words "{KIND_NAME}"?' in words
    assert len(person.looked_up) == 3 and bill.address not in person.looked_up, \
        "the page asked for the second address by itself"
    assert not person.broadcasts and list(coins_at(bill.output_script).values()) == [COIN]


def test_backup_key_on_the_sweep_page(meet):
    """The key from the file is no key of a bill. Neither of its addresses holds the coins."""
    person = meet("regtest")
    page = person.page
    bill = new_bill(person)
    fund(bill, COIN)
    type_key(person, backup_key(bill))
    page.click("#btnCheckBalance")
    assert_no_coins(person)
    page.click("#btnOtherAddress")
    page.wait_for_selector("#errorBox:has-text('none at the second address of this key')")
    assert not page.is_visible("#cardStep3")
    type_key(person, backup_key(bill), "segwit_backup")
    assert page.inner_text("#derivedAddress").strip() != bill.address
    page.click("#btnCheckBalance")
    assert_no_coins(person, NO_COINS + ' If your bill has no backup key, press "Start Over" and choose '
                                       '"SegWit" instead.')
    assert list(coins_at(bill.output_script).values()) == [COIN] and not person.broadcasts


def test_coins_at_both_addresses_of_a_key(meet):
    """Somebody also paid to the usual address of the key. Each spend takes the coins it shows."""
    person = meet("regtest")
    page = person.page
    bill = new_bill(person)
    public_key = bytes(private_key_to_public_key(wif_to_private_key(bill.key)["private_key"])).hex()
    script = rpc("decodescript", "21" + public_key + "ac")["segwit"]["hex"]
    usual = Bill("segwit", "regtest", rpc("decodescript", script)["address"], bill.key, "", b"", None, script)
    fund(bill, COIN, COIN)
    fund(usual, 3 * COIN)
    type_key(person, bill.key)
    check_balance(person, usual)
    page.wait_for_selector("#cardStep3:not(.hidden)")
    assert not page.is_visible("#foundNote"), "a note about a second address"
    send(person, usual)
    assert list(coins_at(bill.output_script).values()) == [COIN, COIN], "coins of the second address moved"
    open_coins(person, bill, "second address")
    send(person, bill)


def test_two_bills_in_one_tab(meet):
    """Made one after the other. Each picture and file moves the coins of its own bill only."""
    person = meet("regtest")
    open_generator(person)
    bills = [press_generate(person), press_generate(person, button=".new-btn")]
    assert bills[0].address != bills[1].address
    for taken, other in (bills, bills[::-1]):
        fund(taken, COIN)
        fund(other, 2 * COIN)
        open_coins(person, taken, "file")
        send(person, taken)
        assert list(coins_at(other.output_script).values()) == [2 * COIN], "coins of the other bill moved"
        fund(taken, COIN)
        open_coins(person, other, "link")
        send(person, other)
        assert list(coins_at(taken.output_script).values()) == [COIN], "coins of the other bill moved"
        open_coins(person, taken, "link")
        send(person, taken)


def test_other_kinds_after_it_in_the_same_tab(meet):
    """One tab of the sweep page, one link after the other."""
    person = meet("regtest")
    page = person.page
    bills = [new_bill(person, kind) for kind in ("segwit_backup", "segwit", "taproot", "taproot_tweaked")]
    for bill in bills:
        fund(bill, COIN)
    page.goto("about:blank")
    page.goto(bills[0].link)
    page.evaluate("() => { window.__same = true; }")
    for bill in bills:
        open_coins(person, bill, "link")
        send(person, bill, "P2TR")
    # And back, with the key typed after "Sweep Another"
    fund(bills[0], COIN)
    page.get_by_role("button", name="Sweep Another").click()
    page.fill("#wifInput", bills[0].key)
    page.check('input[name="addrType"][value="segwit"]')
    page.click("#btnDerive")
    page.wait_for_selector("#cardStep2:not(.hidden)")
    page.click("#btnCheckBalance")
    assert_no_coins(person)
    press_second_address(person, bills[0])
    send(person, bills[0], tip="0.5")
    assert page.evaluate("() => window.__same === true"), "setup: the page was loaded again"


# ============================================================
# Other networks
# ============================================================

def test_ordinary_bill_unless_ticked(meet):
    """A fresh page, and one where the box was ticked for another network: the bill is an ordinary one."""
    for network, before in (("mainnet", None), ("mainnet", "testnet4"), ("regtest", "mainnet")):
        person = meet(network)
        page = person.page
        open_generator(person, "segwit")
        if before:
            page.select_option("#networkSelect", before)
            page.check("#segwitBackupCheckbox")
            page.select_option("#networkSelect", network)
        assert page.is_visible("#segwitBackupOption"), f"not offered for {network}"
        assert not page.is_checked("#segwitBackupCheckbox"), f"ticked for {network} by itself"
        bill = press_generate(person, "segwit")   # the kind is in the code on the picture
        assert bill.address.startswith(f"{PREFIX[network]}1q") and len(bill.address) == len(PREFIX[network]) + 40
        assert details(page)["Address Type"] == "SegWit (P2WPKH)"
        assert not page.is_visible("#downloadSegwitBackupBtn")


def funding_coins(folder, *amounts):
    """A key for the script, in the file that it reads. Returns (key, address)."""
    made = generate_segwit_address("testnet4")
    (folder / "key").write_text(f"TESTNET4_WIF={made['private_key_wif']}\nTESTNET4_ADDRESS={made['address']}\n")
    fund(Bill("segwit", "testnet4", made["address"], "", "", b"", None, script_of(made["address"])), *amounts)
    return by_hand.funding_key(by_hand.read_settings(folder / "key")), made["address"]


class LaggingExplorer(NodeExplorer):
    """Of each address with coins, the second answer is an empty list. The first one goes to the
    script, which waits for the coins, so the page is the one that sees none."""

    def __init__(self):
        super().__init__(mines=True)
        self.answers = {}

    def answer(self, method, path, body=None):
        status, text = super().answer(method, path, body)
        if path.endswith("/utxo") and text != "[]":
            self.answers[path] = self.answers.get(path, 0) + 1
            if self.answers[path] == 2:
                return 200, "[]"
        return status, text


def test_script_for_real_testnet4_coins(meet):
    """A rehearsal of test_segwit_backup_bills_testnet4.py with the coins on the regtest node."""
    person = meet("testnet4")
    lines = []
    # The script's own class, so that the steps must work with it; only the answers are the node's.
    explorer = by_hand.LiveExplorer(relay=True)
    explorer.answer = LaggingExplorer().answer
    with tempfile.TemporaryDirectory() as folder:
        folder = pathlib.Path(folder)
        key, address = funding_coins(folder, 500_000)
        (folder / "bills").mkdir()
        with unittest.mock.patch.object(by_hand, "urlopen", side_effect=AssertionError("a real request")):
            good = by_hand.run(person.context.browser, person.base, explorer, key, address,
                               folder / "bills", say=lines.append)
        assert good, "\n".join(lines)
        kept = [p for p in (folder / "bills").rglob("*") if p.is_file()]
        assert all(p.stat().st_mode & 0o077 == 0 for p in kept), "others can read a saved key"
        assert sorted(p.suffix for p in kept) == [".json"] * 8 + [".png"] * 4, "other files were saved"
        secret = [json.loads(p.read_text())["bill_private_key_wif"] for p in kept if p.name == by_hand.BILL_KEY]
        silent = len(secret) == 4 and not any(key in line for key in secret for line in lines)
        assert silent, "the script shows a key"
    assert sum("items in the witness" in line for line in lines) == 4
    assert sum("asked again 1 time(s)" in line for line in lines) == 4, "setup: no page saw an empty address"
    assert 497_500 < sum(coins_at(script_of(address)).values()) < 499_500, "other costs than a tip and the fees"


class BrokenExplorer(NodeExplorer):
    """Takes the payment to the bills, and then no other transaction"""
    taken = 0

    def answer(self, method, path, body=None):
        if method == "POST":
            self.taken += 1
            if self.taken > 1:
                return 400, "not now"
        return super().answer(method, path, body)


def test_stopped_script_is_finished_later(meet):
    """All that is left of the first run are the files it saved. The coins go to another address."""
    person = meet("testnet4")
    lines = []
    back, script = destination("P2TR", "testnet4")
    with tempfile.TemporaryDirectory() as folder:
        folder = pathlib.Path(folder)
        key, _address = funding_coins(folder, 100_000)
        good = by_hand.run(person.context.browser, person.base, BrokenExplorer(mines=True), key, back, folder,
                           plan=[("second address", 2, "0"), ("file", 1, None)], say=lines.append)
        assert not good and coins_at(script) == {}, "setup: the run was not stopped"
        assert by_hand.finish(NodeExplorer(mines=True), folder, back, say=lines.append), "\n".join(lines)
        assert len(coins_at(script)) == 2 and sum(coins_at(script).values()) > 8_500, "not all coins came back"
        # Once more: nothing is left, and that is no error.
        assert by_hand.finish(NodeExplorer(mines=True), folder, back, say=lines.append)
        assert sum(line.endswith(": empty") for line in lines) == 2


TESTS = [value for name, value in list(globals().items()) if name.startswith("test_") and callable(value)]


# ============================================================
# Running
# ============================================================

class SharedNodeHandler(Handler):
    def do_POST(self):
        with NODE:
            super().do_POST()


def run_test(test, browser, bases):
    """None, or what went wrong. Never shows a key."""
    people = []

    def meet(network):
        explorer = None if network == "regtest" else NodeExplorer(network=network)
        people.append(Person(browser, network, bases[network], explorer))
        return people[-1]

    try:
        test(meet)
        bills = [bill for person in people for bill in person.bills]
        for person in people:
            person.assert_all_well()
            person.assert_never_sent(bills)
        return None
    except Exception as error:
        return explain(error, people)
    finally:
        for person in people:
            person.context.close()


def work(waiting, bases, results):
    with sync_playwright() as p:
        browser = p.chromium.launch()
        while True:
            try:
                test = waiting.get_nowait()
            except queue.Empty:
                break
            start = time.monotonic()
            results[test] = run_test(test, browser, bases), time.monotonic() - start
        browser.close()


def main():
    words = sys.argv[1:]
    tests = [t for t in TESTS if not words or any(w in t.__name__ for w in words)]
    results = {}
    app.subprocess = OwnNode()
    app._regtest_node = app.RegtestNode()
    web = None
    try:
        app._regtest_node.start()
        app.subprocess.check_running()
        web = Server(("127.0.0.1", 0), SharedNodeHandler)
        threading.Thread(target=web.serve_forever, daemon=True).start()
        with static_host() as (static_base, _served):
            bases = {"regtest": f"http://127.0.0.1:{web.server_port}", "testnet4": static_base,
                     "mainnet": static_base}
            waiting = queue.Queue()
            long = ("other_bills", "way", "script", "rest_")   # first, so that none of them runs alone at the end
            for test in sorted(tests, key=lambda t: not any(word in t.__name__ for word in long)):
                waiting.put(test)
            workers = [threading.Thread(target=work, args=(waiting, bases, results)) for _ in range(WORKERS)]
            for worker in workers:
                worker.start()
            for worker in workers:
                worker.join()
    finally:
        try:
            if web:
                web.shutdown()
                web.server_close()
        finally:
            app._regtest_node.stop()

    for test in tests:
        problem, seconds = results.get(test, ("it did not run", 0))
        print(f"{'FAIL' if problem else 'PASS'}  {test.__name__} ({seconds:.0f} s)"
              + (f"\n{problem}" if problem else ""))
    passed = sum(test in results and results[test][0] is None for test in tests)
    print(f"\n{passed}/{len(tests)} passed, {len(tests) - passed} failed")
    if len(TESTS) != EXPECTED_TESTS:
        print(f"ERROR: expected {EXPECTED_TESTS} tests, got {len(TESTS)}")
    return 0 if passed == len(tests) and len(TESTS) == EXPECTED_TESTS else 1


if __name__ == "__main__":
    sys.exit(main())
