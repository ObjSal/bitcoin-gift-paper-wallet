#!/usr/bin/env node
/**
 * Unpacks a .mcpb into a new folder and checks that it holds the files of this repository and
 * its packages: none changed, added or missing. Run npm ci --ignore-scripts in mcp/ first.
 *
 *     node mcp/check_bundle.js <file.mcpb> <new folder>
 */
const { execFileSync } = require('child_process');
const fs = require('fs');
const path = require('path');
const { main: platformPackages, filesIn, compare, PLATFORMS } = require('./platform_packages.js');
const { DESIGNS } = require('../js/bill_generator.js');

const ROOT = path.resolve(__dirname, '..');
const OWN_FILES = {
    'manifest.json': 'mcp/manifest.json',
    'package.json': 'mcp/package.json',
    'server/index.js': 'mcp/mcp_server.js',
    'js/bitcoin_crypto.js': 'js/bitcoin_crypto.js',
    'js/qr_generator.js': 'js/qr_generator.js',
    'js/bill_generator.js': 'js/bill_generator.js',
    ...Object.fromEntries(DESIGNS.map(({ picture }) => [picture, picture])),
};

const [file, folder] = process.argv.slice(2);
if (!file || !folder) throw new Error('Usage: node mcp/check_bundle.js <file.mcpb> <new folder>');
fs.mkdirSync(folder); // must be new

// Programs can disagree about a strange archive, so its list of names has to be plain
const entries = execFileSync('zipinfo', ['-1', file], { encoding: 'utf8', maxBuffer: 1 << 26 }).trim().split('\n');
const names = new Set();
for (const entry of entries) {
    const strange = !/^[\w@.+/-]+$/.test(entry) || entry.startsWith('/') || entry.split('/').includes('..');
    if (strange || names.has(entry.toLowerCase())) throw new Error(`Strange or double entry: ${JSON.stringify(entry)}`);
    names.add(entry.toLowerCase());
}
execFileSync('unzip', ['-q', file, '-d', folder]);

const files = filesIn(folder);
const packedFiles = entries.filter(entry => !entry.endsWith('/'));
if (files.length !== packedFiles.length) throw new Error('The archive unpacks to another number of files');

for (const [packed, source] of Object.entries(OWN_FILES)) {
    const target = path.join(folder, packed);
    if (!files.includes(packed) || !fs.readFileSync(target).equals(fs.readFileSync(path.join(ROOT, source)))) {
        throw new Error(`${packed} is not ${source}`);
    }
}
for (const name of files) {
    if (!(name in OWN_FILES) && !name.startsWith('node_modules/')) throw new Error(`${name} does not belong here`);
}

// mcp/node_modules lacks the libraries of other systems, so those are checked against their own packages
platformPackages(['check', folder]);
compare(path.join(folder, 'node_modules'), path.join(__dirname, 'node_modules'), 'node_modules',
    name => PLATFORMS.some(p => name.startsWith(`@napi-rs/canvas-${p}/`)));
console.log(`The bundle is made of this repository: ${files.length} files checked.`);
