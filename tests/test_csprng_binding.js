#!/usr/bin/env node
/**
 * CSPRNG binding tests for JavaScript key generation.
 *
 * Verifies that public generate* entry points (SegWit, Taproot, Taproot+backup, SegWit+backup)
 * consume exactly 32 bytes from crypto.getRandomValues and that the finished
 * private key (including after WIF round-trip) equals those bytes unchanged.
 * Also checks rejection sampling and fail-closed behavior when the CSPRNG is
 * missing or throws.
 *
 * Covers the shared js/bitcoin_crypto.js used by the browser (GitHub Pages)
 * and the Node MCP server.
 */

'use strict';

const path = require('path');

const PROJECT_ROOT = path.resolve(__dirname, '..');
const BitcoinCrypto = require(path.join(PROJECT_ROOT, 'js', 'bitcoin_crypto.js'));

const {
    N,
    generateSegwitAddress,
    generateTaprootAddress,
    generateSegwitBackupAddress,
    wifToPrivateKey,
    hexToBytes,
    bytesToHex,
} = BitcoinCrypto;

// Distinctive full-width samples: nonzero high and low bytes, in [1, N-1].
const DISTINCTIVE_1 = hexToBytes(
    'a15a5a5a5a5a5a5a5a5a5a5a5a5a5a5a5a5a5a5a5a5a5a5a5a5a5a5a5a5a5ac3'
);
const DISTINCTIVE_2 = hexToBytes(
    'b25b5b5b5b5b5b5b5b5b5b5b5b5b5b5b5b5b5b5b5b5b5b5b5b5b5b5b5b5b5bd4'
);
const ALL_ZEROS = new Uint8Array(32);
const GE_N = (() => {
    const b = new Uint8Array(32);
    let n = N;
    for (let i = 31; i >= 0; i--) {
        b[i] = Number(n & 0xffn);
        n >>= 8n;
    }
    return b;
})();

function bytesEq(a, b) {
    if (a.length !== b.length) return false;
    for (let i = 0; i < a.length; i++) if (a[i] !== b[i]) return false;
    return true;
}

function assertInRange(sample, label) {
    let v = 0n;
    for (let i = 0; i < sample.length; i++) v = (v << 8n) | BigInt(sample[i]);
    if (!(v > 0n && v < N)) throw new Error(`${label} not in [1,N-1]`);
    if (!sample[0] || !sample[sample.length - 1]) {
        throw new Error(`${label} must have nonzero high and low bytes`);
    }
}

assertInRange(DISTINCTIVE_1, 'DISTINCTIVE_1');
assertInRange(DISTINCTIVE_2, 'DISTINCTIVE_2');

const EXPECTED_CHECKS = 16;

let passed = 0;
let failed = 0;
const errors = [];

function ok(name) {
    passed++;
    console.log(`  PASS: ${name}`);
}

function fail(name, msg) {
    failed++;
    errors.push([name, msg]);
    console.log(`  FAIL: ${name} — ${msg}`);
}

function assertTrue(cond, name, msg) {
    if (cond) ok(name);
    else fail(name, msg || 'assertion failed');
}

function wifRaw(wif) {
    return wifToPrivateKey(wif).privateKey;
}

/**
 * Replace crypto.getRandomValues with a queued filler; always restore.
 * Records each request length and the bytes written into the destination.
 */
function withQueuedCsprng(samples, fn) {
    const queue = samples.map((s) => new Uint8Array(s));
    const calls = [];
    const outputs = [];
    const orig = crypto.getRandomValues.bind(crypto);

    crypto.getRandomValues = function mockGetRandomValues(arr) {
        calls.push(arr.length);
        if (!queue.length) throw new Error('CSPRNG queue exhausted');
        const next = queue.shift();
        if (next.length !== arr.length) {
            throw new Error(`queued length ${next.length} != requested ${arr.length}`);
        }
        arr.set(next);
        outputs.push(new Uint8Array(arr));
        return arr;
    };

    try {
        return { result: fn(), calls, outputs };
    } finally {
        crypto.getRandomValues = orig;
    }
}

function testSegwitUsesExactCsprngBytes() {
    const { result: wallet, calls } = withQueuedCsprng([DISTINCTIVE_1], () =>
        generateSegwitAddress('mainnet')
    );
    const raw = wifRaw(wallet.private_key_wif);
    assertTrue(calls.length === 1 && calls[0] === 32, 'segwit: CSPRNG request len == 32', `calls=${JSON.stringify(calls)}`);
    assertTrue(bytesEq(raw, DISTINCTIVE_1), 'segwit: private key == 32-byte CSPRNG sample (WIF round-trip)', `got ${bytesToHex(raw)}`);
    assertTrue(
        wallet.private_key_hex === bytesToHex(DISTINCTIVE_1),
        'segwit: private_key_hex == CSPRNG sample',
        `got ${wallet.private_key_hex}`
    );
}

function testSegwitBackupUsesExactCsprngBytes() {
    const { result: wallet, calls } = withQueuedCsprng([DISTINCTIVE_1], () =>
        generateSegwitBackupAddress('mainnet')
    );
    const raw = wifRaw(wallet.private_key_wif);
    assertTrue(calls.length === 1 && calls[0] === 32, 'segwit+backup: one CSPRNG request of 32 bytes', `calls=${JSON.stringify(calls)}`);
    assertTrue(
        bytesEq(raw, DISTINCTIVE_1) && wallet.private_key_hex === bytesToHex(DISTINCTIVE_1),
        'segwit+backup: private key == 32-byte CSPRNG sample (WIF round-trip)'
    );
}

function testTaprootUsesExactCsprngBytes() {
    const { result: wallet, calls } = withQueuedCsprng([DISTINCTIVE_1], () =>
        generateTaprootAddress('mainnet', false)
    );
    const raw = wifRaw(wallet.private_key_wif);
    assertTrue(calls.length === 1 && calls[0] === 32, 'taproot: CSPRNG request len == 32', `calls=${JSON.stringify(calls)}`);
    assertTrue(bytesEq(raw, DISTINCTIVE_1), 'taproot: private key == 32-byte CSPRNG sample (WIF round-trip)', `got ${bytesToHex(raw)}`);
}

function testTaprootBackupUsesExactCsprngBytes() {
    const { result: wallet, calls } = withQueuedCsprng(
        [DISTINCTIVE_1, DISTINCTIVE_2],
        () => generateTaprootAddress('mainnet', true)
    );
    const internal = wifRaw(wallet.private_key_wif);
    const backup = wifRaw(wallet.backup_private_key_wif);
    assertTrue(
        calls.length === 2 && calls.every((c) => c === 32),
        'taproot+backup: CSPRNG request lens == [32,32]',
        `calls=${JSON.stringify(calls)}`
    );
    assertTrue(
        bytesEq(internal, DISTINCTIVE_1) && bytesEq(backup, DISTINCTIVE_2),
        'taproot+backup: both keys == successive 32-byte CSPRNG samples',
        `internal=${bytesToHex(internal)} backup=${bytesToHex(backup)}`
    );
}

function testRejectionSampling() {
    const name = 'rejection sampling: zeros and >=N discarded; next valid used';
    const cases = [
        ['segwit', () => generateSegwitAddress('mainnet'), 1],
        ['taproot', () => generateTaprootAddress('mainnet', false), 1],
        ['taproot+backup', () => generateTaprootAddress('mainnet', true), 2],
    ];

    for (const [label, gen, nKeys] of cases) {
        const queue = [ALL_ZEROS, GE_N, DISTINCTIVE_1];
        if (nKeys === 2) queue.push(ALL_ZEROS, GE_N, DISTINCTIVE_2);
        const { result: wallet, calls } = withQueuedCsprng(queue, gen);
        const raw = wifRaw(wallet.private_key_wif);
        if (!bytesEq(raw, DISTINCTIVE_1)) {
            fail(`${name} (${label} internal)`, `got ${bytesToHex(raw)}`);
            continue;
        }
        if (nKeys === 2) {
            const backup = wifRaw(wallet.backup_private_key_wif);
            if (!bytesEq(backup, DISTINCTIVE_2)) {
                fail(`${name} (${label} backup)`, `got ${bytesToHex(backup)}`);
                continue;
            }
        }
        const expectedDraws = 3 * nKeys;
        if (calls.length !== expectedDraws || calls.some((c) => c !== 32)) {
            fail(`${name} (${label} draws)`, `calls=${JSON.stringify(calls)}`);
            continue;
        }
        ok(`${name} (${label})`);
    }
}

function testFailClosedWhenThrows() {
    const name = 'fail-closed: CSPRNG throw aborts key generation';
    const orig = crypto.getRandomValues.bind(crypto);
    crypto.getRandomValues = function () {
        throw new Error('CSPRNG unavailable');
    };
    try {
        for (const [label, gen] of [
            ['segwit', () => generateSegwitAddress('mainnet')],
            ['taproot', () => generateTaprootAddress('mainnet', false)],
            ['taproot+backup', () => generateTaprootAddress('mainnet', true)],
        ]) {
            let threw = false;
            try {
                gen();
            } catch (e) {
                threw = e instanceof Error && /CSPRNG unavailable/.test(e.message);
                if (!threw && e instanceof Error) {
                    // Still fail-closed if any error prevents a key.
                    threw = true;
                }
            }
            assertTrue(threw, `${name} (${label})`, 'produced a key instead of erroring');
        }
    } finally {
        crypto.getRandomValues = orig;
    }
}

function testFailClosedWhenMissing() {
    const name = 'fail-closed: missing CSPRNG aborts key generation';
    const desc = Object.getOwnPropertyDescriptor(globalThis, 'crypto');
    Object.defineProperty(globalThis, 'crypto', {
        value: undefined,
        configurable: true,
        writable: true,
    });
    try {
        let threw = false;
        try {
            generateSegwitAddress('mainnet');
        } catch (e) {
            threw = true;
        }
        assertTrue(threw, name, 'produced a key instead of erroring');
    } finally {
        if (desc) Object.defineProperty(globalThis, 'crypto', desc);
        else delete globalThis.crypto;
    }
}

function main() {
    console.log('=== CSPRNG binding (JS generate*) ===');
    testSegwitUsesExactCsprngBytes();
    testSegwitBackupUsesExactCsprngBytes();
    testTaprootUsesExactCsprngBytes();
    testTaprootBackupUsesExactCsprngBytes();
    testRejectionSampling();
    testFailClosedWhenThrows();
    testFailClosedWhenMissing();

    const total = passed + failed;
    console.log(`\nResults: ${passed}/${total} passed, ${failed} failed`);
    if (errors.length) {
        console.log('\nFailures:');
        for (const [n, m] of errors) console.log(`  - ${n}: ${m}`);
    }
    if (total !== EXPECTED_CHECKS) {
        console.error(`ERROR: expected ${EXPECTED_CHECKS} checks, got ${total}`);
        process.exit(1);
    }
    process.exit(failed === 0 ? 0 : 1);
}

main();
