#!/usr/bin/env node
/**
 * Bitcoin Gift Wallet — Node.js MCP Server
 *
 * Wraps the same JS modules used by the website (js/bitcoin_crypto.js,
 * js/qr_generator.js, js/bill_generator.js) so Claude Desktop can generate
 * paper wallets locally with zero Python dependency.
 *
 * Dependencies:
 *   @modelcontextprotocol/sdk  — MCP protocol
 *   @napi-rs/canvas             — Node.js Canvas API, prebuilt binaries (bill rendering)
 */

'use strict';

const fs   = require('fs');
const path = require('path');
const zlib = require('zlib');
const { execFile } = require('child_process');

// ── Paths ─────────────────────────────────────────────────────────────────────
const PROJECT_ROOT = path.resolve(__dirname, '..');
const JS_DIR       = path.join(PROJECT_ROOT, 'js');

// In .mcpb bundle mode the bundle root may not be writable.
// Detect bundle mode by checking for manifest.json at project root.
const IN_BUNDLE = fs.existsSync(path.join(PROJECT_ROOT, 'manifest.json'));
const BILLS_DIR = IN_BUNDLE
    ? path.join(require('os').homedir(), 'bitcoin-gift-wallet', 'generated-bills')
    : path.join(PROJECT_ROOT, 'generated-bills');

// Repo: mcp/manifest.json next to this file. Bundle: manifest.json one level up.
const MANIFEST_PATH = IN_BUNDLE
    ? path.join(PROJECT_ROOT, 'manifest.json')
    : path.join(__dirname, 'manifest.json');
const PACKAGE_VERSION = JSON.parse(fs.readFileSync(MANIFEST_PATH, 'utf8')).version;

if (!fs.existsSync(BILLS_DIR)) fs.mkdirSync(BILLS_DIR, { recursive: true });

// ── Load project JS modules ───────────────────────────────────────────────────
// bill_generator.js references QRGenerator as a global (browser pattern).
// Set it on global before requiring so the module picks it up.
global.QRGenerator   = require(path.join(JS_DIR, 'qr_generator.js'));
const BitcoinCrypto  = require(path.join(JS_DIR, 'bitcoin_crypto.js'));
const BillGenerator  = require(path.join(JS_DIR, 'bill_generator.js'));

// ── Node.js Canvas (replaces browser HTMLCanvasElement / HTMLImageElement) ────
const { createCanvas, loadImage } = require('@napi-rs/canvas');

// ── MCP SDK ───────────────────────────────────────────────────────────────────
const { Server }       = require('@modelcontextprotocol/sdk/server/index.js');
const { StdioServerTransport } = require('@modelcontextprotocol/sdk/server/stdio.js');
const {
    CallToolRequestSchema,
    ListToolsRequestSchema,
    ListResourcesRequestSchema,
    ReadResourceRequestSchema,
} = require('@modelcontextprotocol/sdk/types.js');

// ── MCP App (inline bill viewer) ─────────────────────────────────────────────

const BILL_VIEWER_URI = 'ui://bitcoin-gift-wallet/bill-viewer.html';
const APP_MIME = 'text/html;profile=mcp-app';

const BILL_VIEWER_HTML = `<!DOCTYPE html>
<html lang="en">
<head>
  <meta charset="UTF-8">
  <meta name="viewport" content="width=device-width, initial-scale=1.0">
  <meta name="color-scheme" content="light dark">
  <title>Bitcoin Gift Wallet Bill</title>
  <style>
    body { margin: 0; padding: 8px; font-family: system-ui, sans-serif; background: transparent; text-align: center; }
    img { max-width: 100%; height: auto; border-radius: 4px; cursor: pointer; }
    img:hover { opacity: 0.9; }
    .address { font-family: monospace; font-size: 12px; color: #666; margin-top: 8px; word-break: break-all; }
    @media (prefers-color-scheme: dark) { .address { color: #aaa; } }
    .badge { display: inline-block; padding: 2px 8px; border-radius: 4px; font-size: 11px; font-weight: 600; margin-top: 4px; }
    .segwit { background: #e3f2fd; color: #1565c0; }
    .taproot { background: #f3e5f5; color: #7b1fa2; }
    @media (prefers-color-scheme: dark) {
      .segwit { background: #1a3a5c; color: #90caf9; }
      .taproot { background: #3a1a4c; color: #ce93d8; }
    }
  </style>
</head>
<body>
  <div id="c"><p>Loading bill...</p></div>
  <script>
    // ── Inline MCP Apps protocol (no CDN dependency) ──
    // Implements the postMessage handshake from @modelcontextprotocol/ext-apps
    var _rpcId = 1;
    var _pending = {};

    function _send(msg) { window.parent.postMessage(msg, "*"); }

    function _request(method, params) {
      var id = _rpcId++;
      return new Promise(function(resolve) {
        _pending[id] = resolve;
        _send({ jsonrpc: "2.0", method: method, id: id, params: params || {} });
      });
    }

    function _notify(method, params) {
      _send({ jsonrpc: "2.0", method: method, params: params || {} });
    }

    function _reportSize() {
      var el = document.documentElement;
      _notify("ui/notifications/size-changed", {
        width: el.scrollWidth,
        height: el.scrollHeight
      });
    }

    function renderBill(d) {
      var c = document.getElementById("c");
      if (!d || !d.billImageBase64) { c.innerHTML = "<p>No bill data received</p>"; return; }
      var img = document.createElement("img");
      img.src = "data:image/png;base64," + d.billImageBase64;
      img.alt = "Bitcoin Gift Wallet Bill";
      img.title = "Click to open full-size bill in Preview";
      if (d.billFilename) {
        img.addEventListener("click", function() {
          _request("tools/call", { name: "open_wallet_bill", arguments: { filename: d.billFilename } });
        });
      }
      img.onload = _reportSize;
      var addr = document.createElement("div");
      addr.className = "address";
      addr.textContent = d.address || "";
      var badge = document.createElement("span");
      var atype = (d.addressType || "").split(" ")[0].toLowerCase();
      badge.className = "badge " + atype;
      badge.textContent = (d.addressType || "") + " \\u00B7 " + (d.network || "").toUpperCase();
      c.innerHTML = "";
      c.appendChild(img);
      c.appendChild(addr);
      c.appendChild(badge);
    }

    // Listen for messages from host (via sandbox proxy)
    window.addEventListener("message", function(e) {
      var msg = e.data;
      if (!msg || msg.jsonrpc !== "2.0") return;

      // JSON-RPC response to our request
      if (msg.id != null && !msg.method) {
        if (_pending[msg.id]) {
          _pending[msg.id](msg.result || null);
          delete _pending[msg.id];
        }
        return;
      }

      // Tool result notification from host
      if (msg.method === "ui/notifications/tool-result") {
        var p = msg.params || {};
        if (p.structuredContent && p.structuredContent.billImageBase64) {
          renderBill(p.structuredContent);
          return;
        }
        // Fallback: extract from content array
        var imgData = null, meta = {};
        var items = p.content || [];
        for (var i = 0; i < items.length; i++) {
          if (items[i].type === "image") imgData = items[i].data;
          if (items[i].type === "text") { try { meta = JSON.parse(items[i].text); } catch(ex) {} }
        }
        if (imgData) renderBill({ billImageBase64: imgData, address: meta.address, addressType: meta.type, network: meta.network });
        return;
      }
    });

    // Step 1: Send ui/initialize (with protocol version) to host via sandbox proxy
    _request("ui/initialize", {
      protocolVersion: "2026-01-26",
      appInfo: { name: "Bill Viewer", version: "${PACKAGE_VERSION}" },
      appCapabilities: {}
    }).then(function(result) {
      // Step 2: Signal that we are initialized and ready
      _notify("ui/notifications/initialized");
      // Step 3: Report initial size so the host sets iframe height
      _reportSize();
      // Step 4: Set up ResizeObserver for dynamic size updates
      if (typeof ResizeObserver !== "undefined") {
        new ResizeObserver(_reportSize).observe(document.documentElement);
      }
    });
  </script>
</body>
</html>`;

// ── Bill rendering ────────────────────────────────────────────────────────────

const pictures = new Map();   // by design, kept after the first load

async function getPicture(design) {
    if (!pictures.has(design)) {
        const { picture } = BillGenerator.DESIGNS.find(d => d.id === design);
        pictures.set(design, await loadImage(path.join(PROJECT_ROOT, picture)));
    }
    return pictures.get(design);
}

// The design that was asked for, with its picture. To be called before a key is made:
// without them there is no bill, and then there must be no wallet either.
async function chosenDesign(args) {
    const design = args.design ?? BillGenerator.DEFAULT_DESIGN;
    const ids = BillGenerator.DESIGNS.map(d => d.id);
    if (!ids.includes(design)) {
        throw new Error(`Unknown design. Choose one of: ${ids.join(', ')}. No wallet was made.`);
    }
    try {
        return { id: design, picture: await getPicture(design) };
    } catch (e) {
        throw new Error(`The picture for the bill could not be loaded: ${e.message}. No wallet was made.`, { cause: e });
    }
}

// Runs every step, also after one that fails. An error here never hides the one
// that made the cleanup necessary.
function cleanUp(...steps) {
    for (const step of steps) {
        try { step(); } catch (_) { /* go on with the next step */ }
    }
}

// Creates a new, empty JSON and PNG with one name and returns both, open. The
// name is base, or base-2, base-3 ... when a file with it exists.
function claimBillName(base) {
    for (let n = 1; ; n++) {
        const stem = path.join(BILLS_DIR, n === 1 ? base : `${base}-${n}`);
        const jsonPath = `${stem}.json`;
        const billPath = `${stem}.png`;
        let jsonFd;
        try {
            jsonFd = fs.openSync(jsonPath, 'wx');
        } catch (e) {
            if (e.code === 'EEXIST') continue;
            throw e;
        }
        try {
            return { jsonPath, jsonFd, billPath, billFd: fs.openSync(billPath, 'wx') };
        } catch (e) {
            cleanUp(() => fs.closeSync(jsonFd), () => fs.unlinkSync(jsonPath));
            if (e.code !== 'EEXIST') throw e;
        }
    }
}

async function saveBill(address, wif, addressType, isTweaked, network, walletData, design) {
    const canvas      = createCanvas(BillGenerator.BILL_WIDTH, BillGenerator.BILL_HEIGHT);

    BillGenerator.generateBillOnCanvas(
        canvas, design.picture,
        address, wif,
        addressType, isTweaked, network, design.id
    );

    const png      = canvas.toBuffer('image/png');
    const now      = new Date().toISOString();
    const metadata = JSON.stringify(Object.assign({ generated_at: now, design: design.id }, walletData), null, 2);

    // The JSON claims the name and is on the disk before the picture is written,
    // because it holds every key. Nothing is written before both files are ours,
    // so a key never ends up next to another bill.
    const ts = now.replace(/[:.]/g, '-').slice(0, 19);
    const { jsonPath, jsonFd, billPath, billFd } = claimBillName(`wallet_${addressType}_${ts}`);
    let jsonSaved = false;
    let billSaved = false;
    try {
        fs.writeFileSync(jsonFd, metadata);
        fs.fsyncSync(jsonFd);
        jsonSaved = true;
        fs.writeFileSync(billFd, png);
        fs.fsyncSync(billFd);
        billSaved = true;
    } catch (e) {
        if (!jsonSaved) throw e;
        throw new Error(`The picture of the bill was not saved: ${e.message}. ` +
            `The key is in ${path.basename(jsonPath)}.`, { cause: e });
    } finally {
        // Both files are from this call. A complete JSON is never deleted.
        cleanUp(() => fs.closeSync(jsonFd), () => fs.closeSync(billFd));
        if (!billSaved) cleanUp(() => fs.unlinkSync(billPath));
        if (!jsonSaved) cleanUp(() => fs.unlinkSync(jsonPath));
    }

    return { billPath, jsonPath };
}

// A crash can leave a picture that is empty or cut off. Looks only at its two ends.
const PNG_START = Buffer.from('89504e470d0a1a0a', 'hex');
const PNG_END   = Buffer.from('0000000049454e44ae426082', 'hex');

function hasBothEnds(billPath) {
    let fd;
    try {
        fd = fs.openSync(billPath, 'r');
        const start = Buffer.alloc(PNG_START.length);
        const end   = Buffer.alloc(PNG_END.length);
        fs.readSync(fd, start, 0, start.length, 0);
        fs.readSync(fd, end, 0, end.length, Math.max(0, fs.fstatSync(fd).size - end.length));
        return start.equals(PNG_START) && end.equals(PNG_END);
    } catch (_) {
        return false;
    } finally {
        if (fd !== undefined) cleanUp(() => fs.closeSync(fd));
    }
}

// The CRC-32 of PNG. Node 18 has none of its own.
function crc32(bytes) {
    let crc = -1;
    for (const byte of bytes) {
        crc ^= byte;
        for (let bit = 0; bit < 8; bit++) crc = (crc >>> 1) ^ (crc & 1 ? 0xedb88320 : 0);
    }
    return ~crc >>> 0;
}

// Throws if a part of the PNG fails its checksum or pixel data is missing. To be
// called before loadImage, which draws half a picture without an error and can
// end the whole process on a damaged one. Finds damage, not a forged picture.
function checkPicture(billPath) {
    if (!hasBothEnds(billPath)) throw new Error('empty or cut off');
    const png = fs.readFileSync(billPath);
    const pixels = [];
    for (let at = PNG_START.length; at < png.length;) {
        const length = png.readUInt32BE(at);
        const chunk = png.subarray(at + 4, at + 8 + length); // type and data
        if (crc32(chunk) !== png.readUInt32BE(at + 8 + length)) throw new Error('wrong checksum');
        if (chunk.toString('latin1', 0, 4) === 'IDAT') pixels.push(chunk.subarray(4));
        at += length + 12;
    }
    zlib.inflateSync(Buffer.concat(pixels), { maxOutputLength: 64 * 1024 * 1024 }); // throws if it ends early
}

function openFile(filePath) {
    // Best-effort desktop open for local interactive use. On headless CI (or
    // platforms without a GUI opener) this must not throw — the tool still
    // returns successfully when the file exists.
    try {
        let cmd;
        let args;
        let env = process.env;
        if (process.platform === 'darwin') {
            cmd = 'open';
            args = [filePath];
        } else if (process.platform === 'win32') {
            // The command text is constant and the path travels as data. Never use
            // `cmd /c start` here: cmd would run whatever follows an & in the path.
            cmd = path.join(process.env.SystemRoot || 'C:\\Windows',
                'System32', 'WindowsPowerShell', 'v1.0', 'powershell.exe');
            args = ['-NoProfile', '-NonInteractive', '-Command',
                'Invoke-Item -LiteralPath $env:BILL_PATH_TO_OPEN'];
            env = { ...process.env, BILL_PATH_TO_OPEN: filePath };
        } else {
            cmd = 'xdg-open';
            args = [filePath];
        }
        execFile(cmd, args, { env, windowsHide: true }, () => {});
    } catch (_) {
        // ignore missing opener / headless environments
    }
}

async function shrinkBillForPreview(billPath) {
    const img = await loadImage(billPath);
    const w = 600;
    const h = Math.round(img.height * (w / img.width));
    const canvas = createCanvas(w, h);
    const ctx = canvas.getContext('2d');
    ctx.drawImage(img, 0, 0, w, h);
    return canvas.toBuffer('image/png').toString('base64');
}

// ── Tip/donation addresses ───────────────────────────────────────────────────

const TIP_ADDRESSES = {
    mainnet:  'bc1qkmg7qek6vuuw6hqp9sm06krzcr7pwd5jhcr43f',
    testnet4: 'tb1q2ylq48ne37ng9clds23xjcrxp8hmn707j5vpyk',
    regtest:  'bcrt1qrx4ree6dujheqmpd62cnws9zs0eak8v7vtuhv9',
};

// ── Network API helpers ──────────────────────────────────────────────────────
//
// Supports mainnet/testnet4 via mempool.space and regtest via local server.
// Set REGTEST_SERVER_URL env var to point to the local server (e.g. http://127.0.0.1:8080).

const REGTEST_SERVER_URL = process.env.REGTEST_SERVER_URL || '';

function mempoolBaseUrl(network) {
    if (network === 'testnet4') return 'https://mempool.space/testnet4/api';
    return 'https://mempool.space/api';
}

async function fetchUtxos(address, network) {
    if (network === 'regtest') {
        if (!REGTEST_SERVER_URL) throw new Error('REGTEST_SERVER_URL not set');
        const url = `${REGTEST_SERVER_URL}/api/utxos`;
        const resp = await fetch(url, {
            method: 'POST',
            headers: { 'Content-Type': 'application/json' },
            body: JSON.stringify({ address, network: 'regtest' }),
            signal: AbortSignal.timeout(30000),
        });
        if (!resp.ok) throw new Error(`UTXO fetch failed (${resp.status}): ${await resp.text()}`);
        const data = await resp.json();
        return (data.utxos || []).map(u => ({ txid: u.txid, vout: u.vout, value_sat: u.value_sat || u.value }));
    }
    const url = `${mempoolBaseUrl(network)}/address/${address}/utxo`;
    const resp = await fetch(url, { signal: AbortSignal.timeout(30000) });
    if (!resp.ok) throw new Error(`UTXO fetch failed (${resp.status}): ${await resp.text()}`);
    const utxos = await resp.json();
    return utxos.map(u => ({ txid: u.txid, vout: u.vout, value_sat: u.value }));
}

async function broadcastTx(rawHex, network) {
    if (network === 'regtest') {
        if (!REGTEST_SERVER_URL) throw new Error('REGTEST_SERVER_URL not set');
        const url = `${REGTEST_SERVER_URL}/api/broadcast`;
        const resp = await fetch(url, {
            method: 'POST',
            headers: { 'Content-Type': 'application/json' },
            body: JSON.stringify({ raw_hex: rawHex, network: 'regtest' }),
            signal: AbortSignal.timeout(30000),
        });
        if (!resp.ok) throw new Error(`Broadcast failed (${resp.status}): ${await resp.text()}`);
        const data = await resp.json();
        return data.txid;
    }
    const url = `${mempoolBaseUrl(network)}/tx`;
    const resp = await fetch(url, {
        method: 'POST',
        body: rawHex,
        headers: { 'Content-Type': 'text/plain' },
        signal: AbortSignal.timeout(30000),
    });
    if (!resp.ok) throw new Error(`Broadcast failed (${resp.status}): ${await resp.text()}`);
    return await resp.text(); // txid
}

async function fetchFeeRates(network) {
    if (network === 'regtest') {
        // Regtest doesn't have fee estimation; use a fixed low rate
        return { fastestFee: 2, halfHourFee: 1, hourFee: 1 };
    }
    const url = `${mempoolBaseUrl(network)}/v1/fees/recommended`;
    const resp = await fetch(url, { signal: AbortSignal.timeout(15000) });
    if (!resp.ok) throw new Error(`Fee fetch failed (${resp.status})`);
    return await resp.json();
}

function hexToBytes(hex) {
    const bytes = new Uint8Array(hex.length / 2);
    for (let i = 0; i < hex.length; i += 2) {
        bytes[i / 2] = parseInt(hex.substr(i, 2), 16);
    }
    return bytes;
}

// ── Bills with a separate backup key ─────────────────────────────────────────

// The .json of such a bill holds the site's name for the type, so that the recover page can import it.
// Everywhere else it has the name on the bill. The viewer takes the color from the first word.
function typeLabel(type) {
    return type === BitcoinCrypto.SEGWIT_BACKUP_TYPE ? 'SegWit (backup key)' : type;
}

function makeSegwitBackupWallet(network) {
    const wallet = BitcoinCrypto.generateSegwitBackupAddress(network);
    const backupFile = BitcoinCrypto.buildSegwitBackupFile(
        hexToBytes(wallet.backup_private_key_hex), hexToBytes(wallet.public_key_hex), network);
    if (backupFile.address !== wallet.address) throw new Error('The backup key does not fit the bill.');
    return {
        ...backupFile,
        private_key_wif: wallet.private_key_wif,
        public_key_hex:  wallet.public_key_hex,
        has_backup_key:  true,
    };
}

// The address of such a bill with this key, or null if the key cannot belong to one:
// it is uncompressed or for another network.
function segwitBackupOfBillKey(wif, network) {
    try {
        return BitcoinCrypto.deriveSegwitBackupFromBillKey(
            BitcoinCrypto.segwitBackupKeyFromWif(wif, network), network);
    } catch (_) {
        return null;
    }
}

// What recover_wallet needs to know about a bill, from its backup key and one public key.
function taprootRecovery(backupWif, internalPubHex, network) {
    const backupPriv = BitcoinCrypto.wifToPrivateKey(backupWif).privateKey;
    const { xOnly: backupPubX } = BitcoinCrypto.privateKeyToXonlyPubkey(backupPriv);
    const internalPubX = hexToBytes(internalPubHex);

    // Compute script tree hash and tweaked output key
    const scriptTreeHash = BitcoinCrypto.computeScriptTreeHashForBackup(backupPubX);
    const { outputKeyX, parity } = BitcoinCrypto.taprootTweakPubkey(internalPubX, scriptTreeHash);

    const hrp = network === 'regtest' ? 'bcrt' : network === 'testnet4' ? 'tb' : 'bc';
    const address = BitcoinCrypto.bech32Encode(hrp, 1, Array.from(outputKeyX), 'bech32m');
    return {
        address,
        addressType: 'taproot_script_path',
        vsizeFor: BitcoinCrypto.taprootRecoveryVsize,
        sign: (utxos, ...payment) => BitcoinCrypto.buildSignedTaprootScriptpathSweepTx(
            backupPriv, backupPubX, internalPubX, parity,
            utxos, BitcoinCrypto._addressToScriptpubkey(address), ...payment),
    };
}

function segwitBackupRecovery(backupWif, billPubHex, network) {
    const backupPriv = BitcoinCrypto.segwitBackupKeyFromWif(backupWif, network);
    const { address, billPubkey, backupPubkey } = BitcoinCrypto.deriveSegwitBackupFromBackupKey(
        backupPriv, hexToBytes(billPubHex), network);
    return {
        address,
        addressType: BitcoinCrypto.SEGWIT_BACKUP_TYPE,
        vsizeFor: (...sizes) => BitcoinCrypto.segwitBackupSweepVsize(true, ...sizes),
        sign: (...payment) => BitcoinCrypto.buildSignedSegwitBackupSweepTx(
            backupPriv, billPubkey, backupPubkey, ...payment),
    };
}

// ── Payment of a sweep or a recovery ─────────────────────────────────────────

const jsonAnswer = data => ({ content: [{ type: 'text', text: JSON.stringify(data, null, 2) }] });

// A higher recommended rate is used only after the user's yes: one wrong answer of the fee service
// must not turn a gift into a fee. A rate that the user gives has no limit.
const MAX_RECOMMENDED_FEE_RATE = 200; // sat/vB

const isFeeRate = rate => Number.isFinite(rate) && rate > 0;

// Refuses a wrong destination or fee rate, before anything is requested or signed.
// No text repeats the destination: somebody could have swapped it and the key.
function checkPayment({ destination, fee_rate }, network) {
    const expectedHrp = BitcoinCrypto._networkHrp(network);
    let hrp;
    try {
        BitcoinCrypto.dustLimit(destination);
        hrp = BitcoinCrypto.bech32Decode(destination).hrp;
    } catch (_) {
        throw new Error('The destination is not a valid address of a supported kind (bc1q..., bc1p...).');
    }
    if (hrp !== expectedHrp) {
        const other = ['mainnet', 'testnet4', 'regtest'].find(n => BitcoinCrypto._networkHrp(n) === hrp);
        throw new Error(`The destination is an address of ${other ? `${other} ("${hrp}1...")` : 'an unknown network'}, ` +
            `but the network of this payment is ${network} ("${expectedHrp}1..."). Nothing was sent.`);
    }
    if (fee_rate != null && !isFeeRate(fee_rate)) {
        throw new Error('fee_rate must be a number above 0, in sat/vB. Leave it out to use the recommended rate. ' +
            'Nothing was sent.');
    }
}

// Decides the amounts, signs, broadcasts and returns the tool's answer. Nodes refuse a transaction
// with an output below dustLimit: such a tip is left out, and such a rest is an error before signing.
//   args:     the tool's arguments (destination, fee_rate, tip_percent, tip_sats), after checkPayment
//   vsizeFor: (number of coins, addresses paid) -> vB
//   sign:     (utxos, destination, amount, extra outputs) -> transaction in hex
async function payOut({ args, network, utxos, address, addressType, vsizeFor, sign }) {
    const destination = args.destination;
    const totalSat = utxos.reduce((sum, u) => sum + u.value_sat, 0);
    const smallestSat = BitcoinCrypto.dustLimit(destination);

    const isRecommended = args.fee_rate == null;
    const feeRate = isRecommended
        ? (await fetchFeeRates(network).catch(() => null))?.halfHourFee
        : args.fee_rate;
    if (!isFeeRate(feeRate)) {
        throw new Error('No usable recommended fee rate was received. Nothing was sent. ' +
            'Ask the user for a fee rate and call again with fee_rate (sat/vB).');
    }

    // tip_sats overrides tip_percent
    const tipPercent  = args.tip_sats != null ? null : (args.tip_percent ?? 0.99);
    const wantedTip   = Math.floor(args.tip_sats ?? totalSat * tipPercent / 100);
    const tipAddr     = TIP_ADDRESSES[network] || TIP_ADDRESSES.mainnet;
    const smallestTip = BitcoinCrypto.dustLimit(tipAddr);
    const tipSat      = Number.isFinite(wantedTip) && wantedTip >= smallestTip ? wantedTip : 0;
    const tipLeftOut  = tipSat === 0 && Number(args.tip_sats ?? tipPercent) !== 0;
    const tipNote     = tipLeftOut
        ? `The tip was left out: it must be at least ${smallestTip} sats, the smallest amount that the ` +
            'network accepts. Its sats go to the destination.'
        : undefined;

    const feeFor  = paid => Math.ceil(vsizeFor(utxos.length, paid) * feeRate);
    const feeSat  = feeFor(tipSat > 0 ? [destination, tipAddr] : [destination]);
    const sendSat = totalSat - feeSat - tipSat;

    if (isRecommended && feeRate > MAX_RECOMMENDED_FEE_RATE) {
        return jsonAnswer({
            error: 'The recommended fee rate is unusually high',
            balance_sats: totalSat,
            estimated_fee_sats: feeSat,
            recommended_fee_rate: feeRate,
            fee_rate_limit: MAX_RECOMMENDED_FEE_RATE,
            note: `Nothing was sent. The recommended rate is ${feeRate} sat/vB, above the limit of ` +
                `${MAX_RECOMMENDED_FEE_RATE} sat/vB for a rate that the user did not choose. The fee would be about ` +
                `${feeSat} of ${totalSat} sats. Ask the user. If they accept it, call again with fee_rate.`,
        });
    }

    if (!(sendSat >= smallestSat)) {
        const lowerTipHelps = tipSat > 0 && totalSat - feeFor([destination]) >= smallestSat;
        return jsonAnswer({
            error: sendSat > 0 ? 'The amount left is too small to send' : 'Insufficient funds',
            balance_sats: totalSat,
            estimated_fee_sats: feeSat,
            tip_sats: tipSat,
            fee_rate: feeRate,
            left_sats: sendSat,
            smallest_sats: smallestSat,
            lower_tip_helps: lowerTipHelps,
            note: `Nothing was sent. ${sendSat} sats are left after the fee${tipSat > 0 ? ' and the tip' : ''}. ` +
                `The smallest amount that can be sent to this address is ${smallestSat} sats. ` +
                (lowerTipHelps ? 'Lower the tip.' : 'Lowering the tip does not help.'),
            tip_note: tipNote,
        });
    }

    const rawHex = sign(utxos, destination, sendSat,
        tipSat > 0 ? [{ address: tipAddr, value: tipSat }] : undefined);
    const txid = await broadcastTx(rawHex, network);

    return jsonAnswer({
        status: 'broadcast',
        txid,
        from_address: address,
        address_type: addressType,
        to_address: destination,
        amount_sats: sendSat,
        amount_btc: sendSat / 1e8,
        fee_sats: feeSat,
        fee_rate_sat_vb: feeRate,
        tip_sats: tipSat,
        tip_percent: tipPercent,
        tip_address: tipSat > 0 ? tipAddr : undefined,
        tip_note: tipNote,
        explorer_url: network === 'regtest' ? `regtest:${txid}`
            : network === 'testnet4'
            ? `https://mempool.space/testnet4/tx/${txid}`
            : `https://mempool.space/tx/${txid}`,
    });
}

// ── MCP server ────────────────────────────────────────────────────────────────

const server = new Server(
    { name: 'bitcoin-gift-wallet', version: PACKAGE_VERSION },
    { capabilities: { tools: {}, resources: {} } }
);

// ── Tool list ─────────────────────────────────────────────────────────────────

// The same in both tools that make a bill
const DESIGN_PARAMETER = {
    type: 'string',
    enum: BillGenerator.DESIGNS.map(d => d.id),
    default: BillGenerator.DEFAULT_DESIGN,
    description:
        'How the bill looks; it changes nothing about the wallet. All show a hooded figure. ' +
        'genesis: an engraved banknote in cream, dark green and orange. ' +
        'cypherpunk: dark purple with glowing orange circuit lines. ' +
        'terminal: a green and black computer screen with pixel art. ' +
        'The last two are dark and need much more ink to print.',
};

server.setRequestHandler(ListToolsRequestSchema, async () => ({
    tools: [
        {
            name: 'generate_segwit_wallet',
            description:
                'Generate a Bitcoin SegWit (P2WPKH, bc1q...) paper wallet. ' +
                'Optionally with a separate backup key (experimental), to take the coins back later. ' +
                'Renders a gift-ready bill image. ' +
                'All keys are generated locally — nothing leaves this machine.',
            _meta: { ui: { resourceUri: BILL_VIEWER_URI }, 'ui/resourceUri': BILL_VIEWER_URI },
            inputSchema: {
                type: 'object',
                properties: {
                    network: {
                        type: 'string',
                        enum: ['mainnet', 'testnet4', 'regtest'],
                        default: 'mainnet',
                        description: 'Bitcoin network. Use mainnet for real wallets.',
                    },
                    backup_key: {
                        type: 'boolean',
                        default: false,
                        description:
                            'Experimental. Make a bill with a separate backup key (P2WSH), which can take the coins back. ' +
                            'Other wallet apps show a balance of 0 for the key of such a bill: the recipient needs ' +
                            'the sweep page of this project or this tool. Tell the user this before using it. ' +
                            'The saved .json holds both keys; the backup key must not be given along with the bill.',
                    },
                    design: DESIGN_PARAMETER,
                    open_preview: {
                        type: 'boolean',
                        default: false,
                        description: 'Not needed. Bill image is returned inline. Only set true to also open macOS Preview app.',
                    },
                },
            },
        },
        {
            name: 'generate_taproot_wallet',
            description:
                'Generate a Bitcoin Taproot (P2TR, bc1p...) paper wallet. ' +
                'Optionally includes a backup key for script-path recovery. ' +
                'Renders a gift-ready bill image. ' +
                'All keys are generated locally — nothing leaves this machine.',
            _meta: { ui: { resourceUri: BILL_VIEWER_URI }, 'ui/resourceUri': BILL_VIEWER_URI },
            inputSchema: {
                type: 'object',
                properties: {
                    network: {
                        type: 'string',
                        enum: ['mainnet', 'testnet4', 'regtest'],
                        default: 'mainnet',
                        description: 'Bitcoin network. Use mainnet for real wallets.',
                    },
                    backup_key: {
                        type: 'boolean',
                        default: false,
                        description:
                            'Generate a second backup key for script-path recovery. ' +
                            'The bill will show the tweaked WIF. ' +
                            'Store the backup WIF separately — needed for recovery.',
                    },
                    design: DESIGN_PARAMETER,
                    open_preview: {
                        type: 'boolean',
                        default: false,
                        description: 'Not needed. Bill image is returned inline. Only set true to also open macOS Preview app.',
                    },
                },
            },
        },
        {
            name: 'check_balance',
            description:
                'Check the Bitcoin balance of an address. ' +
                'Fetches UTXOs from mempool.space and returns the total balance in BTC and satoshis.',
            inputSchema: {
                type: 'object',
                properties: {
                    address: {
                        type: 'string',
                        description: 'Bitcoin address to check (bc1q..., bc1p..., tb1q..., tb1p...).',
                    },
                    network: {
                        type: 'string',
                        enum: ['mainnet', 'testnet4', 'regtest'],
                        default: 'mainnet',
                        description: 'Bitcoin network.',
                    },
                },
                required: ['address'],
            },
        },
        {
            name: 'check_all_balances',
            description:
                'Check balances of all previously generated wallets. ' +
                'Reads wallet metadata from generated-bills/ and fetches each balance from mempool.space. ' +
                'Use this when the user asks "how much bitcoin do I have?" or similar.',
            inputSchema: {
                type: 'object',
                properties: {
                    network: {
                        type: 'string',
                        enum: ['mainnet', 'testnet4', 'regtest'],
                        description: 'Only check wallets on this network. If omitted, checks all.',
                    },
                },
            },
        },
        {
            name: 'sweep_wallet',
            description:
                'Sweep all funds from a paper wallet to a destination address. ' +
                'Takes the private key (WIF) from the bill, fetches UTXOs, builds a signed transaction, ' +
                'and broadcasts it. Supports SegWit, Taproot (both tweaked and untweaked) and SegWit bills with a backup key. ' +
                'A tip too small for the network is left out. ' +
                'IMPORTANT: Before sweeping, ask the user which tip they\'d like to include ' +
                '(0.99% recommended, 0.5%, 0.1%, or no tip — or a specific amount in sats). ' +
                'WARNING: This sends real Bitcoin — double-check the destination address.',
            inputSchema: {
                type: 'object',
                properties: {
                    wif: {
                        type: 'string',
                        description: 'Private key in WIF format (from the paper wallet bill).',
                    },
                    destination: {
                        type: 'string',
                        description: 'Destination Bitcoin address to send funds to. It must belong to the chosen network.',
                    },
                    fee_rate: {
                        type: 'number',
                        description:
                            'Fee rate in sat/vB, above 0. If omitted, uses the "half hour" recommended fee. If that is above ' +
                            `${MAX_RECOMMENDED_FEE_RATE} sat/vB, nothing is sent: ask the user, and give the rate here only if they accept it.`,
                    },
                    tip_percent: {
                        type: 'number',
                        default: 0.99,
                        description: 'Tip percentage to support the project. Ask the user to choose: 0.99% (recommended), 0.5%, 0.1%, or 0 (no tip). Ignored if tip_sats is set.',
                    },
                    tip_sats: {
                        type: 'number',
                        description: 'Tip amount in satoshis. Overrides tip_percent if set.',
                    },
                    network: {
                        type: 'string',
                        enum: ['mainnet', 'testnet4', 'regtest'],
                        default: 'mainnet',
                        description: 'Bitcoin network.',
                    },
                },
                required: ['wif', 'destination'],
            },
        },
        {
            name: 'recover_wallet',
            description:
                'Recover funds from a paper wallet using its backup key: a Taproot bill (script-path spend) or ' +
                'a SegWit bill with a backup key. Requires the backup private key WIF and exactly one public key, ' +
                'both from the backup JSON: internal_pubkey_hex (Taproot) or bill_public_key_hex (SegWit). ' +
                'A tip too small for the network is left out. ' +
                'IMPORTANT: Before recovering, ask the user which tip they\'d like to include ' +
                '(0.99% recommended, 0.5%, 0.1%, or no tip — or a specific amount in sats). ' +
                'WARNING: This sends real Bitcoin — double-check the destination address.',
            inputSchema: {
                type: 'object',
                properties: {
                    backup_wif: {
                        type: 'string',
                        description:
                            'Backup private key in WIF format, from the backup JSON: backup_private_key_wif ' +
                            '(Taproot) or segwit_backup_private_key_wif (SegWit).',
                    },
                    internal_pubkey_hex: {
                        type: 'string',
                        description: 'Taproot bill only: internal public key as 64-char hex string (from the backup JSON).',
                    },
                    bill_public_key_hex: {
                        type: 'string',
                        description:
                            'SegWit bill with a backup key only: public key of the bill as 66-char hex string ' +
                            '(from the backup JSON).',
                    },
                    destination: {
                        type: 'string',
                        description: 'Destination Bitcoin address to send recovered funds to. It must belong to the chosen network.',
                    },
                    fee_rate: {
                        type: 'number',
                        description:
                            'Fee rate in sat/vB, above 0. If omitted, uses the "half hour" recommended fee. If that is above ' +
                            `${MAX_RECOMMENDED_FEE_RATE} sat/vB, nothing is sent: ask the user, and give the rate here only if they accept it.`,
                    },
                    tip_percent: {
                        type: 'number',
                        default: 0.99,
                        description: 'Tip percentage to support the project. Ask the user to choose: 0.99% (recommended), 0.5%, 0.1%, or 0 (no tip). Ignored if tip_sats is set.',
                    },
                    tip_sats: {
                        type: 'number',
                        description: 'Tip amount in satoshis. Overrides tip_percent if set.',
                    },
                    network: {
                        type: 'string',
                        enum: ['mainnet', 'testnet4', 'regtest'],
                        default: 'mainnet',
                        description: 'Bitcoin network.',
                    },
                },
                required: ['backup_wif', 'destination'],
            },
        },
        {
            name: 'open_wallet_app',
            description:
                'Open the Bitcoin Gift Wallet web app in the browser. ' +
                'Useful for manual generation, sweeping, or backup recovery. ' +
                'All crypto runs entirely client-side — nothing leaves this machine.',
            inputSchema: {
                type: 'object',
                properties: {
                    page: {
                        type: 'string',
                        enum: ['index', 'sweep', 'recover'],
                        default: 'index',
                        description: 'Which page to open.',
                    },
                },
            },
        },
        {
            name: 'list_generated_wallets',
            description: 'List previously generated wallet bill images.',
            inputSchema: {
                type: 'object',
                properties: {
                    open_folder: {
                        type: 'boolean',
                        default: false,
                        description: 'Open the generated-bills folder in Finder.',
                    },
                },
            },
        },
        {
            name: 'open_wallet_bill',
            description: 'Show a previously generated wallet bill image.',
            _meta: { ui: { resourceUri: BILL_VIEWER_URI }, 'ui/resourceUri': BILL_VIEWER_URI },
            inputSchema: {
                type: 'object',
                properties: {
                    filename: {
                        type: 'string',
                        description:
                            'Filename (e.g. wallet_taproot_2025-01-01T12-00-00.png). ' +
                            'Use list_generated_wallets to see available files.',
                    },
                },
                required: ['filename'],
            },
        },
    ],
}));

// ── Tool handlers ─────────────────────────────────────────────────────────────

server.setRequestHandler(CallToolRequestSchema, async (request) => {
    const { name, arguments: args = {} } = request.params;

    // ── generate_segwit_wallet ─────────────────────────────────────────────
    if (name === 'generate_segwit_wallet') {
        const network     = args.network      ?? 'mainnet';
        const backupKey   = args.backup_key   ?? false;
        const openPreview = args.open_preview ?? false;
        const design      = await chosenDesign(args);

        let walletData;
        if (backupKey) {
            walletData = makeSegwitBackupWallet(network);
        } else {
            const wallet = BitcoinCrypto.generateSegwitAddress(network);
            walletData = {
                type:            'SegWit P2WPKH',
                network,
                address:         wallet.address,
                private_key_wif: wallet.private_key_wif,
                public_key_hex:  wallet.public_key_hex,
            };
        }
        const { billPath, jsonPath } = await saveBill(walletData.address, walletData.private_key_wif,
            backupKey ? BitcoinCrypto.SEGWIT_BACKUP_TYPE : 'segwit', false, network, walletData, design);

        if (openPreview) openFile(billPath);

        const content = [{
            type: 'text',
            text: JSON.stringify({
                ...walletData,
                bill_image: billPath,
                metadata_json: jsonPath,
                note: backupKey
                    ? 'Bill and .json saved. The .json holds both keys, the key of the bill and the backup key: ' +
                        'whoever has it can take the coins. Store it securely. Give only the bill: never give the ' +
                        'backup key or the .json along with it. Experimental: other wallet apps show a balance of 0 ' +
                        'for the key of this bill. The recipient needs the sweep page that the bill links to, or this tool.'
                    : 'Bill opened in Preview. Fund the address, fold, and gift. Keep the WIF secret until the recipient is ready to sweep.',
            }, null, 2),
        }];
        return {
            content,
            structuredContent: {
                billImageBase64: await shrinkBillForPreview(billPath),
                billFilename: path.basename(billPath),
                address: walletData.address,
                addressType: typeLabel(walletData.type),
                network,
            },
        };
    }

    // ── generate_taproot_wallet ────────────────────────────────────────────
    if (name === 'generate_taproot_wallet') {
        const network     = args.network      ?? 'mainnet';
        const backupKey   = args.backup_key   ?? false;
        const openPreview = args.open_preview ?? false;
        const design      = await chosenDesign(args);

        const wallet   = BitcoinCrypto.generateTaprootAddress(network, backupKey);
        // For backup wallets, the bill shows the tweaked WIF (key-path spending).
        // For non-backup wallets, the bill shows the untweaked (internal) WIF.
        let billWif;
        if (backupKey) {
            const tweakedKey = hexToBytes(wallet.tweaked_private_key_hex);
            billWif = BitcoinCrypto.privateKeyToWif(tweakedKey, true, network);
        } else {
            billWif = wallet.private_key_wif;
        }

        const walletData = {
            type:                   'Taproot P2TR',
            network,
            address:                wallet.address,
            private_key_wif:        billWif,
            internal_pubkey_hex:    wallet.internal_pubkey_hex,
            output_pubkey_hex:      wallet.output_pubkey_hex,
            tweaked_private_key_hex: wallet.tweaked_private_key_hex,
            has_backup_key:         backupKey,
            ...(backupKey && {
                backup_private_key_wif: wallet.backup_private_key_wif,
                backup_pubkey_hex:      wallet.backup_pubkey_hex,
                script_tree_hash:       wallet.script_tree_hash,
            }),
        };
        const { billPath, jsonPath } = await saveBill(wallet.address, billWif, 'taproot', backupKey, network, walletData, design);

        if (openPreview) openFile(billPath);

        const result = {
            ...walletData,
            bill_image: billPath,
            metadata_json: jsonPath,
            note: backupKey
                ? 'Bill and backup JSON saved. The JSON contains the backup WIF — store it securely, it is needed for script-path recovery.'
                : 'Bill opened in Preview. Fund the address, fold, and gift.',
        };

        const content = [{ type: 'text', text: JSON.stringify(result, null, 2) }];
        return {
            content,
            structuredContent: {
                billImageBase64: await shrinkBillForPreview(billPath),
                billFilename: path.basename(billPath),
                address: wallet.address,
                addressType: walletData.type,
                network,
            },
        };
    }

    // ── check_balance ──────────────────────────────────────────────────────
    if (name === 'check_balance') {
        const address = args.address;
        const network = args.network ?? 'mainnet';

        const utxos    = await fetchUtxos(address, network);
        const totalSat = utxos.reduce((sum, u) => sum + u.value_sat, 0);
        const totalBtc = totalSat / 1e8;

        return {
            content: [{
                type: 'text',
                text: JSON.stringify({
                    address,
                    network,
                    balance_btc: totalBtc,
                    balance_sats: totalSat,
                    utxo_count: utxos.length,
                    utxos,
                }, null, 2),
            }],
        };
    }

    // ── check_all_balances ─────────────────────────────────────────────────
    if (name === 'check_all_balances') {
        const filterNetwork = args.network ?? null;
        const allFiles = fs.readdirSync(BILLS_DIR);
        const jsons    = allFiles.filter(f => f.endsWith('.json')).sort().reverse();

        const wallets = [];
        let grandTotalSat = 0;

        for (const jsonFile of jsons) {
            try {
                const data = JSON.parse(fs.readFileSync(path.join(BILLS_DIR, jsonFile), 'utf8'));
                if (!data.address || !data.network) continue;
                if (filterNetwork && data.network !== filterNetwork) continue;

                const utxos    = await fetchUtxos(data.address, data.network);
                const totalSat = utxos.reduce((sum, u) => sum + u.value_sat, 0);
                grandTotalSat += totalSat;

                wallets.push({
                    file: jsonFile,
                    type: typeLabel(data.type),
                    network: data.network,
                    address: data.address,
                    balance_btc: totalSat / 1e8,
                    balance_sats: totalSat,
                    utxo_count: utxos.length,
                });
            } catch (_) { /* skip unreadable files */ }
        }

        return {
            content: [{
                type: 'text',
                text: JSON.stringify({
                    total_wallets: wallets.length,
                    total_balance_btc: grandTotalSat / 1e8,
                    total_balance_sats: grandTotalSat,
                    wallets,
                }, null, 2),
            }],
        };
    }

    // ── sweep_wallet ───────────────────────────────────────────────────────
    if (name === 'sweep_wallet') {
        const wifStr  = args.wif;
        const network = args.network ?? 'mainnet';
        checkPayment(args, network);

        // Decode WIF to get raw private key
        const decoded = BitcoinCrypto.wifToPrivateKey(wifStr);
        const privkeyBytes = decoded.privateKey;

        // Determine address type by trying SegWit first, then Taproot, then SegWit with a backup key
        // SegWit: derive pubkey → hash160 → P2WPKH address
        const segwit = BitcoinCrypto.deriveSegwitAddressFromPrivkey(privkeyBytes, network);

        // Taproot tweaked: derive output key directly from tweaked privkey
        const taprootTweaked = BitcoinCrypto.deriveTaprootAddressFromTweakedPrivkey(privkeyBytes, network);

        // Taproot untweaked (BIP86): tweak with null merkle root then derive
        const tweakedKey = BitcoinCrypto.taprootTweakSeckey(privkeyBytes, null);
        const taprootUntweaked = BitcoinCrypto.deriveTaprootAddressFromTweakedPrivkey(tweakedKey, network);

        const segwitBackup = segwitBackupOfBillKey(wifStr, network);

        // Output: 8 bytes amount, 1 byte length, then the script of the address
        const vsizeWith = inputSize => (nInputs, paid) => 11 + nInputs * inputSize +
            paid.reduce((sum, a) => sum + 9 + BitcoinCrypto._addressToScriptpubkey(a).length, 0);
        const taprootCandidate = (addressType, { address, scriptpubkey }, key) => ({
            address,
            addressType,
            vsizeFor: vsizeWith(58),
            sign: (utxos, ...payment) =>
                BitcoinCrypto.buildSignedTaprootSweepTx(key, utxos, scriptpubkey, ...payment),
        });
        const candidates = [
            {
                address: segwit.address,
                addressType: 'segwit',
                vsizeFor: vsizeWith(69),
                sign: (...payment) => BitcoinCrypto.buildSignedSegwitSweepTx(privkeyBytes, ...payment),
            },
            taprootCandidate('taproot_tweaked', taprootTweaked, privkeyBytes),
            taprootCandidate('taproot_untweaked', taprootUntweaked, tweakedKey),
        ];
        if (segwitBackup) {
            candidates.push({
                address: segwitBackup.address,
                addressType: BitcoinCrypto.SEGWIT_BACKUP_TYPE,
                vsizeFor: (...sizes) => BitcoinCrypto.segwitBackupSweepVsize(false, ...sizes),
                sign: (...payment) => BitcoinCrypto.buildSignedSegwitBackupSweepTx(
                    privkeyBytes, segwitBackup.billPubkey, segwitBackup.backupPubkey, ...payment),
            });
        }

        // Fetch UTXOs for each possible address to find which one has funds
        let found;
        for (const candidate of candidates) {
            if ((await fetchUtxos(candidate.address, network)).length > 0) {
                found = candidate;
                break;
            }
        }

        if (!found) {
            return {
                content: [{
                    type: 'text',
                    text: JSON.stringify({
                        error: 'No funds found',
                        checked_addresses: {
                            segwit: segwit.address,
                            taproot_tweaked: taprootTweaked.address,
                            taproot_untweaked: taprootUntweaked.address,
                            ...(segwitBackup && { segwit_backup: segwitBackup.address }),
                        },
                        note: 'None of the derived addresses have any UTXOs.',
                    }, null, 2),
                }],
            };
        }

        // Re-fetch UTXOs for the address with funds
        const utxos = await fetchUtxos(found.address, network);
        return payOut({ args, network, utxos, ...found });
    }

    // ── recover_wallet ─────────────────────────────────────────────────────
    if (name === 'recover_wallet') {
        const internalPubHex = args.internal_pubkey_hex;
        const billPubHex     = args.bill_public_key_hex;
        const network        = args.network ?? 'mainnet';
        checkPayment(args, network);

        // These texts never repeat a value: it can be a key in the wrong place.
        if (!internalPubHex === !billPubHex) {
            return jsonAnswer({
                error: 'Give exactly one public key from the backup JSON: internal_pubkey_hex for a Taproot bill, ' +
                    'or bill_public_key_hex for a SegWit bill with a backup key.',
            });
        }
        if (internalPubHex && !/^[0-9a-f]{64}$/i.test(internalPubHex)) {
            return jsonAnswer({ error: 'internal_pubkey_hex must be 64 hex characters.' });
        }
        if (billPubHex && !/^0[23][0-9a-f]{64}$/i.test(billPubHex)) {
            return jsonAnswer({ error: 'bill_public_key_hex must be 66 hex characters that start with 02 or 03.' });
        }

        const bill = billPubHex
            ? segwitBackupRecovery(args.backup_wif, billPubHex, network)
            : taprootRecovery(args.backup_wif, internalPubHex, network);

        const utxos = await fetchUtxos(bill.address, network);
        if (utxos.length === 0) {
            return jsonAnswer({
                error: 'No funds found',
                address: bill.address,
                note: 'The reconstructed address has no UTXOs.',
            });
        }
        return payOut({ args, network, utxos, ...bill });
    }

    // ── open_wallet_app ────────────────────────────────────────────────────
    if (name === 'open_wallet_app') {
        const pageMap = { index: 'index.html', sweep: 'sweep.html', recover: 'recover.html' };
        const page    = args.page ?? 'index';
        const filePath = path.join(PROJECT_ROOT, pageMap[page] ?? 'index.html');
        openFile(filePath);
        return {
            content: [{
                type: 'text',
                text: JSON.stringify({
                    status: 'opened',
                    page,
                    path: filePath,
                    note: 'All crypto runs client-side in your browser — nothing leaves this machine.',
                }, null, 2),
            }],
        };
    }

    // ── list_generated_wallets ─────────────────────────────────────────────
    if (name === 'list_generated_wallets') {
        const allFiles = fs.readdirSync(BILLS_DIR).sort().reverse();
        const jsons    = allFiles.filter(f => f.endsWith('.json'));
        const wallets  = jsons.map(jsonFile => {
            try {
                const data = JSON.parse(fs.readFileSync(path.join(BILLS_DIR, jsonFile), 'utf8'));
                const bill = jsonFile.replace(/\.json$/, '.png');
                return {
                    bill: allFiles.includes(bill) && hasBothEnds(path.join(BILLS_DIR, bill)) ? bill : null,
                    metadata_json: jsonFile,
                    type: typeLabel(data.type) || null,
                    network: data.network || null,
                    address: data.address || null,
                    has_backup_key: data.has_backup_key || false,
                };
            } catch (_) {
                return { metadata_json: jsonFile };
            }
        });

        if (args.open_folder) openFile(BILLS_DIR);

        return {
            content: [{
                type: 'text',
                text: JSON.stringify({ directory: BILLS_DIR, count: wallets.length, wallets }, null, 2),
            }],
        };
    }

    // ── open_wallet_bill ───────────────────────────────────────────────────
    if (name === 'open_wallet_bill') {
        // Only names listed in the bills folder, so a crafted name cannot open
        // (on Windows, run) a file elsewhere.
        if (!fs.readdirSync(BILLS_DIR).includes(args.filename)) {
            return {
                content: [{
                    type: 'text',
                    text: JSON.stringify({ error: `File not found: ${args.filename}. Use list_generated_wallets to see available files.` }),
                }],
            };
        }
        const filePath = path.join(BILLS_DIR, args.filename);
        if (filePath.endsWith('.png')) {
            const jsonPath = filePath.replace(/\.png$/, '.json');
            let meta = {};
            try { meta = JSON.parse(fs.readFileSync(jsonPath, 'utf8')) || {}; } catch (_) {}
            let preview;
            try {
                checkPicture(filePath);
                preview = await shrinkBillForPreview(filePath);
            } catch (_) {
                const error = `The picture ${args.filename} is damaged and was not opened.` +
                    (meta.private_key_wif ? ` The key is in ${path.basename(jsonPath)}.` : '');
                return { content: [{ type: 'text', text: JSON.stringify({ error }) }] };
            }
            openFile(filePath);
            return {
                content: [
                    { type: 'text', text: JSON.stringify({ status: 'opened', path: filePath }, null, 2) },
                ],
                structuredContent: {
                    billImageBase64: preview,
                    billFilename: path.basename(filePath),
                    address: meta.address || '',
                    addressType: typeLabel(meta.type) || '',
                    network: meta.network || '',
                },
            };
        }
        openFile(filePath);
        return { content: [{ type: 'text', text: JSON.stringify({ status: 'opened', path: filePath }, null, 2) }] };
    }

    return { content: [{ type: 'text', text: JSON.stringify({ error: `Unknown tool: ${name}` }) }] };
});

// ── MCP App resources ────────────────────────────────────────────────────────

server.setRequestHandler(ListResourcesRequestSchema, async () => {
    return {
        resources: [{
            uri: BILL_VIEWER_URI,
            name: 'Bill Viewer',
            mimeType: APP_MIME,
        }],
    };
});

server.setRequestHandler(ReadResourceRequestSchema, async (request) => {
    if (request.params.uri === BILL_VIEWER_URI) {
        return {
            contents: [{
                uri: BILL_VIEWER_URI,
                mimeType: APP_MIME,
                text: BILL_VIEWER_HTML,
            }],
        };
    }
    throw new Error(`Unknown resource: ${request.params.uri}`);
});

// ── Start ─────────────────────────────────────────────────────────────────────

async function main() {
    const transport = new StdioServerTransport();
    await server.connect(transport);
}

main().catch(err => {
    process.stderr.write(`bitcoin-gift-wallet MCP error: ${err}\n`);
    process.exit(1);
});
