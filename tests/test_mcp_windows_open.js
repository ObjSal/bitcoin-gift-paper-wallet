#!/usr/bin/env node
/**
 * Windows only: opening a bill must not run commands hidden in its file name.
 *
 * Registers a throwaway file type whose handler records the path it was given,
 * then opens a file named with shell characters through the MCP server. A
 * control first opens a similar name with `cmd /c start` and expects the hidden
 * command to run, which shows that this test can detect the injection.
 *
 * Usage: node tests/test_mcp_windows_open.js
 */
const fs = require('fs');
const os = require('os');
const path = require('path');
const { execFile, execFileSync } = require('child_process');

const PROJECT_ROOT = path.resolve(__dirname, '..');
const SDK_ROOT = path.join(PROJECT_ROOT, 'mcp', 'node_modules', '@modelcontextprotocol', 'sdk', 'dist', 'cjs');
const { Client } = require(path.join(SDK_ROOT, 'client', 'index.js'));
const { StdioClientTransport } = require(path.join(SDK_ROOT, 'client', 'stdio.js'));

const BILLS_DIR = path.join(PROJECT_ROOT, 'generated-bills');
const EXT = '.bgwopentest';
const CLASS = 'BitcoinGiftWalletOpenTest';
const CLASSES = 'HKCU\\Software\\Classes';

const tmp = fs.mkdtempSync(path.join(os.tmpdir(), 'bgw-open-'));
const opened = path.join(tmp, 'opened.txt');
const injected = path.join(tmp, 'injected.txt');

const reg = (...args) => execFileSync('reg', args, { stdio: 'ignore' });

async function waitFor(file, what) {
    for (let i = 0; i < 300; i++) {
        if (fs.existsSync(file) && fs.statSync(file).size > 0) return;
        await new Promise(r => setTimeout(r, 100));
    }
    throw new Error(`Timed out waiting for ${what}`);
}

async function main() {
    if (process.platform !== 'win32') throw new Error('This test only runs on Windows');

    const handler = path.join(tmp, 'handler.js');
    fs.writeFileSync(handler,
        `require('fs').writeFileSync(${JSON.stringify(opened)}, process.argv[2]);`);
    // Found by name because it is in the working directory of both openers.
    fs.writeFileSync(path.join(tmp, 'bgwinject.cmd'), `@echo injected>"${injected}"\r\n`);

    reg('add', `${CLASSES}\\${EXT}`, '/ve', '/d', CLASS, '/f');
    reg('add', `${CLASSES}\\${CLASS}\\shell\\open\\command`, '/ve', '/d',
        `"${process.execPath}" "${handler}" "%1"`, '/f');

    // The part before the first & must exist, or `start` shows a blocking error box.
    const plain = `a${EXT}`;
    const hostile = `${plain}&bgwinject&%OS%'$(1)[b]^${EXT}`;
    const files = [plain, hostile].map(name => path.join(BILLS_DIR, name));

    let client;
    try {
        fs.mkdirSync(BILLS_DIR, { recursive: true });
        files.forEach(file => fs.writeFileSync(file, 'test'));

        execFile('cmd', ['/c', 'start', '', files[1]], { cwd: tmp }, () => {});
        await waitFor(injected, 'the control injection');
        await waitFor(opened, 'the control file to open');
        console.log('PASS  control: `cmd /c start` runs the command in the name');
        fs.rmSync(injected);
        fs.rmSync(opened);

        client = new Client({ name: 'windows-open-test', version: '1.0.0' });
        await client.connect(new StdioClientTransport({
            command: process.execPath,
            args: [path.join(PROJECT_ROOT, 'mcp', 'mcp_server.js')],
            cwd: tmp,
            env: process.env,
        }));
        const result = await client.callTool({ name: 'open_wallet_bill', arguments: { filename: hostile } });
        const reply = JSON.parse(result.content[0].text);
        if (reply.status !== 'opened') throw new Error(`Unexpected reply: ${JSON.stringify(reply)}`);

        await waitFor(opened, 'the bill to open');
        const got = fs.readFileSync(opened, 'utf8');
        if (got !== files[1]) throw new Error(`Opened ${got} instead of ${files[1]}`);
        await new Promise(r => setTimeout(r, 2000));
        if (fs.existsSync(injected)) throw new Error('The command in the file name ran');
        console.log('PASS  the server opens the exact file and runs nothing else');
    } finally {
        if (client) await client.close();
        files.forEach(file => fs.rmSync(file, { force: true }));
        reg('delete', `${CLASSES}\\${EXT}`, '/f');
        reg('delete', `${CLASSES}\\${CLASS}`, '/f');
    }
}

main().then(() => process.exit(0), err => {
    console.error('FAIL', err);
    process.exit(1);
});
