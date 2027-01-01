#!/usr/bin/env node
/**
 * Checks that an unpacked .mcpb holds the files of this repository and nothing else.
 * Run npm ci in mcp/ first: the installed packages are compared with it.
 *
 *     node mcp/check_bundle.js <unpacked bundle>
 */
const fs = require('fs');
const path = require('path');
const platformPackages = require('./platform_packages.js');

const ROOT = path.resolve(__dirname, '..');
const OWN_FILES = {
    'manifest.json': 'mcp/manifest.json',
    'package.json': 'mcp/package.json',
    'server/index.js': 'mcp/mcp_server.js',
    'js/bitcoin_crypto.js': 'js/bitcoin_crypto.js',
    'js/qr_generator.js': 'js/qr_generator.js',
    'js/bill_generator.js': 'js/bill_generator.js',
    'assets/bill_template.png': 'assets/bill_template.png',
};

const bundle = path.resolve(process.argv[2] || '');
if (!process.argv[2] || !fs.existsSync(path.join(bundle, 'manifest.json'))) {
    throw new Error('Usage: node mcp/check_bundle.js <unpacked bundle>');
}
const same = (a, b) => fs.existsSync(b) && fs.readFileSync(a).equals(fs.readFileSync(b));

for (const [packed, source] of Object.entries(OWN_FILES)) {
    if (!same(path.join(ROOT, source), path.join(bundle, packed))) throw new Error(`${packed} is not ${source}`);
}

const platforms = platformPackages.main(['check', bundle]);
const files = platformPackages.filesIn(bundle).map(f => f.split(path.sep).join('/'));
for (const file of files) {
    if (file in OWN_FILES || platforms.some(p => file.startsWith(`node_modules/${p}/`))) continue;
    if (!file.startsWith('node_modules/') || !same(path.join(bundle, file), path.join(__dirname, file))) {
        throw new Error(`${file} is not from this repository or its packages`);
    }
}
console.log(`The bundle is made of this repository: ${files.length} files checked.`);
