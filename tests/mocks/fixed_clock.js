// Preload with `node --require` so the MCP server under test names every bill
// after one fixed second (TEST_NOW).
//
// TEST_RIVALS: these files appear just before the server opens them.
// TEST_DISK:   what goes wrong, as <step>-<how>. The steps are json-write,
//              json-sync, picture-write and picture-sync; the server gets an
//              error (fail) or dies (crash).
// TEST_STUCK:  files that end so cannot be deleted, and every close is an error.
const fs = require('fs');
const path = require('path');

const RealDate = Date;
globalThis.Date = class extends RealDate {
    constructor(...args) { super(...(args.length ? args : [process.env.TEST_NOW])); }
};

const { TEST_DISK: mode, TEST_STUCK: stuck } = process.env;
const rivals = new Set((process.env.TEST_RIVALS || '').split(',').filter(Boolean));
const real = { ...fs };

function goWrong(step, code) {
    if (mode === `${step}-crash`) process.exit(1);
    if (mode === `${step}-fail`) throw Object.assign(new Error(`${code}: test, ${step}`), { code });
}

fs.openSync = (file, ...rest) => {
    if (rivals.delete(path.basename(String(file)))) real.writeFileSync(file, 'rival');
    return real.openSync(file, ...rest);
};
fs.writeFileSync = (file, data, ...rest) => {
    const step = Buffer.isBuffer(data) ? 'picture-write' : 'json-write';
    if (mode && mode.startsWith(step)) {
        real.writeFileSync(file, data.slice(0, 100), ...rest);
        goWrong(step, 'ENOSPC');
    }
    return real.writeFileSync(file, data, ...rest);
};
// An empty file has nothing to flush. A picture is far larger than a JSON.
fs.fsyncSync = fd => {
    const { size } = fs.fstatSync(fd);
    if (size) goWrong(size > 20000 ? 'picture-sync' : 'json-sync', 'EIO');
    return real.fsyncSync(fd);
};
if (stuck) {
    fs.closeSync = fd => { real.closeSync(fd); throw new Error('test, close'); };
    fs.unlinkSync = file => {
        if (file.endsWith(stuck)) throw new Error('test, unlink');
        return real.unlinkSync(file);
    };
}
