#!/usr/bin/env node
/**
 * Puts the picture library for every supported system into a bundle, or checks it there.
 * npm installs only the one for the computer it runs on.
 *
 *     node mcp/platform_packages.js install <bundle>
 *     node mcp/platform_packages.js check <bundle>
 *
 * Each package must have the checksum in package-lock.json.
 */
const { execFileSync } = require('child_process');
const crypto = require('crypto');
const fs = require('fs');
const os = require('os');
const path = require('path');

const PLATFORMS = ['darwin-arm64', 'darwin-x64', 'win32-x64-msvc', 'linux-x64-gnu', 'linux-arm64-gnu'];
const LOCK = JSON.parse(fs.readFileSync(path.join(__dirname, 'package-lock.json'), 'utf8')).packages;

// Left out of the bundle by the packer; nothing needs them to run
const LEFT_OUT = /\.d\.ts$|\.map$|(^|\/)(tsconfig\.json|\.eslintrc|\.nycrc|\.editorconfig)$/;

/** All files below a folder, with forward slashes. A link or anything else is refused, or skipped with skipLinks. */
function filesIn(dir, { skipLinks = false } = {}, prefix = '') {
    return fs.readdirSync(path.join(dir, prefix), { withFileTypes: true }).flatMap(entry => {
        const name = prefix + entry.name;
        if (entry.isDirectory()) return filesIn(dir, { skipLinks }, `${name}/`);
        if (entry.isFile()) return [name];
        if (skipLinks) return [];
        throw new Error(`${name} is a link or a special file`);
    });
}

/** The files in dir must be those in original: none changed, added or missing. skip(name) leaves files out. */
function compare(dir, original, label, skip = () => false) {
    const files = filesIn(dir).filter(file => !skip(file));
    for (const file of files) {
        const source = path.join(original, file);
        if (!fs.existsSync(source) || !fs.readFileSync(source).equals(fs.readFileSync(path.join(dir, file)))) {
            throw new Error(`${label}/${file} is not the original`);
        }
    }
    const present = new Set(files);
    for (const file of filesIn(original, { skipLinks: true })) {
        if (!present.has(file) && !skip(file) && !LEFT_OUT.test(file)) throw new Error(`${label}/${file} is missing`);
    }
    return files.length;
}

function download(name, tempDir) {
    const entry = LOCK[`node_modules/${name}`];
    if (!entry || !entry.integrity) throw new Error(`${name} is not in package-lock.json`);
    const npm = process.platform === 'win32' ? 'npm.cmd' : 'npm';
    const out = execFileSync(npm, ['pack', `${name}@${entry.version}`, '--pack-destination', tempDir],
        { encoding: 'utf8', stdio: ['ignore', 'pipe', 'ignore'] });
    const tarball = path.join(tempDir, out.trim().split('\n').pop());
    const hash = 'sha512-' + crypto.createHash('sha512').update(fs.readFileSync(tarball)).digest('base64');
    if (hash !== entry.integrity) throw new Error(`${name}: the checksum differs from package-lock.json`);
    const dir = `${tarball}.d`;
    fs.mkdirSync(dir);
    execFileSync('tar', ['-xzf', tarball, '-C', dir, '--strip-components=1']);
    return dir;
}

function main([command, bundle]) {
    if (!['install', 'check'].includes(command) || !bundle) throw new Error('Usage: install|check <bundle>');
    const tempDir = fs.mkdtempSync(path.join(os.tmpdir(), 'platform-packages-'));
    try {
        for (const platform of PLATFORMS) {
            const name = `@napi-rs/canvas-${platform}`;
            const source = download(name, tempDir);
            const target = path.join(bundle, 'node_modules', name);
            if (command === 'install') {
                fs.rmSync(target, { recursive: true, force: true });
                fs.cpSync(source, target, { recursive: true });
            } else {
                compare(target, source, name);
            }
            console.log(`    ${name}: ${command === 'install' ? 'added' : 'original'}`);
        }
    } finally {
        fs.rmSync(tempDir, { recursive: true, force: true });
    }
}

module.exports = { main, filesIn, compare, PLATFORMS };
if (require.main === module) main(process.argv.slice(2));
