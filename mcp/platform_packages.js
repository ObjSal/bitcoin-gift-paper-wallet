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

const filesIn = dir => fs.readdirSync(dir, { recursive: true })
    .filter(f => !fs.statSync(path.join(dir, f)).isDirectory()).sort();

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
                // Packing leaves out some files, but not the library itself
                const packed = filesIn(target);
                if (!packed.some(f => f.endsWith('.node'))) throw new Error(`${name}: the library is missing`);
                for (const file of packed) {
                    const original = path.join(source, file);
                    if (!fs.existsSync(original) ||
                        !fs.readFileSync(original).equals(fs.readFileSync(path.join(target, file)))) {
                        throw new Error(`${name}: ${file} is not the original`);
                    }
                }
            }
            console.log(`    ${name}: ${command === 'install' ? 'added' : 'original'}`);
        }
    } finally {
        fs.rmSync(tempDir, { recursive: true, force: true });
    }
    return PLATFORMS.map(p => `@napi-rs/canvas-${p}`);
}

module.exports = { main, filesIn };
if (require.main === module) main(process.argv.slice(2));
