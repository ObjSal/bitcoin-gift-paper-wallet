#!/usr/bin/env node
/**
 * Tests for the Node.js MCP server.
 *
 * Uses the MCP SDK client to connect to the server over stdio and exercise
 * all 9 tools: generate_segwit_wallet, generate_taproot_wallet,
 * check_balance, check_all_balances, sweep_wallet, recover_wallet,
 * list_generated_wallets, open_wallet_bill, open_wallet_app.
 *
 * Usage:
 *     node tests/test_mcp_server.js
 */

'use strict';

const fs   = require('fs');
const os   = require('os');
const path = require('path');

const SDK_ROOT = path.join(__dirname, '..', 'mcp', 'node_modules', '@modelcontextprotocol', 'sdk', 'dist', 'cjs');
const { Client }               = require(path.join(SDK_ROOT, 'client', 'index.js'));
const { StdioClientTransport } = require(path.join(SDK_ROOT, 'client', 'stdio.js'));

const PROJECT_ROOT = path.resolve(__dirname, '..');
const { createCanvas, loadImage } = require(
    path.join(PROJECT_ROOT, 'mcp', 'node_modules', '@napi-rs', 'canvas'));
const BitcoinCrypto = require(path.join(PROJECT_ROOT, 'js', 'bitcoin_crypto.js'));
const { LAYOUTS, DESIGNS } = require(path.join(PROJECT_ROOT, 'js', 'bill_generator.js'));
const jsQR = require(path.join(__dirname, 'vendor', 'jsQR.js'));
// MCP_BUNDLE_DIR: test an unpacked .mcpb instead. It saves bills in the home folder, so that gets an empty one.
const BUNDLE_DIR   = process.env.MCP_BUNDLE_DIR;
const SERVER_PATH  = BUNDLE_DIR ? path.resolve(BUNDLE_DIR, 'server', 'index.js')
    : path.join(PROJECT_ROOT, 'mcp', 'mcp_server.js');
if (BUNDLE_DIR) {
    process.env.HOME = process.env.USERPROFILE = fs.mkdtempSync(path.join(os.tmpdir(), 'mcpb-home-'));
}
const MOCK_MEMPOOL = path.join(__dirname, 'mocks', 'mock_mempool.js');

// Guards against tests silently not running. Update when adding or removing one.
const EXPECTED_TESTS = 42;

const MANIFEST_PATH = path.join(PROJECT_ROOT, 'mcp', 'manifest.json');
const MANIFEST_VERSION = JSON.parse(fs.readFileSync(MANIFEST_PATH, 'utf8')).version;

let passed = 0;
let failed = 0;

function pass(name) {
    passed++;
    console.log(`  PASS: ${name}`);
}

function fail(name, err) {
    failed++;
    console.log(`  FAIL: ${name} — ${err}`);
}

function assert(condition, msg) {
    if (!condition) throw new Error(msg);
}

function callToolJSON(client, name, args) {
    return client.callTool({ name, arguments: args || {} }).then(r => {
        assert(r.content && r.content.length > 0, 'Empty content');
        return JSON.parse(r.content[0].text);
    });
}

// The text of the QR code in a part of a bill, or null. Enlarged too: small codes are hard to read.
async function readBillCode(file, { x1: x, y1: y, x2, y2 }) {
    const w = x2 - x, h = y2 - y;
    const bill = await loadImage(file);
    for (const scale of [1, 2, 3]) {
        const ctx = createCanvas(w * scale, h * scale).getContext('2d');
        ctx.imageSmoothingEnabled = false;
        ctx.drawImage(bill, x, y, w, h, 0, 0, w * scale, h * scale);
        const found = jsQR(ctx.getImageData(0, 0, w * scale, h * scale).data, w * scale, h * scale);
        if (found) return found.data;
    }
    return null;
}

// The mainnet address that sweep.html shows for this key and type, or null if it is no key.
function addressOpenedBy(wif, type) {
    let key;
    try {
        key = BitcoinCrypto.wifToPrivateKey(wif).privateKey;
    } catch (_) { return null; }
    if (type === 'segwit') return BitcoinCrypto.deriveSegwitAddressFromPrivkey(key, 'mainnet').address;
    if (type === 'segwit_backup') return BitcoinCrypto.deriveSegwitBackupFromBillKey(key, 'mainnet').address;
    if (type === 'taproot') key = BitcoinCrypto.taprootTweakSeckey(key, null);
    return BitcoinCrypto.deriveTaprootAddressFromTweakedPrivkey(key, 'mainnet').address;
}

// ── Bill names ───────────────────────────────────────────────────────────────
// These servers name every bill after one second in 2001, so names must collide.

const BILLS_DIR   = BUNDLE_DIR ? path.join(os.homedir(), 'bitcoin-gift-wallet', 'generated-bills')
    : path.join(PROJECT_ROOT, 'generated-bills');
const FIXED_CLOCK = path.join(__dirname, 'mocks', 'fixed_clock.js');
const FIXED_TIME  = '2001-02-03T04-05-06';

const fixedTimeFiles = () => fs.readdirSync(BILLS_DIR).filter(f => f.includes(FIXED_TIME)).sort();
const removeFixedTimeFiles = () => fixedTimeFiles().forEach(f => fs.unlinkSync(path.join(BILLS_DIR, f)));
const billNames = (type, from, to) => Array.from({ length: to - from + 1 },
    (_, i) => `wallet_${type}_${FIXED_TIME}${from + i === 1 ? '' : `-${from + i}`}`);

async function withFixedClock(test, env = {}) {
    const client = new Client({ name: 'names-test', version: '1.0.0' });
    await client.connect(new StdioClientTransport({
        command: 'node',
        args: ['--require', MOCK_MEMPOOL, '--require', FIXED_CLOCK, SERVER_PATH],
        cwd: PROJECT_ROOT,
        env: { ...process.env, TEST_NOW: '2001-02-03T04:05:06.000Z', ...env },
    }));
    try { return await test(client); } finally { await client.close(); }
}

// Makes a bill and keeps the bytes of its two files as they are right after the call.
async function makeBill(client, type, options = {}) {
    const r = await callToolJSON(client,
        type === 'segwit' ? 'generate_segwit_wallet' : 'generate_taproot_wallet',
        { network: 'mainnet', ...(type !== 'segwit' && { backup_key: type === 'taproot_tweaked' }), ...options });
    return { r, type, png: fs.readFileSync(r.bill_image), json: fs.readFileSync(r.metadata_json) };
}

// The bills have exactly these names, each picture belongs to its JSON, and no file has changed.
async function checkBills(bills, names, design = 'genesis') {
    const made = bills.map(b => path.basename(b.r.bill_image, '.png')).sort();
    assert(JSON.stringify(made) === JSON.stringify([...names].sort()), `names: ${made.join(', ')}`);
    for (const { r, type, png, json } of bills) {
        const name = path.basename(r.bill_image, '.png');
        assert(r.metadata_json === r.bill_image.replace(/\.png$/, '.json'), `${name}: another name for the JSON`);
        assert(fs.readFileSync(r.bill_image).equals(png), `${name}: the picture was overwritten`);
        assert(fs.readFileSync(r.metadata_json).equals(json), `${name}: the JSON was overwritten`);
        const meta = JSON.parse(json);
        const address = await readBillCode(r.bill_image, LAYOUTS[design].addressQr);
        const link = await readBillCode(r.bill_image, LAYOUTS[design].privkeyQr);
        assert(meta.design === design, `${name}: the JSON names another design`);
        const key = new URLSearchParams((link || '').split('#')[1]).get('wif');
        assert(address && address === meta.address.toUpperCase(), `${name}: picture and JSON have other addresses`);
        // A message never shows the key.
        assert(key && key === meta.private_key_wif, `${name}: picture and JSON have other keys`);
        assert(addressOpenedBy(key, type) === meta.address, `${name}: the key opens another address`);
        assert(r.address === meta.address && r.private_key_wif === key, `${name}: the result is another wallet`);
    }
}

async function testBillNames() {
    if (fs.existsSync(BILLS_DIR)) removeFixedTimeFiles();

    // ── test_same_second ─────────────────────────────────────────────────
    try {
        await withFixedClock(async client => {
            const bills = [];
            for (const type of ['segwit', 'taproot', 'taproot_tweaked', 'segwit', 'taproot', 'segwit']) {
                bills.push(await makeBill(client, type));
            }
            const names = [...billNames('segwit', 1, 3), ...billNames('taproot', 1, 3)];
            await checkBills(bills, names);

            const { r } = bills[5];
            const file = path.basename(r.bill_image);
            const { wallets } = await callToolJSON(client, 'list_generated_wallets');
            const listed = wallets.filter(w => w.metadata_json.includes(FIXED_TIME));
            assert(listed.length === 6, `${listed.length} of 6 bills listed`);
            assert(listed.find(w => w.bill === file).address === r.address, 'Listed with another address');
            const balances = await callToolJSON(client, 'check_all_balances', { network: 'mainnet' });
            assert(balances.wallets.filter(w => w.file.includes(FIXED_TIME)).length === 6, 'A balance is missing');
            const opened = await client.callTool({ name: 'open_wallet_bill', arguments: { filename: file } });
            assert(opened.structuredContent.billFilename === file, 'Another bill opened');
            assert(opened.structuredContent.address === r.address, 'Opened with another address');
        });
        pass('bills of the same second get names of their own (6 bills)');
    } catch (e) { fail('bills of the same second', e.message); }
    removeFixedTimeFiles();

    // ── test_same_time ───────────────────────────────────────────────────
    try {
        await withFixedClock(a => withFixedClock(async b => {
            const bills = await Promise.all(Array.from({ length: 12 }, (_, i) =>
                makeBill(i % 2 ? a : b, i % 4 < 2 ? 'taproot' : 'taproot_tweaked')));
            await checkBills(bills, billNames('taproot', 1, 12));
        }));
        pass('bills made at the same time get names of their own (2 servers, 12 bills)');
    } catch (e) { fail('bills made at the same time', e.message); }
    removeFixedTimeFiles();

    // ── test_designs ─────────────────────────────────────────────────────
    try {
        await withFixedClock(async client => {
            const { tools } = await client.listTools();
            for (const name of ['generate_segwit_wallet', 'generate_taproot_wallet']) {
                const { design } = tools.find(t => t.name === name).inputSchema.properties;
                assert(design.enum.join() === 'genesis,cypherpunk,terminal' && design.default === 'genesis',
                    `${name} offers other designs`);
                for (const wrong of ['Genesis', 'toString', '', 5]) {
                    const error = await client.callTool({ name, arguments: { design: wrong } }).then(
                        r => { assert(r.isError, `${name} took an unknown design`); return r.content[0].text; }, e => e.message);
                    assert(error.includes('Unknown design') && error.includes('No wallet was made'), 'another error');
                }
            }
            assert(fixedTimeFiles().length === 0, 'an unknown design left a file');
            const looks = new Set();
            for (const { id, picture } of DESIGNS) {
                const bill = await makeBill(client, 'taproot_tweaked', { design: id });
                await checkBills([bill, await makeBill(client, 'segwit', { design: id })],
                    [...billNames('taproot', 1, 1), ...billNames('segwit', 1, 1)], id);
                // The figure is that of the picture.
                const pixels = async file => {
                    const ctx = createCanvas(300, 300).getContext('2d');
                    ctx.drawImage(await loadImage(file), 770, 200, 300, 300, 0, 0, 300, 300);
                    return Buffer.from(ctx.getImageData(0, 0, 300, 300).data);
                };
                const look = await pixels(bill.r.bill_image);
                assert(look.equals(await pixels(path.join(PROJECT_ROOT, picture))), `${id}: another picture`);
                looks.add(look.toString('latin1'));
                removeFixedTimeFiles();
            }
            assert(looks.size === 3, 'two designs look the same');
        });
        pass('each design is drawn, and an unknown one makes no wallet');
    } catch (e) { fail('designs', e.message); }
    removeFixedTimeFiles();

    // ── test_missing_picture ─────────────────────────────────────────────
    // A copy of the server that lacks one picture, and writes down each key that it makes.
    const copy = fs.mkdtempSync(path.join(os.tmpdir(), 'mcp-copy-'));
    try {
        const root = path.dirname(path.dirname(SERVER_PATH));
        const modules = [path.join(path.dirname(SERVER_PATH), 'node_modules'), path.join(root, 'node_modules')]
            .find(folder => fs.existsSync(folder));
        fs.symlinkSync(modules, path.join(copy, 'node_modules'), 'junction');
        for (const folder of ['js', path.join('assets', 'bills')]) {
            fs.cpSync(path.join(root, folder), path.join(copy, folder), { recursive: true });
        }
        fs.mkdirSync(path.join(copy, 'mcp'));
        const server = path.join(copy, 'mcp', 'mcp_server.js');
        fs.copyFileSync(SERVER_PATH, server);
        fs.copyFileSync(MANIFEST_PATH, path.join(copy, 'mcp', 'manifest.json'));
        fs.unlinkSync(path.join(copy, 'assets', 'bills', 'terminal.png'));
        const log = path.join(copy, 'keys');
        fs.writeFileSync(log, '');
        fs.appendFileSync(path.join(copy, 'js', 'bitcoin_crypto.js'), `
            for (const name of ['generateSegwitAddress', 'generateSegwitBackupAddress', 'generateTaprootAddress']) {
                const make = module.exports[name];
                module.exports[name] = (...args) => {
                    require('fs').appendFileSync(process.env.TEST_KEY_LOG, name + ' ');
                    return make(...args);
                };
            }`);
        const client = new Client({ name: 'picture-test', version: '1.0.0' });
        await client.connect(new StdioClientTransport({
            command: 'node', args: [server], cwd: copy, env: { ...process.env, TEST_KEY_LOG: log },
        }));
        try {
            const kinds = [['generate_segwit_wallet', false], ['generate_segwit_wallet', true],
                ['generate_taproot_wallet', false], ['generate_taproot_wallet', true]];
            const files = () => fs.readdirSync(path.join(copy, 'generated-bills'));
            for (const [name, backup_key] of kinds) {
                const error = await client.callTool({ name, arguments: { backup_key, design: 'terminal' } }).then(
                    r => { assert(r.isError, `${name}: no error`); return r.content[0].text; }, e => e.message);
                assert(error.includes('No wallet was made'), `${name}: another error`);
            }
            assert(fs.readFileSync(log, 'utf8') === '', 'a key was made without a picture');
            assert(files().length === 0, 'a file was made without a picture');
            // The log does see keys, and the other pictures still work.
            for (const [name, backup_key] of kinds) await callToolJSON(client, name, { backup_key });
            assert(fs.readFileSync(log, 'utf8').trim().split(' ').length === 4, 'not one key for each bill');
            assert(files().length === 8, 'not two files for each bill');
        } finally { await client.close(); }
        pass('a missing picture makes no key and no file');
    } catch (e) { fail('a missing picture', e.message); }
    fs.rmSync(copy, { recursive: true, force: true });

    // ── test_lone_files ──────────────────────────────────────────────────
    try {
        const [first, second, third] = billNames('segwit', 1, 3);
        fs.writeFileSync(path.join(BILLS_DIR, `${first}.json`), '{"lone": "json"}');
        fs.writeFileSync(path.join(BILLS_DIR, `${second}.png`), 'lone picture');
        await withFixedClock(async client => checkBills([await makeBill(client, 'segwit')], [third]));
        assert(fs.readFileSync(path.join(BILLS_DIR, `${first}.json`), 'utf8') === '{"lone": "json"}',
            'The lone JSON was changed');
        assert(fs.readFileSync(path.join(BILLS_DIR, `${second}.png`), 'utf8') === 'lone picture',
            'The lone picture was changed');
        assert(fixedTimeFiles().length === 4, `Files: ${fixedTimeFiles().join(', ')}`);
        pass('a lone JSON or a lone picture takes the name too');
    } catch (e) { fail('lone files', e.message); }
    removeFixedTimeFiles();

    // ── test_rivals ──────────────────────────────────────────────────────
    // Another file takes the name after any check and before the server's open.
    try {
        const [first, second, third] = billNames('segwit', 1, 3);
        const rivals = [`${first}.json`, `${second}.png`];
        for (const stuck of ['', '.json']) {
            await withFixedClock(async client => checkBills([await makeBill(client, 'segwit')], [third]),
                { TEST_RIVALS: rivals.join(','), TEST_STUCK: stuck });
            for (const file of rivals) {
                assert(fs.readFileSync(path.join(BILLS_DIR, file), 'utf8') === 'rival', `${file} was changed`);
            }
            // The JSON that claimed the second name is gone, unless it cannot be deleted.
            assert(fixedTimeFiles().length === (stuck ? 5 : 4), `Files: ${fixedTimeFiles().join(', ')}`);
            removeFixedTimeFiles();
        }
        pass('a file that appears just before the open is never overwritten');
    } catch (e) { fail('a file that appears just before the open', e.message); }
    removeFixedTimeFiles();

    // ── test_failed_json, test_failed_picture ────────────────────────────
    // What goes wrong, the error, whether the JSON stays, and the size of the
    // picture that stays (null: none).
    const failures = {
        'a failed JSON leaves no file': [
            ['json-write-fail', /ENOSPC/, false, null],
            ['json-write-fail', /ENOSPC/, false, 0, '.png'],
            ['json-sync-fail', /EIO/, false, null],
        ],
        'a failed picture or a crash never costs the key': [
            ['json-sync-crash', /closed/i, true, 0],
            ['picture-write-fail', /ENOSPC/, true, null],
            ['picture-write-fail', /ENOSPC/, true, 100, '.png'],
            ['picture-sync-fail', /EIO/, true, null],
            ['picture-write-crash', /closed/i, true, 100],
        ],
    };
    for (const [name, cases] of Object.entries(failures)) {
        try {
            const [first, second] = billNames('segwit', 1, 2);
            for (const [mode, expected, jsonStays, pictureSize, stuck = ''] of cases) {
                const error = await withFixedClock(
                    client => client.callTool({ name: 'generate_segwit_wallet', arguments: {} }).then(
                        r => { assert(r.isError, `${mode}: no error`); return r.content[0].text; }, e => e.message),
                    { TEST_DISK: mode, TEST_STUCK: stuck });
                assert(!/bc1|[KL][1-9A-HJ-NP-Za-km-z]{51}/.test(error), `${mode}: the error shows the wallet`);
                assert(expected.test(error), `${mode}: another error`);
                // The error names the JSON exactly when the server kept it. After a crash there is no answer.
                assert(error.includes(`${first}.json`) === (jsonStays && mode.endsWith('-fail')),
                    `${mode}: the error is wrong about the JSON`);
                const left = [jsonStays && `${first}.json`, pictureSize !== null && `${first}.png`].filter(Boolean);
                assert(fixedTimeFiles().join() === left.join(), `${mode}: left ${fixedTimeFiles().join(', ')}`);
                if (pictureSize !== null) {
                    const { size } = fs.statSync(path.join(BILLS_DIR, `${first}.png`));
                    assert(size === pictureSize, `${mode}: a picture of ${size} bytes`);
                }
                if (jsonStays) {
                    const json = fs.readFileSync(path.join(BILLS_DIR, `${first}.json`));
                    let meta = {};
                    try { meta = JSON.parse(json); } catch (_) { /* its message could show the key */ }
                    assert(meta.private_key_wif && addressOpenedBy(meta.private_key_wif, 'segwit') === meta.address,
                        `${mode}: no key in the JSON`);
                    await withFixedClock(async client => checkBills([await makeBill(client, 'segwit')], [second]));
                    assert(fs.readFileSync(path.join(BILLS_DIR, `${first}.json`)).equals(json),
                        `${mode}: the next bill changed the JSON`);
                }
                removeFixedTimeFiles();
            }
            pass(name);
        } catch (e) { fail(name, e.message); }
        removeFixedTimeFiles();
    }

    // ── test_damaged_picture ─────────────────────────────────────────────
    // A viewer that writes down what it is asked to open stands in for the real one.
    const viewerDir = fs.mkdtempSync(path.join(os.tmpdir(), 'mcp-viewer-'));
    try {
        const log = path.join(viewerDir, 'opened');
        fs.writeFileSync(log, '');
        for (const command of ['xdg-open', 'open']) {
            fs.writeFileSync(path.join(viewerDir, command), '#!/bin/sh\necho "$1" >> "$TEST_VIEWER_LOG"\n', { mode: 0o755 });
        }
        await withFixedClock(async client => {
            const { r, png, json } = await makeBill(client, 'segwit');
            const [picture, metadata] = [r.bill_image, r.metadata_json].map(f => path.basename(f));
            const open = () => client.callTool({ name: 'open_wallet_bill', arguments: { filename: picture } });
            const listed = async () => (await callToolJSON(client, 'list_generated_wallets')).wallets
                .find(w => w.metadata_json === metadata);
            const half = png.length >> 1;
            // The IHDR chunk is bytes 8 to 33: the width is at 16, the bit depth at 24.
            const withHeader = (at, ...bytes) => { const b = Buffer.from(png); b.set(bytes, at); return b; };
            // The damage, the picture, and whether the list, which looks only at the ends, sees it.
            for (const [damage, bytes, seen] of [
                ['empty', Buffer.alloc(0), true],
                ['100 bytes', png.subarray(0, 100), true],
                ['last byte missing', png.subarray(0, -1), true],
                ['second half never written', Buffer.concat([png.subarray(0, half), Buffer.alloc(png.length - half)]), true],
                ['no start', Buffer.concat([Buffer.alloc(8), png.subarray(8)]), true],
                ['a hole in the middle', Buffer.concat([png.subarray(0, half), Buffer.alloc(4096), png.subarray(half + 4096)]), false],
                ['only the two ends', Buffer.concat([png.subarray(0, 8), Buffer.alloc(4096), png.subarray(-12)]), false],
                ['width 0', withHeader(16, 0, 0, 0, 0), false],
                ['a huge width', withHeader(16, 0x7f, 0xff, 0xff, 0xff), false],
                ['another bit depth', withHeader(24, 16), false],
                ['no pixels, each checksum right', Buffer.concat([png.subarray(0, 33), png.subarray(-12)]), false],
            ]) {
                fs.writeFileSync(r.bill_image, bytes);
                const entry = await listed();
                assert(entry && entry.address === r.address && entry.type === r.type, `${damage}: not listed`);
                assert(entry.bill === (seen ? null : picture), `${damage}: the list is wrong about the picture`);
                for (const [kept, named] of [[json, true], ['', false], [null, false]]) {
                    if (kept === null) fs.unlinkSync(r.metadata_json);
                    else fs.writeFileSync(r.metadata_json, kept);
                    const { content, structuredContent } = await open().catch(
                        e => { throw new Error(`${damage}: the server gave no answer (${e.message})`); });
                    const { error } = JSON.parse(content[0].text);
                    assert(error && error.includes(picture) && !structuredContent, `${damage}: not refused`);
                    assert(error.includes(metadata) === named, `${damage}: the error is wrong about the JSON`);
                    assert(!error.includes(r.address) && !error.includes(r.private_key_wif), `${damage}: the error shows the wallet`);
                }
                fs.writeFileSync(r.metadata_json, json);
                assert((await listed()).address === r.address, `${damage}: the server does not answer afterwards`);
                assert(fs.readFileSync(r.bill_image).equals(bytes), `${damage}: the picture was changed`);
            }
            // The whole bill opens, so the viewer does work, and it got nothing else.
            fs.writeFileSync(r.bill_image, png);
            assert((await listed()).bill === picture, 'The whole bill is listed without its picture');
            assert((await open()).structuredContent.billImageBase64, 'The whole bill has no preview');
            const opened = () => fs.readFileSync(log, 'utf8');
            for (let i = 0; i < 100 && !opened().includes(picture); i++) await new Promise(next => setTimeout(next, 50));
            await new Promise(next => setTimeout(next, 300));
            assert(opened() === `${r.bill_image}\n`, `The viewer was started ${opened().split('\n').length - 1} times, not once`);
        }, { PATH: `${viewerDir}${path.delimiter}${process.env.PATH}`, TEST_VIEWER_LOG: log });
        pass('a damaged picture is never opened, and an empty or cut-off one is not listed');
    } catch (e) { fail('a damaged picture', e.message); }
    fs.rmSync(viewerDir, { recursive: true, force: true });
    removeFixedTimeFiles();
}

// ── SegWit bills with a separate backup key, and small amounts ───────────────

const toHex = BitcoinCrypto.bytesToHex;
const fromHex = BitcoinCrypto.hexToBytes;
const OTHER_KEY = '11'.repeat(32); // of nobody's bill

// A server with a stand-in for the network: put() gives an address coins, sent() lists the transactions,
// requests() lists what was asked since put(), and recommend() sets the answer about fees, as text.
async function withMempool(test) {
    const folder = fs.mkdtempSync(path.join(os.tmpdir(), 'mcp-mempool-'));
    const sentFile = path.join(folder, 'sent');
    const requestsFile = path.join(folder, 'requests');
    const lines = file => fs.existsSync(file) ? fs.readFileSync(file, 'utf8').trim().split('\n') : [];
    let made = 0;
    const net = {
        // Every other address is empty then, unless it is in a list of addresses that get the same.
        put(address, ...amounts) {
            const coins = amounts.map(value => (
                { txid: (++made).toString(16).padStart(64, '0'), vout: made % 3, value }));
            fs.writeFileSync(path.join(folder, 'coins.json'), JSON.stringify(
                Object.fromEntries([address].flat().map(a => [a, coins]))));
            fs.rmSync(sentFile, { force: true });
            fs.rmSync(requestsFile, { force: true });
            return coins.map(({ txid, vout, value }) => ({ txid, vout, value_sat: value }));
        },
        sent: () => lines(sentFile),
        requests: () => lines(requestsFile),
        recommend: answer => fs.writeFileSync(path.join(folder, 'fees'), answer),
    };
    net.put('none');
    const client = new Client({ name: 'payment-test', version: '1.0.0' });
    try {
        await client.connect(new StdioClientTransport({
            command: 'node',
            args: ['--require', MOCK_MEMPOOL, SERVER_PATH],
            cwd: PROJECT_ROOT,
            env: { ...process.env, TEST_MEMPOOL: folder },
        }));
        return await test(client, net);
    } finally {
        await client.close();
        fs.rmSync(folder, { recursive: true, force: true });
    }
}

// The outputs as [amount, script in hex] and the witness items of each input in hex.
function parseTx(hex) {
    const raw = Buffer.from(hex, 'hex');
    let at = 6; // version, marker and flag
    const take = n => { at += n; return raw.subarray(at - n, at); };
    const count = () => {
        const n = take(1)[0];
        assert(n < 0xfd, 'longer than this reader knows');
        return n;
    };
    const list = read => Array.from({ length: count() }, read);
    const inputs = list(() => { take(36); take(count()); take(4); });
    const outputs = list(() => [Number(take(8).readBigUInt64LE()), take(count()).toString('hex')]);
    const witnesses = inputs.map(() => list(() => take(count()).toString('hex')));
    assert(at + 4 === raw.length, 'the transaction does not end where it should');
    return { outputs, witnesses };
}

const scriptOf = address => toHex(BitcoinCrypto._addressToScriptpubkey(address));

// Every way to spend a bill. size: vB of the transaction without its outputs, as in the fee.
const WAYS = {
    segwit: { size: n => 11 + 69 * n, make: network => {
        const w = BitcoinCrypto.generateSegwitAddress(network);
        return { address: w.address, args: { wif: w.private_key_wif } };
    } },
    taproot_untweaked: { size: n => 11 + 58 * n, make: network => {
        const w = BitcoinCrypto.generateTaprootAddress(network);
        return { address: w.address, args: { wif: w.private_key_wif } };
    } },
    taproot_tweaked: { size: n => 11 + 58 * n, make: network => {
        const w = BitcoinCrypto.generateTaprootAddress(network, true);
        return { address: w.address, args: {
            wif: BitcoinCrypto.privateKeyToWif(fromHex(w.tweaked_private_key_hex), true, network) } };
    } },
    segwit_backup: { size: n => 10.5 + 78 * n, make: network => {
        const w = BitcoinCrypto.generateSegwitBackupAddress(network);
        return { address: w.address, args: { wif: w.private_key_wif }, w };
    } },
    'taproot_script_path, recovery': { size: n => 10.5 + 74.75 * n, make: network => {
        const w = BitcoinCrypto.generateTaprootAddress(network, true);
        return { address: w.address, args: {
            backup_wif: w.backup_private_key_wif, internal_pubkey_hex: w.internal_pubkey_hex } };
    } },
    'segwit_backup, recovery': { size: n => 10.5 + 78.25 * n, make: network => {
        const w = BitcoinCrypto.generateSegwitBackupAddress(network);
        return { address: w.address, args: {
            backup_wif: w.backup_private_key_wif, bill_public_key_hex: w.public_key_hex }, w };
    } },
};
const spend = (client, bill, args) => callToolJSON(client,
    bill.args.wif ? 'sweep_wallet' : 'recover_wallet', { ...bill.args, network: 'mainnet', ...args });

// Each kind of address.
const destinationsOn = network => [
    BitcoinCrypto.deriveSegwitAddressFromPrivkey(fromHex(OTHER_KEY), network).address,
    BitcoinCrypto.deriveTaprootAddressFromTweakedPrivkey(fromHex(OTHER_KEY), network).address,
    BitcoinCrypto.deriveSegwitBackupFromBillKey(fromHex(OTHER_KEY), network).address,
];
// The smallest amount to each kind of address, and the vB of an output to it.
const DESTINATIONS = destinationsOn('mainnet').map((address, i) => (
    { address, ...[{ limit: 294, vb: 31 }, { limit: 330, vb: 43 }, { limit: 330, vb: 43 }][i] }));
const TIP = { address: 'bc1qkmg7qek6vuuw6hqp9sm06krzcr7pwd5jhcr43f', limit: 294, vb: 31 };

async function testBackupKeyBills() {
    const files = [];
    const generate = async (client, args) => {
        const answer = await client.callTool({ name: 'generate_segwit_wallet', arguments: args });
        const r = JSON.parse(answer.content[0].text);
        files.push(r.bill_image, r.metadata_json);
        return { r, view: answer.structuredContent };
    };

    // ── test_generate_segwit_backup ──────────────────────────────────────
    try {
        await withMempool(async client => {
            for (const network of ['mainnet', 'testnet4', 'regtest']) {
                const { r, view } = await generate(client, { network, backup_key: true });
                const text = fs.readFileSync(r.metadata_json, 'utf8');
                const { generated_at, private_key_wif, public_key_hex, has_backup_key, design, ...rest } = JSON.parse(text);
                // No message shows a key.
                const key = BitcoinCrypto.segwitBackupKeyFromWif(private_key_wif, network);
                const bill = BitcoinCrypto.deriveSegwitBackupFromBillKey(key, network);
                assert(bill.address === r.address, `${network}: the key opens another address`);
                // What recover.html does with the whole file, as it is.
                const read = BitcoinCrypto.readSegwitBackupFile(JSON.parse(text));
                assert(read.address === r.address && read.network === network, `${network}: the site reads another bill`);
                assert(toHex(read.backupPrivkey) === toHex(bill.backupPrivkey), `${network}: another backup key`);
                // The same fields as the file of the site, and five more.
                assert(JSON.stringify(rest) === JSON.stringify(
                    BitcoinCrypto.buildSegwitBackupFile(bill.backupPrivkey, bill.billPubkey, network)),
                `${network}: not the fields of the site's file`);
                assert(generated_at && has_backup_key === true && public_key_hex === toHex(bill.billPubkey),
                    `${network}: a field is wrong`);
                assert(r.private_key_wif === private_key_wif && r.has_backup_key === true, `${network}: another result`);
                assert(/both keys/.test(r.note) && /whoever has it can take the coins/.test(r.note)
                    && /never give the backup key/.test(r.note), `${network}: the note does not warn`);
                assert(view.addressType === 'SegWit (backup key)' && view.address === r.address, `${network}: wrong viewer`);

                assert(await readBillCode(r.bill_image, LAYOUTS.genesis.addressQr) === r.address.toUpperCase(),
                    `${network}: the address code is not readable or has another text`);
                assert(await readBillCode(r.bill_image, LAYOUTS.genesis.privkeyQr) ===
                    'https://byteapps.com/bitcoin-gift-paper-wallet/sweep.html#' +
                    new URLSearchParams({ wif: private_key_wif, network, type: 'segwit_backup' }),
                `${network}: the private key code is not readable or has another text`);
            }
        });
        pass('generate_segwit_wallet (backup key): file, picture and viewer (3 networks)');
    } catch (e) { fail('generate_segwit_wallet (backup key)', e.message); }

    // ── test_segwit_backup_listed ────────────────────────────────────────
    try {
        await withMempool(async (client, net) => {
            const ordinary = (await generate(client, {})).r;
            const off = (await generate(client, { backup_key: false })).r;
            const { r } = await generate(client, { backup_key: true });
            // Without the option nothing is new.
            for (const plain of [ordinary, off]) {
                assert(Object.keys(plain).join() ===
                    'type,network,address,private_key_wif,public_key_hex,bill_image,metadata_json,note'
                    && plain.type === 'SegWit P2WPKH'
                    && plain.address === addressOpenedBy(plain.private_key_wif, 'segwit'), 'an ordinary bill changed');
            }
            net.put(r.address, 1000);
            const { wallets } = await callToolJSON(client, 'check_all_balances', { network: 'mainnet' });
            const counted = wallets.filter(w => w.address === r.address);
            assert(counted.length === 1 && counted[0].balance_sats === 1000, `counted ${counted.length} times`);
            assert(counted[0].type === 'SegWit (backup key)', 'wrong type in the balances');
            const list = (await callToolJSON(client, 'list_generated_wallets')).wallets;
            const listed = list.filter(w => w.address === r.address);
            assert(listed.length === 1 && listed[0].type === 'SegWit (backup key)' && listed[0].has_backup_key === true
                && listed[0].bill === path.basename(r.bill_image), 'wrong in the list');
            assert(list.find(w => w.address === ordinary.address).has_backup_key === false, 'ordinary bill wrong in the list');
            for (const [bill, type] of [[r, 'SegWit (backup key)'], [ordinary, 'SegWit P2WPKH']]) {
                const { structuredContent: view } = await client.callTool({
                    name: 'open_wallet_bill', arguments: { filename: path.basename(bill.bill_image) } });
                assert(view.addressType === type && view.address === bill.address, `opened as ${view.addressType}`);
            }
        });
        pass('a bill with a backup key is listed, counted once and opened; ordinary bills are as before');
    } catch (e) { fail('a bill with a backup key in the lists', e.message); }

    for (const f of files) fs.rmSync(f, { force: true });

    // ── test_sweep_segwit_backup, test_recover_segwit_backup ─────────────
    for (const way of ['segwit_backup', 'segwit_backup, recovery']) {
        const isRecovery = way.endsWith('recovery');
        try {
            await withMempool(async (client, net) => {
                for (const amounts of [[100000], [40000, 50000, 60000]]) {
                    for (const { address: destination, vb } of DESTINATIONS) {
                        for (const [rate, tip] of [[2, 0], [undefined, 1000]]) { // undefined: the recommended 3
                            const bill = WAYS[way].make('mainnet');
                            const coins = net.put(bill.address, ...amounts);
                            const r = await spend(client, bill, { destination, fee_rate: rate, tip_sats: tip });
                            const total = amounts.reduce((a, b) => a + b);
                            const fee = Math.ceil(WAYS[way].size(coins.length) + vb + (tip && TIP.vb)) * (rate || 3);
                            assert(r.status === 'broadcast' && r.address_type === 'segwit_backup'
                                && r.from_address === bill.address && r.tip_note === undefined, 'not sent');
                            assert(r.fee_sats === fee && r.tip_sats === tip && r.amount_sats === total - fee - tip,
                                `fee ${r.fee_sats}, expected ${fee}`);

                            // RFC 6979: the same key and coins give the same bytes, so this shows which key signed.
                            const key = fromHex(isRecovery ? bill.w.backup_private_key_hex : bill.w.private_key_hex);
                            const expected = BitcoinCrypto.buildSignedSegwitBackupSweepTx(key,
                                fromHex(bill.w.public_key_hex), fromHex(bill.w.backup_public_key_hex), coins,
                                destination, total - fee - tip, tip ? [{ address: TIP.address, value: tip }] : []);
                            assert(net.sent().length === 1 && net.sent()[0] === expected, 'another transaction');
                            const { outputs, witnesses } = parseTx(net.sent()[0]);
                            assert(outputs.length === (tip ? 2 : 1) && outputs[0][0] === r.amount_sats
                                && outputs[0][1] === scriptOf(destination), 'other outputs');
                            assert(witnesses.length === amounts.length && witnesses.every(items =>
                                items.length === (isRecovery ? 3 : 2) && items.at(-1) === bill.w.script_hex
                                && (!isRecovery || items[1] === '')), 'the witness shows another key');
                        }
                    }
                }
            });
            pass(`${isRecovery ? 'recover_wallet' : 'sweep_wallet'} (SegWit backup key): 12 payments, witness included`);
        } catch (e) { fail(way, e.message); }
    }

    // ── test_sweep_candidates ────────────────────────────────────────────
    try {
        await withMempool(async (client, net) => {
            const key = BitcoinCrypto.generatePrivateKey();
            const cases = [
                ['its own network', true, 'mainnet', 'mainnet', true],
                ['testnet4', true, 'testnet4', 'testnet4', true],
                ['another network', true, 'testnet4', 'mainnet', false],
                ['uncompressed', false, 'mainnet', 'mainnet', false],
            ];
            for (const [label, compressed, keyNetwork, network, known] of cases) {
                const destination = destinationsOn(network)[0];
                const bill = { args: { wif: BitcoinCrypto.privateKeyToWif(key, compressed, keyNetwork) } };
                const backup = BitcoinCrypto.deriveSegwitBackupFromBillKey(key, network).address;
                const segwit = BitcoinCrypto.deriveSegwitAddressFromPrivkey(key, network).address;
                net.put('none');
                const none = await spend(client, bill, { network, destination });
                assert(none.error === 'No funds found', `${label}: no error`);
                assert(Object.keys(none.checked_addresses).join() ===
                    `segwit,taproot_tweaked,taproot_untweaked${known ? ',segwit_backup' : ''}`, `${label}: other addresses`);
                assert(none.checked_addresses.segwit === segwit
                    && none.checked_addresses.segwit_backup === (known ? backup : undefined), `${label}: wrong address`);
                if (!known) {
                    net.put(backup, 100000);
                    assert((await spend(client, bill, { network, destination })).error === 'No funds found'
                        && net.sent().length === 0, `${label}: swept with a key that cannot belong to the bill`);
                }
                // The other types behave as before.
                net.put(segwit, 100000);
                const r = await spend(client, bill, { network, destination, fee_rate: 1, tip_sats: 0 });
                assert(r.address_type === 'segwit' && r.amount_sats === 100000 - 111
                    && net.sent().length === 1, `${label}: the ordinary bill is not swept`);
                if (known) {
                    // All four addresses have coins, then one less each time.
                    const order = ['segwit', 'taproot_tweaked', 'taproot_untweaked', 'segwit_backup'];
                    for (let i = 0; i < order.length; i++) {
                        net.put(order.slice(i).map(type => none.checked_addresses[type]), 100000);
                        const { address_type } = await spend(client, bill, { network, destination, fee_rate: 1 });
                        assert(address_type === order[i], `${label}: ${address_type} before ${order[i]}`);
                    }
                }
            }
        });
        pass('sweep_wallet: the backup-key address is the last one tried, and left out for a key that cannot fit');
    } catch (e) { fail('sweep_wallet: addresses tried', e.message); }

    // ── test_recover_refusals ────────────────────────────────────────────
    try {
        await withMempool(async (client, net) => {
            const { address, w } = WAYS['segwit_backup, recovery'].make('mainnet');
            net.put(address, 100000);
            const wif = (hex, compressed, network) => BitcoinCrypto.privateKeyToWif(fromHex(hex), compressed, network);
            const good = { backup_wif: w.backup_private_key_wif, bill_public_key_hex: w.public_key_hex };
            const internal = w.public_key_hex.slice(2);
            const cases = [
                ['both', { ...good, internal_pubkey_hex: internal }, /exactly one/],
                ['neither', { backup_wif: good.backup_wif }, /exactly one/],
                ['both empty', { ...good, bill_public_key_hex: '', internal_pubkey_hex: '' }, /exactly one/],
                ['short', { ...good, bill_public_key_hex: internal }, /66 hex/],
                ['a key', { ...good, bill_public_key_hex: w.private_key_wif }, /66 hex/],
                ['a key as the internal one', { backup_wif: good.backup_wif, internal_pubkey_hex: w.private_key_hex + '00' }, /64 hex/],
                ['a WIF as the internal one', { backup_wif: good.backup_wif, internal_pubkey_hex: w.private_key_wif }, /64 hex/],
                ['not on the curve', { ...good, bill_public_key_hex: `02${'00'.repeat(31)}05` }, /public key/],
                ['another network', { ...good, backup_wif: wif(w.backup_private_key_hex, true, 'testnet4') }, /test network/],
                ['uncompressed', { ...good, backup_wif: wif(w.backup_private_key_hex, false, 'mainnet') }, /cannot belong/],
                ["the bill's key", { ...good, backup_wif: w.private_key_wif }, /the same as the key of the bill/],
                ['a swapped destination', { ...good, destination: w.private_key_wif }, /not a valid address/],
            ];
            for (const [label, args, expected] of cases) {
                const error = await client.callTool({ name: 'recover_wallet',
                    arguments: { destination: DESTINATIONS[0].address, fee_rate: 1, ...args } })
                    .then(r => r.isError ? r.content[0].text : JSON.parse(r.content[0].text).error, e => e.message);
                for (const secret of [w.private_key_hex, w.backup_private_key_hex]) {
                    assert(![secret, wif(secret, true, 'mainnet'), wif(secret, false, 'mainnet'), wif(secret, true, 'testnet4')]
                        .some(text => String(error).includes(text)), `${label}: the error shows a key`);
                }
                assert(expected.test(error), `${label}: no error, or another one`);
                assert(net.sent().length === 0, `${label}: sent`);
            }
            // The same call without a mistake works.
            const r = await callToolJSON(client, 'recover_wallet',
                { ...good, destination: DESTINATIONS[0].address, fee_rate: 1 });
            assert(r.status === 'broadcast' && net.sent().length === 1, 'the right call was refused');
        });
        pass('recover_wallet: wrong keys are refused, and no error shows one (12 cases)');
    } catch (e) { fail('recover_wallet: wrong keys', e.message); }
}

async function testPayments() {
    // ── test_small_tip ───────────────────────────────────────────────────
    try {
        await withMempool(async (client, net) => {
            const { address: destination, vb } = DESTINATIONS[0];
            for (const [way, { size, make }] of Object.entries(WAYS)) {
                // [the tip asked for, the tip paid, whether the answer says that it was left out]
                for (const [asked, tip, leftOut] of [
                    [{ tip_sats: 294 }, 294, false],
                    [{ tip_sats: 294.9 }, 294, false],
                    [{ tip_sats: 293 }, 0, true],
                    [{ tip_sats: 0 }, 0, false],
                    [{ tip_sats: -5000 }, 0, true],
                    [{ tip_sats: 'Infinity' }, 0, true], // JSON has no number for it
                    [{ tip_sats: 'all' }, 0, true],
                    [{}, 396, false], // 0.99 % of 40,000
                    [{ tip_percent: 0.735 }, 294, false],
                    [{ tip_percent: 0.734 }, 0, true],
                    [{ tip_percent: 0 }, 0, false],
                    [{ tip_percent: -50 }, 0, true],
                    [{ tip_percent: 'Infinity' }, 0, true],
                    [{ tip_percent: 'some' }, 0, true],
                ]) {
                    const label = `${way}, ${JSON.stringify(asked)}`;
                    const bill = make('mainnet');
                    net.put(bill.address, 15000, 25000);
                    const r = await spend(client, bill, { destination, fee_rate: 2, ...asked });
                    const fee = Math.ceil(size(2) + vb + (tip && TIP.vb)) * 2;
                    assert(r.status === 'broadcast', `${label}: ${r.error}`);
                    assert(r.tip_sats === tip && r.fee_sats === fee && r.amount_sats === 40000 - tip - fee,
                        `${label}: tip ${r.tip_sats}, fee ${r.fee_sats}`);
                    assert(leftOut ? /left out.* 294 sats/.test(r.tip_note) : r.tip_note === undefined,
                        `${label}: the answer is wrong about the tip`);
                    assert(r.tip_address === (tip ? TIP.address : undefined), `${label}: another tip address`);
                    assert(JSON.stringify(parseTx(net.sent()[0]).outputs) === JSON.stringify([
                        [40000 - tip - fee, scriptOf(destination)], ...(tip ? [[tip, scriptOf(TIP.address)]] : [])]),
                    `${label}: other outputs`);
                }
            }
        });
        pass('a tip too small to pay is left out, and its sats go to the destination (6 ways)');
    } catch (e) { fail('a tip too small to pay', e.message); }

    // ── test_small_rest ──────────────────────────────────────────────────
    try {
        await withMempool(async (client, net) => {
            for (const [way, { size, make }] of Object.entries(WAYS)) {
                for (const { address: destination, limit, vb } of DESTINATIONS) {
                    const fee = tip => Math.ceil(size(1) + vb + (tip && TIP.vb)) * 2;
                    // [the tip, what is left, whether a lower tip helps]
                    for (const [tip, left, helps] of [
                        [0, limit], [0, limit - 1, false], [0, 0, false], [0, -40, false],
                        [500, limit], [500, limit - 1, true], [500, 0, true], [500, -40, true],
                        // Without the tip and its output exactly the limit is left, and one less.
                        [500, limit - 500 - 2 * TIP.vb, true], [500, limit - 500 - 2 * TIP.vb - 1, false],
                    ]) {
                        const label = `${way}, tip ${tip}, ${left} left, limit ${limit}`;
                        const bill = make('mainnet');
                        const total = left + fee(tip) + tip;
                        net.put(bill.address, total);
                        const r = await spend(client, bill, { destination, fee_rate: 2, tip_sats: tip });
                        if (helps === undefined) {
                            assert(r.status === 'broadcast' && r.amount_sats === left, `${label}: ${r.error}`);
                            assert(net.sent().length === 1 && parseTx(net.sent()[0]).outputs[0][0] === left,
                                `${label}: another amount`);
                            continue;
                        }
                        assert(r.error && !r.status && net.sent().length === 0, `${label}: sent`);
                        assert(r.balance_sats === total && r.estimated_fee_sats === fee(tip) && r.tip_sats === tip
                            && r.left_sats === left && r.smallest_sats === limit && r.lower_tip_helps === helps,
                        `${label}: wrong in the error`);
                        assert(r.note.includes(` ${left} sats are left`) && r.note.includes(` is ${limit} sats`)
                            && r.note.includes('Lower the tip.') === helps, `${label}: wrong text`);
                    }
                }
            }
        });
        pass('a rest too small to send is an error and nothing is broadcast (6 ways, 3 kinds of address)');
    } catch (e) { fail('a rest too small to send', e.message); }

    // The text of an error, which shows neither the bill's keys nor the destination.
    const errorOf = async (client, bill, args, label) => {
        const text = await spend(client, bill, args).then(r => r.error ? JSON.stringify(r) : '', e => e.message);
        assert(text, `${label}: no error`);
        const { wif, backup_wif } = bill.args;
        const key = BitcoinCrypto.wifToPrivateKey(wif || backup_wif).privateKey;
        const hidden = [wif || backup_wif, toHex(key), ...(args.destination ? [String(args.destination)] : [])];
        assert(!hidden.some(s => text.toLowerCase().includes(s.toLowerCase())), `${label}: the error shows a key or the destination`);
        return text;
    };
    const PREFIXES = { mainnet: 'bc1', testnet4: 'tb1', regtest: 'bcrt1' };

    // ── test_destination_network ─────────────────────────────────────────
    try {
        await withMempool(async (client, net) => {
            for (const [way, { make }] of Object.entries(WAYS)) {
                for (const network of Object.keys(PREFIXES)) {
                    const bill = make(network);
                    const refused = async (destination, expected, label) => {
                        net.put(bill.address, 100000);
                        const text = await errorOf(client, bill, { network, destination, fee_rate: 1 }, label);
                        assert(expected.every(part => text.includes(part)), `${label}: another error`);
                        assert(net.requests().length === 0 && net.sent().length === 0, `${label}: something was requested`);
                    };
                    for (const other of Object.keys(PREFIXES).filter(n => n !== network)) {
                        for (const address of destinationsOn(other)) {
                            for (const destination of [address, address.toUpperCase()]) {
                                await refused(destination, [network, `"${PREFIXES[network]}...`, other, `"${PREFIXES[other]}...`],
                                    `${way}, ${network} to ${other}`);
                            }
                        }
                    }
                    const program = Array.from(BitcoinCrypto.bech32Decode(DESTINATIONS[0].address).witprog);
                    await refused(BitcoinCrypto.bech32Encode('ltc', 0, program, 'bech32'),
                        ['unknown network', network, `"${PREFIXES[network]}...`], `${way}, ${network} to another coin`);
                    for (const [label, destination] of [['a key', bill.args.wif || bill.args.backup_wif], ['nothing', undefined],
                        ['a number', 5], ['a wrong checksum', `${destinationsOn(network)[0].slice(0, -1)}b`]]) {
                        await refused(destination, ['not a valid address'], `${way}, ${network}, ${label}`);
                    }
                    // The right network works, in capitals too.
                    const right = destinationsOn(network);
                    for (const destination of [...right, right[0].toUpperCase()]) {
                        net.put(bill.address, 100000);
                        const r = await spend(client, bill, { network, destination, fee_rate: 1, tip_sats: 0 });
                        assert(r.status === 'broadcast' && net.sent().length === 1
                            && parseTx(net.sent()[0]).outputs[0][1] === scriptOf(destination), `${way}, ${network}: not sent`);
                    }
                }
            }
        });
        pass('a destination of another network is refused before any request (6 ways, 3 networks)');
    } catch (e) { fail('a destination of another network', e.message); }

    // ── test_fee_limit ───────────────────────────────────────────────────
    const destination = DESTINATIONS[0].address;
    try {
        await withMempool(async (client, net) => {
            for (const [way, { size, make }] of Object.entries(WAYS)) {
                const bill = make('mainnet');
                const fee = rate => Math.ceil(Math.ceil(size(1) + DESTINATIONS[0].vb) * rate);
                const sends = async (rate, args) => {
                    net.put(bill.address, 1000000);
                    const r = await spend(client, bill, { destination, tip_sats: 0, ...args });
                    assert(r.status === 'broadcast' && r.fee_rate_sat_vb === rate && r.fee_sats === fee(rate)
                        && parseTx(net.sent()[0]).outputs[0][0] === 1000000 - fee(rate), `${way}, ${rate}: ${r.error}`);
                };
                for (const rate of [0.5, 200]) {
                    net.recommend(JSON.stringify({ halfHourFee: rate }));
                    await sends(rate, {});
                    await sends(rate, { fee_rate: null });
                }
                for (const rate of [200.01, 201, 100000]) {
                    net.recommend(JSON.stringify({ halfHourFee: rate }));
                    net.put(bill.address, 1000000);
                    const r = JSON.parse(await errorOf(client, bill, { destination, tip_sats: 0 }, `${way}, ${rate}`));
                    assert(!r.status && net.sent().length === 0, `${way}, ${rate}: sent`);
                    assert(r.recommended_fee_rate === rate && r.fee_rate_limit === 200 && r.estimated_fee_sats === fee(rate),
                        `${way}, ${rate}: wrong in the answer`);
                    assert(r.note.includes(` ${rate} sat/vB`) && r.note.includes(' 200 sat/vB') && r.note.includes(` ${fee(rate)} of `)
                        && /Ask the user.*call again with fee_rate/.test(r.note), `${way}, ${rate}: wrong text`);
                }
                // A given rate has no limit, and the recommended one is not asked for.
                for (const rate of [200.01, 1000]) {
                    await sends(rate, { fee_rate: rate });
                    assert(!net.requests().some(r => r.includes('/fees/')), `${way}: asked for the recommended rate`);
                }
            }
        });
        pass('a recommended fee rate above 200 sat/vB is not used, a given one is (6 ways)');
    } catch (e) { fail('a high fee rate', e.message); }

    // ── test_bad_recommended_fee ─────────────────────────────────────────
    try {
        await withMempool(async (client, net) => {
            for (const [way, { make }] of Object.entries(WAYS)) {
                const bill = make('mainnet');
                for (const answer of ['', 'no JSON', 'null', '[]', '{}', '{"fastestFee":5,"hourFee":1}',
                    ...['null', '0', '-1', '-0.5', '"3"', '"NaN"', 'NaN', '1e999', '-1e999', 'true', '[3]', '{}']
                        .map(rate => `{"halfHourFee":${rate}}`)]) {
                    net.recommend(answer);
                    net.put(bill.address, 100000);
                    const text = await errorOf(client, bill, { destination }, `${way}, ${answer}`);
                    assert(/call again with fee_rate/.test(text), `${way}, ${answer}: another error`);
                    assert(net.sent().length === 0, `${way}, ${answer}: sent`);
                }
                assert((await spend(client, bill, { destination, fee_rate: 2 })).status === 'broadcast',
                    `${way}: a given rate does not help`);
            }
        });
        pass('without a usable recommended fee rate nothing is sent, and the error asks for one (6 ways)');
    } catch (e) { fail('a recommended fee rate that is not usable', e.message); }

    // ── test_bad_given_fee ───────────────────────────────────────────────
    try {
        await withMempool(async (client, net) => {
            for (const [way, { make }] of Object.entries(WAYS)) {
                const bill = make('mainnet');
                // JSON.stringify makes null of Infinity, so that one is written as a number too large.
                for (const rate of [0, -1, -0.5, '3', '', 'NaN', 'high', true, false, [3], {}, JSON.rawJSON('1e999'),
                    bill.args.wif || bill.args.backup_wif]) {
                    net.put(bill.address, 100000);
                    const label = `${way}, ${typeof rate}`;
                    const text = await errorOf(client, bill, { destination, fee_rate: rate }, label);
                    assert(/fee_rate must be a number above 0/.test(text), `${label}: another error`);
                    assert(net.requests().length === 0 && net.sent().length === 0, `${label}: something was requested`);
                }
            }
        });
        pass('a given fee rate that is not a number above 0 is refused before any request (6 ways)');
    } catch (e) { fail('a given fee rate that is not usable', e.message); }
}

async function main() {
    console.log('============================================================');
    console.log('Testing Node.js MCP server');
    console.log('============================================================');

    const transport = new StdioClientTransport({
        command: 'node',
        args: ['--require', MOCK_MEMPOOL, SERVER_PATH],
        cwd: PROJECT_ROOT,
    });
    const client = new Client({ name: 'test', version: '1.0.0' });
    await client.connect(transport);

    // Track generated files for cleanup
    const generatedFiles = [];

    // ── test_initialize_version_repo ─────────────────────────────────────
    try {
        const info = client.getServerVersion();
        assert(info && info.version === MANIFEST_VERSION,
            `Expected server version ${MANIFEST_VERSION}, got ${info && info.version}`);
        assert(info.name === 'bitcoin-gift-wallet', `Bad server name: ${info.name}`);
        // Bill Viewer HTML embeds the same package version
        const resources = await client.listResources();
        const billViewer = (resources.resources || []).find(r =>
            r.uri === 'ui://bitcoin-gift-wallet/bill-viewer.html');
        assert(billViewer, 'Missing Bill Viewer resource');
        const read = await client.readResource({ uri: billViewer.uri });
        const html = read.contents[0].text;
        assert(html.includes(`version: "${MANIFEST_VERSION}"`),
            `Bill Viewer HTML missing version ${MANIFEST_VERSION}`);
        assert(!html.includes('version: "1.0.0"') || MANIFEST_VERSION === '1.0.0',
            'Bill Viewer HTML still hardcodes 1.0.0');
        pass(`initialize version matches manifest (${MANIFEST_VERSION}, repo layout)`);
    } catch (e) { fail('initialize version (repo)', e.message); }

    // ── test_list_tools ──────────────────────────────────────────────────
    try {
        const { tools } = await client.listTools();
        const names = new Set(tools.map(t => t.name));
        const expected = ['generate_segwit_wallet', 'generate_taproot_wallet',
                          'check_balance', 'check_all_balances',
                          'sweep_wallet', 'recover_wallet',
                          'open_wallet_app', 'list_generated_wallets', 'open_wallet_bill'];
        for (const e of expected) {
            assert(names.has(e), `Missing tool: ${e}`);
        }
        assert(names.size === expected.length, `Expected ${expected.length} tools, got ${names.size}`);
        pass(`list_tools returns all ${expected.length} tools`);
    } catch (e) { fail('list_tools', e.message); }

    // ── test_generate_segwit_mainnet ─────────────────────────────────────
    let segwitBill = null;
    let segwitAddress = null;
    try {
        const r = await callToolJSON(client, 'generate_segwit_wallet', {
            network: 'mainnet', open_preview: false,
        });
        assert(r.type === 'SegWit P2WPKH', `Wrong type: ${r.type}`);
        assert(r.address.startsWith('bc1q'), `Bad address: ${r.address}`);
        assert(r.private_key_wif.startsWith('K') || r.private_key_wif.startsWith('L'),
               `Bad WIF prefix: ${r.private_key_wif[0]}`);
        assert(fs.existsSync(r.bill_image), `Bill not found: ${r.bill_image}`);
        const magic = fs.readFileSync(r.bill_image).slice(0, 4);
        assert(magic[0] === 0x89 && magic[1] === 0x50, 'Not a valid PNG');
        // Verify metadata JSON is always saved
        assert(r.metadata_json && fs.existsSync(r.metadata_json), 'Metadata JSON not found');
        const meta = JSON.parse(fs.readFileSync(r.metadata_json, 'utf8'));
        assert(meta.address === r.address, 'Metadata address mismatch');
        assert(meta.network === 'mainnet', 'Metadata network mismatch');
        segwitBill = r.bill_image;
        segwitAddress = r.address;
        generatedFiles.push(r.bill_image, r.metadata_json);
        pass('generate_segwit_wallet (mainnet + metadata JSON)');
    } catch (e) { fail('generate_segwit_wallet (mainnet)', e.message); }

    // ── test_generate_segwit_testnet4 ────────────────────────────────────
    try {
        const r = await callToolJSON(client, 'generate_segwit_wallet', {
            network: 'testnet4', open_preview: false,
        });
        assert(r.address.startsWith('tb1q'), `Bad address: ${r.address}`);
        assert(r.private_key_wif.startsWith('c'), `Bad WIF: ${r.private_key_wif[0]}`);
        assert(fs.existsSync(r.bill_image), 'Bill not found');
        assert(r.metadata_json && fs.existsSync(r.metadata_json), 'Metadata JSON not found');
        generatedFiles.push(r.bill_image, r.metadata_json);
        pass('generate_segwit_wallet (testnet4)');
    } catch (e) { fail('generate_segwit_wallet (testnet4)', e.message); }

    // ── test_generate_taproot_no_backup ──────────────────────────────────
    try {
        const r = await callToolJSON(client, 'generate_taproot_wallet', {
            network: 'mainnet', backup_key: false, open_preview: false,
        });
        assert(r.type === 'Taproot P2TR', `Wrong type: ${r.type}`);
        assert(r.address.startsWith('bc1p'), `Bad address: ${r.address}`);
        assert(r.has_backup_key === false, 'Should not have backup key');
        assert(!r.backup_private_key_wif, 'Should not have backup WIF');
        assert(fs.existsSync(r.bill_image), 'Bill not found');
        assert(r.metadata_json && fs.existsSync(r.metadata_json), 'Metadata JSON not found');
        generatedFiles.push(r.bill_image, r.metadata_json);
        pass('generate_taproot_wallet (no backup + metadata JSON)');
    } catch (e) { fail('generate_taproot_wallet (no backup)', e.message); }

    // ── test_generate_taproot_with_backup ────────────────────────────────
    try {
        const r = await callToolJSON(client, 'generate_taproot_wallet', {
            network: 'mainnet', backup_key: true, open_preview: false,
        });
        assert(r.address.startsWith('bc1p'), `Bad address: ${r.address}`);
        assert(r.has_backup_key === true, 'Should have backup key');
        assert(r.backup_private_key_wif, 'Missing backup WIF');
        assert(r.backup_private_key_wif.startsWith('K') || r.backup_private_key_wif.startsWith('L'),
               `Bad backup WIF prefix: ${r.backup_private_key_wif[0]}`);
        assert(r.script_tree_hash, 'Missing script_tree_hash');
        assert(fs.existsSync(r.bill_image), 'Bill not found');
        assert(r.metadata_json && fs.existsSync(r.metadata_json), 'Metadata JSON not found');
        // Validate metadata JSON content
        const meta = JSON.parse(fs.readFileSync(r.metadata_json, 'utf8'));
        assert(meta.backup_private_key_wif === r.backup_private_key_wif, 'Metadata backup WIF mismatch');
        assert(meta.internal_pubkey_hex, 'Metadata missing internal_pubkey_hex');
        generatedFiles.push(r.bill_image, r.metadata_json);
        pass('generate_taproot_wallet (with backup)');
    } catch (e) { fail('generate_taproot_wallet (with backup)', e.message); }

    // ── test_generate_taproot_testnet4 ───────────────────────────────────
    try {
        const r = await callToolJSON(client, 'generate_taproot_wallet', {
            network: 'testnet4', open_preview: false,
        });
        assert(r.address.startsWith('tb1p'), `Bad address: ${r.address}`);
        assert(fs.existsSync(r.bill_image), 'Bill not found');
        generatedFiles.push(r.bill_image, r.metadata_json);
        pass('generate_taproot_wallet (testnet4)');
    } catch (e) { fail('generate_taproot_wallet (testnet4)', e.message); }

    // ── test_default_parameters ──────────────────────────────────────────
    try {
        const r = await callToolJSON(client, 'generate_segwit_wallet', {});
        assert(r.address.startsWith('bc1q'), `Default should be mainnet: ${r.address}`);
        assert(fs.existsSync(r.bill_image), 'Bill not found');
        generatedFiles.push(r.bill_image, r.metadata_json);
        pass('default parameters (empty args → mainnet segwit)');
    } catch (e) { fail('default parameters', e.message); }

    // ── test_check_balance ───────────────────────────────────────────────
    if (segwitAddress) {
        try {
            const r = await callToolJSON(client, 'check_balance', {
                address: segwitAddress, network: 'mainnet',
            });
            assert(r.address === segwitAddress, 'Address mismatch');
            assert(r.network === 'mainnet', 'Network mismatch');
            assert(typeof r.balance_btc === 'number', 'Missing balance_btc');
            assert(typeof r.balance_sats === 'number', 'Missing balance_sats');
            assert(typeof r.utxo_count === 'number', 'Missing utxo_count');
            assert(Array.isArray(r.utxos), 'utxos should be array');
            // Fresh wallet should have 0 balance
            assert(r.balance_sats === 0, `Fresh wallet should have 0 balance, got ${r.balance_sats}`);
            pass('check_balance (fresh wallet → 0 sats)');
        } catch (e) { fail('check_balance', e.message); }
    }

    // ── test_check_all_balances ──────────────────────────────────────────
    try {
        const r = await callToolJSON(client, 'check_all_balances', { network: 'mainnet' });
        assert(typeof r.total_wallets === 'number', 'Missing total_wallets');
        assert(typeof r.total_balance_btc === 'number', 'Missing total_balance_btc');
        assert(typeof r.total_balance_sats === 'number', 'Missing total_balance_sats');
        assert(Array.isArray(r.wallets), 'wallets should be array');
        assert(r.total_wallets >= 1, 'Should have at least 1 wallet');
        // Each wallet entry should have required fields
        const w = r.wallets[0];
        assert(w.address, 'Wallet missing address');
        assert(w.network, 'Wallet missing network');
        assert(typeof w.balance_sats === 'number', 'Wallet missing balance_sats');
        pass(`check_all_balances (${r.total_wallets} mainnet wallets)`);
    } catch (e) { fail('check_all_balances', e.message); }

    // ── test_sweep_wallet_no_funds ───────────────────────────────────────
    try {
        // Generate a fresh wallet and try to sweep — should get "No funds found"
        const gen = await callToolJSON(client, 'generate_segwit_wallet', {
            network: 'mainnet', open_preview: false,
        });
        generatedFiles.push(gen.bill_image, gen.metadata_json);

        const r = await callToolJSON(client, 'sweep_wallet', {
            wif: gen.private_key_wif,
            destination: 'bc1qw508d6qejxtdg4y5r3zarvary0c5xw7kv8f3t4',
            network: 'mainnet',
        });
        assert(r.error === 'No funds found', `Expected 'No funds found', got: ${r.error}`);
        assert(r.checked_addresses, 'Missing checked_addresses');
        assert(r.checked_addresses.segwit, 'Missing segwit address');
        pass('sweep_wallet (no funds → error)');
    } catch (e) { fail('sweep_wallet (no funds)', e.message); }

    // ── test_recover_wallet_no_funds ─────────────────────────────────────
    try {
        // Generate a taproot+backup wallet and try to recover — should get "No funds found"
        const gen = await callToolJSON(client, 'generate_taproot_wallet', {
            network: 'mainnet', backup_key: true, open_preview: false,
        });
        generatedFiles.push(gen.bill_image, gen.metadata_json);

        const r = await callToolJSON(client, 'recover_wallet', {
            backup_wif: gen.backup_private_key_wif,
            internal_pubkey_hex: gen.internal_pubkey_hex,
            destination: 'bc1qw508d6qejxtdg4y5r3zarvary0c5xw7kv8f3t4',
            network: 'mainnet',
        });
        assert(r.error === 'No funds found', `Expected 'No funds found', got: ${r.error}`);
        assert(r.address, 'Missing reconstructed address');
        // Verify the reconstructed address matches the generated one
        assert(r.address === gen.address, `Address mismatch: ${r.address} vs ${gen.address}`);
        pass('recover_wallet (no funds → error, address matches)');
    } catch (e) { fail('recover_wallet (no funds)', e.message); }

    // ── test_list_generated_wallets ──────────────────────────────────────
    try {
        const r = await callToolJSON(client, 'list_generated_wallets', { open_folder: false });
        assert(typeof r.count === 'number', `Missing count`);
        assert(r.count >= 1, 'Should have at least 1 wallet');
        assert(Array.isArray(r.wallets), 'wallets should be array');
        // Verify rich metadata in list output
        const w = r.wallets[0];
        assert(w.metadata_json, 'Missing metadata_json');
        assert(w.address, 'Missing address in list');
        assert(w.type, 'Missing type in list');
        assert(w.network, 'Missing network in list');
        pass(`list_generated_wallets (${r.count} wallets with metadata)`);
    } catch (e) { fail('list_generated_wallets', e.message); }

    // ── test_open_wallet_bill_not_found ──────────────────────────────────
    try {
        const r = await callToolJSON(client, 'open_wallet_bill', { filename: 'nonexistent.png' });
        assert(r.error, `Expected error, got: ${JSON.stringify(r)}`);
        pass('open_wallet_bill (not found → error)');
    } catch (e) { fail('open_wallet_bill (not found)', e.message); }

    // ── test_open_wallet_bill_outside_folder ─────────────────────────────
    try {
        for (const filename of ['../README.md', '..\\README.md', __filename, '.', '']) {
            const r = await callToolJSON(client, 'open_wallet_bill', { filename });
            assert(r.error, `Opened ${JSON.stringify(filename)}: ${JSON.stringify(r)}`);
        }
        pass('open_wallet_bill (outside the bills folder → error)');
    } catch (e) { fail('open_wallet_bill (outside the bills folder)', e.message); }

    // ── test_open_wallet_bill_exists ─────────────────────────────────────
    if (segwitBill) {
        try {
            const basename = path.basename(segwitBill);
            const r = await callToolJSON(client, 'open_wallet_bill', { filename: basename });
            assert(r.status === 'opened', `Expected opened, got: ${JSON.stringify(r)}`);
            pass('open_wallet_bill (existing file)');
        } catch (e) { fail('open_wallet_bill (existing file)', e.message); }
    }

    // ── test_open_wallet_app ─────────────────────────────────────────────
    try {
        for (const page of ['index', 'sweep', 'recover']) {
            const r = await callToolJSON(client, 'open_wallet_app', { page });
            assert(r.status === 'opened', `Failed to open ${page}`);
            assert(r.page === page, `Wrong page: ${r.page}`);
        }
        pass('open_wallet_app (all 3 pages)');
    } catch (e) { fail('open_wallet_app', e.message); }

    // ── test_bill_qr_codes ───────────────────────────────────────────────
    try {
        for (const [tool, type, backup_key] of [['generate_segwit_wallet', 'segwit'],
            ['generate_taproot_wallet', 'taproot', false],
            ['generate_taproot_wallet', 'taproot_tweaked', true]]) {
            const r = await callToolJSON(client, tool, {
                network: 'mainnet', open_preview: false, ...(backup_key !== undefined && { backup_key }),
            });
            generatedFiles.push(r.bill_image, r.metadata_json);
            const url = 'https://byteapps.com/bitcoin-gift-paper-wallet/sweep.html#' +
                new URLSearchParams({ wif: r.private_key_wif, network: 'mainnet', type });
            // The boxes of js/bill_generator.js. A message never shows the key.
            assert(await readBillCode(r.bill_image, LAYOUTS.genesis.addressQr) === r.address.toUpperCase(),
                `${type}: the address code is not readable or has another text`);
            assert(await readBillCode(r.bill_image, LAYOUTS.genesis.privkeyQr) === url,
                `${type}: the private key code is not readable or has another text`);
        }
        pass('bill QR codes read back (3 types)');
    } catch (e) { fail('bill QR codes', e.message); }

    // ── test_bill_key_opens_bill_address ─────────────────────────────────
    try {
        for (const [type, tool, args] of [['segwit', 'generate_segwit_wallet', {}],
            ['taproot', 'generate_taproot_wallet', { backup_key: false }],
            ['taproot_tweaked', 'generate_taproot_wallet', { backup_key: true }]]) {
            const r = await callToolJSON(client, tool, { network: 'mainnet', open_preview: false, ...args });
            generatedFiles.push(r.bill_image, r.metadata_json);
            const address = await readBillCode(r.bill_image, LAYOUTS.genesis.addressQr);
            const link = await readBillCode(r.bill_image, LAYOUTS.genesis.privkeyQr);
            const meta = JSON.parse(fs.readFileSync(r.metadata_json, 'utf8'));
            // A message never shows the key. This server puts a link into the code.
            assert(address, `${type}: the address code is not readable`);
            assert(link, `${type}: the private key code is not readable`);
            const [page, fragment] = link.split('#');
            const inLink = new URLSearchParams(fragment);
            const key = inLink.get('wif');
            assert(page.endsWith('/sweep.html'), `${type}: the link opens another page`);
            assert(inLink.get('network') === 'mainnet', `${type}: the link has another network`);
            assert(inLink.get('type') === type, `${type}: the link has another type`);
            const opened = addressOpenedBy(key, type);
            assert(opened, `${type}: the private key code holds no valid key`);
            assert(opened.toUpperCase() === address, `${type}: the key opens another address`);
            for (const [name, data] of [['result', r], ['metadata', meta]]) {
                assert(data.address.toUpperCase() === address, `${type}: another address in the ${name}`);
                assert(data.private_key_wif === key, `${type}: another key in the ${name}`);
            }
        }
        pass('the key in the bill\'s QR code opens the bill\'s address (3 types)');
    } catch (e) { fail('bill key and address', e.message); }

    // ── test_address_uniqueness ──────────────────────────────────────────
    try {
        const addresses = new Set();
        for (let i = 0; i < 5; i++) {
            const r = await callToolJSON(client, 'generate_segwit_wallet', {
                network: 'mainnet', open_preview: false,
            });
            assert(!addresses.has(r.address), `Duplicate address: ${r.address}`);
            addresses.add(r.address);
            generatedFiles.push(r.bill_image, r.metadata_json);
        }
        pass('address uniqueness (5 consecutive wallets)');
    } catch (e) { fail('address uniqueness', e.message); }

    // ── Cleanup generated test files ─────────────────────────────────────
    for (const f of generatedFiles) {
        try { fs.unlinkSync(f); } catch (_) {}
    }

    await client.close();

    await testBillNames();
    await testBackupKeyBills();
    await testPayments();

    // ── test_initialize_version_bundle ───────────────────────────────────
    // Mimic .mcpb layout: manifest.json at root, server/index.js entry point.
    try {
        const bundleRoot = fs.mkdtempSync(path.join(os.tmpdir(), 'mcpb-version-'));
        const serverDir = path.join(bundleRoot, 'server');
        fs.mkdirSync(serverDir);
        fs.copyFileSync(MANIFEST_PATH, path.join(bundleRoot, 'manifest.json'));
        fs.copyFileSync(SERVER_PATH, path.join(serverDir, 'index.js'));
        fs.symlinkSync(path.join(PROJECT_ROOT, 'js'), path.join(bundleRoot, 'js'));
        fs.symlinkSync(path.join(PROJECT_ROOT, 'assets'), path.join(bundleRoot, 'assets'));
        fs.symlinkSync(path.join(PROJECT_ROOT, 'mcp', 'node_modules'),
            path.join(bundleRoot, 'node_modules'));

        const bundleTransport = new StdioClientTransport({
            command: 'node',
            args: ['--require', MOCK_MEMPOOL, path.join(serverDir, 'index.js')],
            cwd: bundleRoot,
            env: { ...process.env, HOME: bundleRoot },
        });
        const bundleClient = new Client({ name: 'bundle-test', version: '1.0.0' });
        await bundleClient.connect(bundleTransport);
        const info = bundleClient.getServerVersion();
        assert(info && info.version === MANIFEST_VERSION,
            `Bundle server version ${info && info.version} != ${MANIFEST_VERSION}`);
        await bundleClient.close();
        fs.rmSync(bundleRoot, { recursive: true, force: true });
        pass(`initialize version matches manifest (${MANIFEST_VERSION}, bundle layout)`);
    } catch (e) { fail('initialize version (bundle)', e.message); }

    console.log(`\n${'='.repeat(60)}`);
    console.log(`Results: ${passed}/${passed + failed} passed, ${failed} failed`);
    console.log('='.repeat(60));

    if (passed + failed !== EXPECTED_TESTS) {
        console.error(`ERROR: expected ${EXPECTED_TESTS} tests, got ${passed + failed}`);
        process.exit(1);
    }
    process.exit(failed > 0 ? 1 : 0);
}

main().catch(err => {
    console.error('Fatal:', err);
    process.exit(1);
});
