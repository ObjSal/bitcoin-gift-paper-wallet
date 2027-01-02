#!/usr/bin/env node
/**
 * End-to-end MCP server tests with regtest.
 *
 * Starts a regtest bitcoind + HTTP server, then exercises the full MCP flow:
 *   Test 1: SegWit generate → fund → balance → sweep (default 0.99% tip)
 *   Test 2: Taproot+backup generate → fund → sweep (no tip) → recover (0.5% tip)
 *   Test 3: SegWit sweep with tip_sats (fixed 50k sats)
 *   Test 4: Taproot recover with tip_sats (fixed 25k sats)
 *   Tests 5 to 10: several coins (SegWit, Taproot without and with a backup key, its
 *           recovery, SegWit with a backup key, its recovery), each address filled and emptied twice
 *   Test 11: check_all_balances across all regtest wallets
 *   Tests 12 to 17: the fee rate of a sweep and of a recovery of the same kinds, to each kind
 *           of address, read from the node, and the witness of a SegWit bill with a backup key
 *   Test 18: the smallest tip and the smallest rest that the node accepts
 *
 * Requires: Bitcoin Core (bitcoind + bitcoin-cli) in PATH, npm install in mcp/.
 *
 * Usage:
 *     node tests/test_mcp_e2e.js
 */

'use strict';

const fs    = require('fs');
const os    = require('os');
const path  = require('path');
const http  = require('http');
const { execFileSync, execSync, spawn } = require('child_process');

const SDK_ROOT = path.join(__dirname, '..', 'mcp', 'node_modules', '@modelcontextprotocol', 'sdk', 'dist', 'cjs');
const { Client }               = require(path.join(SDK_ROOT, 'client', 'index.js'));
const { StdioClientTransport } = require(path.join(SDK_ROOT, 'client', 'stdio.js'));

const PROJECT_ROOT = path.resolve(__dirname, '..');
const BitcoinCrypto = require(path.join(PROJECT_ROOT, 'js', 'bitcoin_crypto.js'));
// MCP_BUNDLE_DIR: test an unpacked .mcpb instead. It saves bills in the home folder, so that gets an empty one.
const BUNDLE_DIR   = process.env.MCP_BUNDLE_DIR;
const SERVER_PATH  = BUNDLE_DIR ? path.resolve(BUNDLE_DIR, 'server', 'index.js')
    : path.join(PROJECT_ROOT, 'mcp', 'mcp_server.js');
if (BUNDLE_DIR) {
    process.env.HOME = process.env.USERPROFILE = fs.mkdtempSync(path.join(os.tmpdir(), 'mcpb-home-'));
}

// Guards against tests silently not running. Update when adding or removing one.
const EXPECTED_TESTS = 18;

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

// ── HTTP helper ──────────────────────────────────────────────────────────────

function httpPost(url, payload) {
    return new Promise((resolve, reject) => {
        const u = new URL(url);
        const data = JSON.stringify(payload);
        const req = http.request({
            hostname: u.hostname,
            port: u.port,
            path: u.pathname,
            method: 'POST',
            headers: { 'Content-Type': 'application/json', 'Content-Length': Buffer.byteLength(data) },
        }, res => {
            let body = '';
            res.on('data', chunk => body += chunk);
            res.on('end', () => {
                try { resolve(JSON.parse(body)); }
                catch (_) { reject(new Error(`Bad JSON: ${body}`)); }
            });
        });
        req.on('error', reject);
        req.write(data);
        req.end();
    });
}

// ── Regtest server (Python) ──────────────────────────────────────────────────

function findFreePort() {
    return new Promise((resolve, reject) => {
        const srv = require('net').createServer();
        srv.listen(0, '127.0.0.1', () => {
            const port = srv.address().port;
            srv.close(() => resolve(port));
        });
        srv.on('error', reject);
    });
}

function startRegtestServer(port) {
    const proc = spawn('python3', [
        path.join(PROJECT_ROOT, 'server', 'server.py'),
        String(port), '--regtest',
    ], {
        cwd: PROJECT_ROOT,
        stdio: ['ignore', 'pipe', 'pipe'],
    });

    // Drain stdout/stderr to prevent pipe buffer deadlock
    proc.stdout.on('data', () => {});
    proc.stderr.on('data', () => {});

    return proc;
}

async function waitForServer(baseUrl, timeoutMs = 60000) {
    const deadline = Date.now() + timeoutMs;
    while (Date.now() < deadline) {
        try {
            const resp = await fetch(`${baseUrl}/api/health`, { signal: AbortSignal.timeout(2000) });
            if (resp.ok) {
                const data = await resp.json();
                if (data.regtest) return;
            }
        } catch (_) {}
        await new Promise(r => setTimeout(r, 1000));
    }
    throw new Error('Regtest server failed to start');
}

// ── Main ─────────────────────────────────────────────────────────────────────

async function main() {
    console.log('============================================================');
    console.log('E2E MCP Server Tests (regtest)');
    console.log('============================================================');

    // Check prerequisites
    try {
        execSync('which bitcoind', { stdio: 'ignore' });
        execSync('which bitcoin-cli', { stdio: 'ignore' });
    } catch (_) {
        console.log('ERROR: bitcoind/bitcoin-cli not found. Install Bitcoin Core.');
        process.exit(1);
    }

    const port = await findFreePort();
    const baseUrl = `http://127.0.0.1:${port}`;
    let serverProc = null;
    let client = null;
    const generatedFiles = [];

    try {
        // Start regtest server
        console.log(`\n  Starting regtest server on port ${port}...`);
        serverProc = startRegtestServer(port);
        await waitForServer(baseUrl);
        console.log('  Regtest server ready.');

        // Connect MCP client with REGTEST_SERVER_URL
        const transport = new StdioClientTransport({
            command: 'node',
            args: [SERVER_PATH],
            cwd: PROJECT_ROOT,
            env: { ...process.env, REGTEST_SERVER_URL: baseUrl },
        });
        client = new Client({ name: 'e2e-test', version: '1.0.0' });
        await client.connect(transport);
        console.log('  MCP client connected.\n');

        // ── Test 1: SegWit generate + fund + check_balance + sweep ────────

        try {
            console.log('--- Test 1: SegWit generate → fund → balance → sweep ---');

            // Generate
            const gen = await callToolJSON(client, 'generate_segwit_wallet', {
                network: 'regtest', open_preview: false,
            });
            assert(gen.address.startsWith('bcrt1q'), `Bad address: ${gen.address}`);
            generatedFiles.push(gen.bill_image, gen.metadata_json);
            console.log(`  Generated: ${gen.address}`);

            // Fund via faucet
            const fund = await httpPost(`${baseUrl}/api/faucet`, {
                address: gen.address, amount: 1.0,
            });
            assert(fund.success || fund.txid, `Faucet failed: ${JSON.stringify(fund)}`);
            console.log(`  Funded: 1.0 BTC`);

            // Check balance
            const bal = await callToolJSON(client, 'check_balance', {
                address: gen.address, network: 'regtest',
            });
            assert(bal.balance_sats === 100_000_000, `Expected 1 BTC, got ${bal.balance_sats} sats`);
            assert(bal.utxo_count === 1, `Expected 1 UTXO, got ${bal.utxo_count}`);
            console.log(`  Balance: ${bal.balance_sats} sats (${bal.utxo_count} UTXO)`);

            // Generate a destination address
            const dest = await callToolJSON(client, 'generate_segwit_wallet', {
                network: 'regtest', open_preview: false,
            });
            generatedFiles.push(dest.bill_image, dest.metadata_json);

            // Sweep
            // Sweep with default tip (0.99%)
            const sweep = await callToolJSON(client, 'sweep_wallet', {
                wif: gen.private_key_wif,
                destination: dest.address,
                fee_rate: 2,
                network: 'regtest',
            });
            assert(sweep.status === 'broadcast', `Sweep failed: ${JSON.stringify(sweep)}`);
            assert(sweep.txid, 'Missing txid');
            assert(sweep.amount_sats > 0, `Bad amount: ${sweep.amount_sats}`);
            assert(sweep.tip_percent === 0.99, `Expected tip_percent 0.99, got ${sweep.tip_percent}`);
            assert(sweep.tip_sats === Math.floor(100_000_000 * 0.99 / 100),
                `Expected tip ${Math.floor(100_000_000 * 0.99 / 100)}, got ${sweep.tip_sats}`);
            assert(sweep.tip_address, 'Missing tip_address');
            console.log(`  Swept: ${sweep.amount_sats} sats, fee=${sweep.fee_sats}, tip=${sweep.tip_sats}, txid=${sweep.txid.slice(0, 16)}...`);

            // Verify fee chain: total = amount + fee + tip
            assert(sweep.amount_sats + sweep.fee_sats + sweep.tip_sats === 100_000_000,
                `Fee chain mismatch: ${sweep.amount_sats} + ${sweep.fee_sats} + ${sweep.tip_sats} != 100M`);

            // Verify source is now empty
            const balAfter = await callToolJSON(client, 'check_balance', {
                address: gen.address, network: 'regtest',
            });
            assert(balAfter.balance_sats === 0, `Source should be empty, got ${balAfter.balance_sats}`);

            // Verify destination has funds
            const balDest = await callToolJSON(client, 'check_balance', {
                address: dest.address, network: 'regtest',
            });
            assert(balDest.balance_sats === sweep.amount_sats,
                `Dest balance ${balDest.balance_sats} != swept ${sweep.amount_sats}`);
            console.log(`  Verified: source=0, dest=${balDest.balance_sats} sats`);

            pass('SegWit: generate → fund → balance → sweep (with tip) → verify');
        } catch (e) { fail('SegWit E2E', e.message); }

        // ── Test 2: Taproot+backup generate + fund + sweep + recover ──────

        try {
            console.log('\n--- Test 2: Taproot+backup generate → fund → sweep → recover ---');

            // Generate wallet with backup key
            const gen = await callToolJSON(client, 'generate_taproot_wallet', {
                network: 'regtest', backup_key: true, open_preview: false,
            });
            assert(gen.address.startsWith('bcrt1p'), `Bad address: ${gen.address}`);
            assert(gen.has_backup_key === true, 'Missing backup key');
            assert(gen.backup_private_key_wif, 'Missing backup WIF');
            assert(gen.internal_pubkey_hex, 'Missing internal pubkey');
            generatedFiles.push(gen.bill_image, gen.metadata_json);
            const addr1 = gen.address;
            console.log(`  Generated: ${addr1} (with backup)`);

            // Fund
            await httpPost(`${baseUrl}/api/faucet`, { address: addr1, amount: 1.0 });
            console.log('  Funded: 1.0 BTC');

            // Generate destination for sweep
            const dest1 = await callToolJSON(client, 'generate_taproot_wallet', {
                network: 'regtest', backup_key: true, open_preview: false,
            });
            generatedFiles.push(dest1.bill_image, dest1.metadata_json);
            const addr2 = dest1.address;

            // Sweep with no tip (key-path using tweaked WIF from bill)
            const sweep = await callToolJSON(client, 'sweep_wallet', {
                wif: gen.private_key_wif,
                destination: addr2,
                fee_rate: 2,
                tip_percent: 0,
                network: 'regtest',
            });
            assert(sweep.status === 'broadcast', `Sweep failed: ${JSON.stringify(sweep)}`);
            assert(sweep.address_type === 'taproot_tweaked', `Expected taproot_tweaked, got ${sweep.address_type}`);
            assert(sweep.tip_sats === 0, `Expected no tip, got ${sweep.tip_sats}`);
            assert(sweep.tip_percent === 0, `Expected tip_percent 0, got ${sweep.tip_percent}`);
            console.log(`  Swept: ${sweep.amount_sats} sats (${sweep.address_type}, no tip), txid=${sweep.txid.slice(0, 16)}...`);

            // Generate destination for recovery
            const dest2 = await callToolJSON(client, 'generate_segwit_wallet', {
                network: 'regtest', open_preview: false,
            });
            generatedFiles.push(dest2.bill_image, dest2.metadata_json);
            const addr3 = dest2.address;

            // Recover with 0.5% tip (script-path using backup key)
            const recover = await callToolJSON(client, 'recover_wallet', {
                backup_wif: dest1.backup_private_key_wif,
                internal_pubkey_hex: dest1.internal_pubkey_hex,
                destination: addr3,
                fee_rate: 2,
                tip_percent: 0.5,
                network: 'regtest',
            });
            assert(recover.status === 'broadcast', `Recover failed: ${JSON.stringify(recover)}`);
            assert(recover.address_type === 'taproot_script_path', `Expected taproot_script_path, got ${recover.address_type}`);
            assert(recover.tip_percent === 0.5, `Expected tip_percent 0.5, got ${recover.tip_percent}`);
            assert(recover.tip_sats > 0, `Expected tip > 0, got ${recover.tip_sats}`);
            assert(recover.tip_address, 'Missing tip_address');
            console.log(`  Recovered: ${recover.amount_sats} sats, tip=${recover.tip_sats}, txid=${recover.txid.slice(0, 16)}...`);

            // Verify fee chain: swept_amount - recover_fee - recover_tip = final amount
            const sweptAmount = sweep.amount_sats;
            const expectedFinal = sweptAmount - recover.fee_sats - recover.tip_sats;
            assert(recover.amount_sats === expectedFinal,
                `Fee chain: expected ${expectedFinal}, got ${recover.amount_sats} ` +
                `(${sweptAmount} - ${recover.fee_sats} - ${recover.tip_sats})`);
            console.log(`  Fee chain: ${sweptAmount} - ${recover.fee_sats} - ${recover.tip_sats} = ${expectedFinal} ✓`);

            // Also verify full chain: 1 BTC - sweep_fee - recover_fee - recover_tip = final
            const fullChain = 100_000_000 - sweep.fee_sats - recover.fee_sats - recover.tip_sats;
            assert(recover.amount_sats === fullChain,
                `Full chain: expected ${fullChain}, got ${recover.amount_sats}`);
            console.log(`  Full chain: 100,000,000 - ${sweep.fee_sats} - ${recover.fee_sats} - ${recover.tip_sats} = ${fullChain} ✓`);

            // Verify final destination has the funds
            const balFinal = await callToolJSON(client, 'check_balance', {
                address: addr3, network: 'regtest',
            });
            assert(balFinal.balance_sats === expectedFinal,
                `Final balance ${balFinal.balance_sats} != expected ${expectedFinal}`);
            console.log(`  Verified: addr3 balance = ${balFinal.balance_sats} sats`);

            pass('Taproot+backup: generate → fund → sweep (no tip) → recover (0.5% tip) → verify');
        } catch (e) { fail('Taproot+backup E2E', e.message); }

        // ── Test 3: Sweep with tip_sats (fixed satoshi tip) ───────────────

        try {
            console.log('\n--- Test 3: SegWit sweep with tip_sats ---');

            // Generate and fund
            const gen = await callToolJSON(client, 'generate_segwit_wallet', {
                network: 'regtest', open_preview: false,
            });
            generatedFiles.push(gen.bill_image, gen.metadata_json);
            await httpPost(`${baseUrl}/api/faucet`, { address: gen.address, amount: 0.5 });
            console.log(`  Generated & funded: ${gen.address} (0.5 BTC)`);

            // Generate destination
            const dest = await callToolJSON(client, 'generate_segwit_wallet', {
                network: 'regtest', open_preview: false,
            });
            generatedFiles.push(dest.bill_image, dest.metadata_json);

            // Sweep with tip_sats = 50000 (fixed 50k sats)
            const tipAmount = 50000;
            const sweep = await callToolJSON(client, 'sweep_wallet', {
                wif: gen.private_key_wif,
                destination: dest.address,
                fee_rate: 2,
                tip_sats: tipAmount,
                network: 'regtest',
            });
            assert(sweep.status === 'broadcast', `Sweep failed: ${JSON.stringify(sweep)}`);
            assert(sweep.tip_sats === tipAmount,
                `Expected tip_sats ${tipAmount}, got ${sweep.tip_sats}`);
            assert(sweep.tip_percent === null,
                `Expected tip_percent null when using tip_sats, got ${sweep.tip_percent}`);
            assert(sweep.tip_address, 'Missing tip_address');
            console.log(`  Swept: ${sweep.amount_sats} sats, fee=${sweep.fee_sats}, tip=${sweep.tip_sats} (fixed sats)`);

            // Verify fee chain: 50M = amount + fee + tip
            assert(sweep.amount_sats + sweep.fee_sats + sweep.tip_sats === 50_000_000,
                `Fee chain: ${sweep.amount_sats} + ${sweep.fee_sats} + ${sweep.tip_sats} != 50M`);
            console.log(`  Fee chain: ${sweep.amount_sats} + ${sweep.fee_sats} + ${sweep.tip_sats} = 50,000,000 ✓`);

            // Verify tip address received exactly 50k sats
            const tipBal = await callToolJSON(client, 'check_balance', {
                address: sweep.tip_address, network: 'regtest',
            });
            // Tip address may have accumulated from Test 1, so check it has at least tipAmount
            assert(tipBal.balance_sats >= tipAmount,
                `Tip address balance ${tipBal.balance_sats} < expected ${tipAmount}`);
            console.log(`  Tip address balance: ${tipBal.balance_sats} sats (includes prior tips)`);

            pass('SegWit: sweep with tip_sats (fixed 50k sats)');
        } catch (e) { fail('Sweep with tip_sats', e.message); }

        // ── Test 4: Recover with tip_sats (fixed satoshi tip) ────────────

        try {
            console.log('\n--- Test 4: Taproot recover with tip_sats ---');

            // Generate taproot with backup and fund
            const gen = await callToolJSON(client, 'generate_taproot_wallet', {
                network: 'regtest', backup_key: true, open_preview: false,
            });
            generatedFiles.push(gen.bill_image, gen.metadata_json);
            await httpPost(`${baseUrl}/api/faucet`, { address: gen.address, amount: 0.5 });
            console.log(`  Generated & funded: ${gen.address} (0.5 BTC, with backup)`);

            // Generate destination
            const dest = await callToolJSON(client, 'generate_segwit_wallet', {
                network: 'regtest', open_preview: false,
            });
            generatedFiles.push(dest.bill_image, dest.metadata_json);

            // Recover with tip_sats = 25000 (fixed 25k sats)
            const tipAmount = 25000;
            const recover = await callToolJSON(client, 'recover_wallet', {
                backup_wif: gen.backup_private_key_wif,
                internal_pubkey_hex: gen.internal_pubkey_hex,
                destination: dest.address,
                fee_rate: 2,
                tip_sats: tipAmount,
                network: 'regtest',
            });
            assert(recover.status === 'broadcast', `Recover failed: ${JSON.stringify(recover)}`);
            assert(recover.address_type === 'taproot_script_path',
                `Expected taproot_script_path, got ${recover.address_type}`);
            assert(recover.tip_sats === tipAmount,
                `Expected tip_sats ${tipAmount}, got ${recover.tip_sats}`);
            assert(recover.tip_percent === null,
                `Expected tip_percent null when using tip_sats, got ${recover.tip_percent}`);
            assert(recover.tip_address, 'Missing tip_address');
            console.log(`  Recovered: ${recover.amount_sats} sats, fee=${recover.fee_sats}, tip=${recover.tip_sats} (fixed sats)`);

            // Verify fee chain: 50M = amount + fee + tip
            assert(recover.amount_sats + recover.fee_sats + recover.tip_sats === 50_000_000,
                `Fee chain: ${recover.amount_sats} + ${recover.fee_sats} + ${recover.tip_sats} != 50M`);
            console.log(`  Fee chain: ${recover.amount_sats} + ${recover.fee_sats} + ${recover.tip_sats} = 50,000,000 ✓`);

            // Verify destination received funds
            const balDest = await callToolJSON(client, 'check_balance', {
                address: dest.address, network: 'regtest',
            });
            assert(balDest.balance_sats === recover.amount_sats,
                `Dest balance ${balDest.balance_sats} != recovered ${recover.amount_sats}`);
            console.log(`  Verified: dest=${balDest.balance_sats} sats`);

            pass('Taproot: recover with tip_sats (fixed 25k sats)');
        } catch (e) { fail('Recover with tip_sats', e.message); }

        // ── Tests 5 to 10: several coins, each address used twice ──────────

        // The size counted for n coins and one output to a bc1q address, in vB.
        const COIN = 30_000_000;
        const kinds = {
            segwit:          { type: 'segwit', vsize: n => 11 + n * 69 + 31 },
            taproot:         { type: 'taproot_untweaked', vsize: n => 11 + n * 58 + 31 },
            taproot_tweaked: { type: 'taproot_tweaked', vsize: n => 11 + n * 58 + 31 },
            recovery:        { type: 'taproot_script_path', vsize: n => Math.ceil(10.5 + n * 74.75 + 31) },
            segwit_backup:   { type: 'segwit_backup', vsize: n => Math.ceil(10.5 + n * 78 + 31) },
            'segwit_backup, recovery': { type: 'segwit_backup', vsize: n => Math.ceil(10.5 + n * 78.25 + 31) },
        };
        const coinsAt = async address => (await httpPost(`${baseUrl}/api/utxos`,
            { address, network: 'regtest' })).utxos.map(c => [c.txid, c.value_sat]);

        for (const [kind, { type, vsize }] of Object.entries(kinds)) {
            try {
                console.log(`\n--- Several coins: ${kind} ---`);
                const gen = await callToolJSON(client,
                    kind.startsWith('segwit') ? 'generate_segwit_wallet' : 'generate_taproot_wallet',
                    { network: 'regtest', open_preview: false,
                        ...(kind !== 'segwit' && { backup_key: kind !== 'taproot' }) });
                generatedFiles.push(gen.bill_image, gen.metadata_json);

                for (const count of [3, 4]) {
                    for (let i = 0; i < count; i++) {
                        await httpPost(`${baseUrl}/api/faucet`, { address: gen.address, amount: COIN / 1e8 });
                    }
                    const bal = await callToolJSON(client, 'check_balance', { address: gen.address, network: 'regtest' });
                    assert(bal.utxo_count === count && bal.balance_sats === COIN * count,
                        `Expected ${count} coins, got ${bal.utxo_count}`);
                    const dest = await callToolJSON(client, 'generate_segwit_wallet', {
                        network: 'regtest', open_preview: false,
                    });
                    generatedFiles.push(dest.bill_image, dest.metadata_json);

                    const to = { destination: dest.address, fee_rate: 2, tip_percent: 0, network: 'regtest' };
                    // The keys of a recovery come from the saved file.
                    const saved = JSON.parse(fs.readFileSync(gen.metadata_json, 'utf8'));
                    const sent = kind.endsWith('recovery')
                        ? await callToolJSON(client, 'recover_wallet', { ...to, ...(kind === 'recovery'
                            ? { backup_wif: saved.backup_private_key_wif, internal_pubkey_hex: saved.internal_pubkey_hex }
                            : { backup_wif: saved.segwit_backup_private_key_wif,
                                bill_public_key_hex: saved.bill_public_key_hex }) })
                        : await callToolJSON(client, 'sweep_wallet', { ...to, wif: gen.private_key_wif });
                    assert(sent.status === 'broadcast', `Not sent: ${JSON.stringify(sent)}`);
                    assert(sent.address_type === type, `Expected ${type}, got ${sent.address_type}`);
                    assert(sent.fee_sats === vsize(count) * 2, `Fee ${sent.fee_sats}, expected ${vsize(count) * 2}`);
                    assert(sent.amount_sats === COIN * count - sent.fee_sats, `Amount ${sent.amount_sats}`);
                    // One transaction took every coin and is in a block: what the node says.
                    assert(JSON.stringify(await coinsAt(dest.address)) === JSON.stringify([[sent.txid, sent.amount_sats]]),
                        'Another amount arrived');
                    assert((await coinsAt(gen.address)).length === 0, 'Coins are left');
                    console.log(`  ${count} coins: ${sent.amount_sats} sats, fee=${sent.fee_sats}`);
                }
                pass(`several coins, twice: ${kind}`);
            } catch (e) { fail(`several coins: ${kind}`, e.message); }
        }

        // ── Test 11: check_all_balances on regtest ─────────────────────────

        try {
            console.log('\n--- Test 11: check_all_balances (regtest) ---');
            const r = await callToolJSON(client, 'check_all_balances', { network: 'regtest' });
            assert(typeof r.total_wallets === 'number', 'Missing total_wallets');
            assert(r.total_wallets >= 1, `Expected at least 1 regtest wallet, got ${r.total_wallets}`);
            console.log(`  Found ${r.total_wallets} regtest wallets, total: ${r.total_balance_sats} sats`);
            pass(`check_all_balances (${r.total_wallets} regtest wallets)`);
        } catch (e) { fail('check_all_balances (regtest)', e.message); }

        // ── Tests 12 to 17: the fee rate, for each kind of destination ────

        const node = (...command) => execFileSync('bitcoin-cli', ['-regtest', '-rpcport=18443',
            '-rpcuser=test', '-rpcpassword=test', ...command], { encoding: 'utf8' }).trim();
        const bills = {
            segwit: () => BitcoinCrypto.generateSegwitAddress('regtest'),
            taproot_untweaked: () => BitcoinCrypto.generateTaprootAddress('regtest'),
            taproot_tweaked: () => {
                const made = BitcoinCrypto.generateTaprootAddress('regtest', true);
                return { address: made.address, private_key_wif: BitcoinCrypto.privateKeyToWif(
                    BitcoinCrypto.hexToBytes(made.tweaked_private_key_hex), true, 'regtest') };
            },
            taproot_script_path: () => {
                const made = BitcoinCrypto.generateTaprootAddress('regtest', true);
                return { address: made.address, recovery: {
                    backup_wif: made.backup_private_key_wif, internal_pubkey_hex: made.internal_pubkey_hex } };
            },
            segwit_backup: () => BitcoinCrypto.generateSegwitBackupAddress('regtest'),
            'segwit_backup, recovery': () => {
                const made = BitcoinCrypto.generateSegwitBackupAddress('regtest');
                return { address: made.address, script_hex: made.script_hex, recovery: {
                    backup_wif: made.backup_private_key_wif, bill_public_key_hex: made.public_key_hex } };
            },
        };
        // [coins, sat/vB, tip in percent]. At 1 sat/vB, the lowest rate the node relays, a fee
        // that is too low is refused.
        const sweeps = [[1, 1, 0], [2, 1, 0.99], [1, 7, 0], [2, 7, 0.99]];
        const recoveries = [1, 2, 5].flatMap(n => [1, 7].flatMap(rate => [[n, rate, 0], [n, rate, 0.99]]));
        const destinations = {
            witness_v0_keyhash: () => BitcoinCrypto.generateSegwitAddress('regtest').address,
            witness_v1_taproot: () => BitcoinCrypto.generateTaprootAddress('regtest').address,
            witness_v0_scripthash: () => BitcoinCrypto.generateSegwitBackupAddress('regtest').address,
        };
        for (const [type, makeBill] of Object.entries(bills)) {
            const wrong = [];
            const isRecovery = type === 'taproot_script_path' || type.endsWith('recovery');
            const withBackupKey = type.startsWith('segwit_backup');
            console.log(`\n--- Fee rate: ${type} ---`);
            for (const [script, makeDestination] of Object.entries(destinations)) {
                for (const [count, rate, tip] of isRecovery ? recoveries : sweeps) {
                    const label = `${script}, ${count} coins, ${rate} sat/vB, tip ${tip} %`;
                    try {
                        const bill = makeBill();
                        const destination = makeDestination();
                        for (let i = 0; i < count; i++) {
                            await httpPost(`${baseUrl}/api/faucet`, { address: bill.address, amount: COIN / 1e8 });
                        }
                        const key = bill.recovery || { wif: bill.private_key_wif };
                        const answer = await client.callTool({
                            name: isRecovery ? 'recover_wallet' : 'sweep_wallet',
                            arguments: { ...key, destination, fee_rate: rate, network: 'regtest', tip_percent: tip } });
                        assert(!answer.isError, 'the node refused it');
                        const sent = JSON.parse(answer.content[0].text);
                        assert(sent.status === 'broadcast' && sent.address_type === type.split(',')[0], 'not sent');

                        // The rest is read from the block.
                        const tx = JSON.parse(node('getrawtransaction', sent.txid, '1', node('getbestblockhash')));
                        assert(tx.vin.length === count && tx.vout.length === (tip ? 2 : 1), 'other coins or outputs');
                        assert(tx.vout[0].scriptPubKey.type === script
                            && tx.vout[0].scriptPubKey.address === destination, 'another destination');
                        const fee = COIN * count - tx.vout.reduce((sum, o) => sum + Math.round(o.value * 1e8), 0);
                        assert(fee === sent.fee_sats, `paid ${fee}, reported ${sent.fee_sats}`);
                        assert(fee >= tx.vsize * rate, `${(fee / tx.vsize).toFixed(2)} sat/vB paid`);
                        if (withBackupKey) {
                            // Two items: the bill's key. Three, the second one empty: the backup key.
                            assert(tx.vin.every(({ txinwitness: items }) => items.length === (isRecovery ? 3 : 2)
                                && items.at(-1) === bill.script_hex && (!isRecovery || items[1] === '')),
                            'the witness shows another key');
                        }
                        const over = fee / rate - tx.vsize;
                        assert(over <= (type === 'taproot_script_path' ? 0 : 1 + 2 * count), `counted ${over} vB more than the real size`);
                    } catch (e) { wrong.push(`${label}: ${e.message}`); }
                }
            }
            if (wrong.length) fail(`fee rate: ${type}`, wrong.join('; '));
            else pass(`fee rate: ${type}, to 3 kinds of address`);
        }

        // ── Test 18: the smallest amounts ─────────────────────────────────

        try {
            console.log('\n--- Test 18: the smallest tip and rest ---');
            const TIP = 294; // the smallest to the tip address, which is bcrt1q...
            const RATE = 100;
            const sizes = { segwit: 11 + 69, taproot_untweaked: 11 + 58, taproot_tweaked: 11 + 58,
                taproot_script_path: 10.5 + 74.75, segwit_backup: 10.5 + 78, 'segwit_backup, recovery': 10.5 + 78.25 };
            for (const [script, limit, outputSize] of [
                ['witness_v0_keyhash', 294, 31], ['witness_v1_taproot', 330, 43], ['witness_v0_scripthash', 330, 43]]) {
                for (const [type, makeBill] of Object.entries(bills)) {
                    const label = `${type} to ${script}`;
                    const fee = tip => Math.ceil(sizes[type] + outputSize + (tip ? 31 : 0)) * RATE;
                    const fill = async sats => {
                        const bill = makeBill();
                        const funded = await httpPost(`${baseUrl}/api/faucet`, { address: bill.address, amount: sats / 1e8 });
                        assert(funded.success, `${label}: the faucet failed`);
                        return bill;
                    };
                    const spend = async (bill, destination, tip_sats) => {
                        const answer = await client.callTool({
                            name: bill.recovery ? 'recover_wallet' : 'sweep_wallet',
                            arguments: { ...(bill.recovery || { wif: bill.private_key_wif }),
                                destination, fee_rate: RATE, tip_sats, network: 'regtest' } });
                        assert(!answer.isError, `${label}: the node refused it`);
                        return JSON.parse(answer.content[0].text);
                    };

                    // Exactly the limit for both: the node takes it.
                    let destination = destinations[script]();
                    let bill = await fill(fee(TIP) + TIP + limit);
                    let sent = await spend(bill, destination, TIP);
                    assert(sent.status === 'broadcast' && sent.tip_sats === TIP && sent.amount_sats === limit,
                        `${label}: the smallest amounts were not sent`);
                    assert(JSON.stringify(await coinsAt(destination)) === JSON.stringify([[sent.txid, limit]]),
                        `${label}: another amount arrived`);

                    // One less for the tip: left out, and the rest arrives.
                    destination = destinations[script]();
                    bill = await fill(fee(0) + TIP - 1 + limit);
                    sent = await spend(bill, destination, TIP - 1);
                    assert(sent.status === 'broadcast' && sent.tip_sats === 0 && sent.tip_note,
                        `${label}: the small tip was not left out`);
                    assert(JSON.stringify(await coinsAt(destination)) === JSON.stringify([[sent.txid, TIP - 1 + limit]]),
                        `${label}: another amount arrived without the tip`);

                    // One less for the rest: an error, and the coin stays.
                    destination = destinations[script]();
                    bill = await fill(fee(0) + limit - 1);
                    const refused = await spend(bill, destination, 0);
                    assert(refused.error && refused.left_sats === limit - 1 && refused.smallest_sats === limit,
                        `${label}: no error`);
                    assert((await coinsAt(bill.address)).length === 1 && (await coinsAt(destination)).length === 0,
                        `${label}: the coin is gone`);
                    if (type === 'segwit') {
                        // The limit is the node's own: it refuses this payment as dust.
                        const coins = (await httpPost(`${baseUrl}/api/utxos`,
                            { address: bill.address, network: 'regtest' })).utxos;
                        const raw = BitcoinCrypto.buildSignedSegwitSweepTx(
                            BitcoinCrypto.wifToPrivateKey(bill.private_key_wif).privateKey, coins, destination, limit - 1);
                        const [test] = JSON.parse(node('testmempoolaccept', JSON.stringify([raw])));
                        assert(test.allowed === false && /dust/.test(test['reject-reason']), `${label}: not dust for the node`);
                    }
                }
            }
            pass('the smallest tip and rest (6 ways, 3 kinds of address)');
        } catch (e) { fail('the smallest tip and rest', e.message); }

    } finally {
        // Cleanup generated files
        for (const f of generatedFiles) {
            try { if (f) fs.unlinkSync(f); } catch (_) {}
        }

        // Disconnect MCP client
        if (client) {
            try { await client.close(); } catch (_) {}
        }

        // Stop regtest server
        if (serverProc) {
            serverProc.kill('SIGTERM');
            // Wait for clean shutdown
            await new Promise(r => setTimeout(r, 2000));
            try { serverProc.kill('SIGKILL'); } catch (_) {}
            console.log('\n  Server stopped.');
        }
    }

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
