// Preload with `node --require` so the MCP server under test never reaches the
// network. Every address is empty; any other request is an error.
//
// TEST_MEMPOOL: a folder that stands in for the network. coins.json in it gives
// the coins ({ address: [{ txid, vout, value }] }), the recommended fee is
// 3 sat/vB, and each broadcast transaction becomes a line of the file "sent".
const fs = require('fs');
const path = require('path');

const folder = process.env.TEST_MEMPOOL;

globalThis.fetch = async (url, options = {}) => {
    const method = (options.method || 'GET').toUpperCase();
    const [, , request] = String(url).match(/^https:\/\/mempool\.space\/(testnet4\/)?api(\/.*)$/) || [];
    const coins = request && request.match(/^\/address\/([a-z0-9]+)\/utxo$/);
    if (method === 'GET' && coins) {
        const all = folder ? JSON.parse(fs.readFileSync(path.join(folder, 'coins.json'), 'utf8')) : {};
        return Response.json(all[coins[1]] || []);
    }
    if (folder && method === 'GET' && request === '/v1/fees/recommended') {
        return Response.json({ fastestFee: 5, halfHourFee: 3, hourFee: 1 });
    }
    if (folder && method === 'POST' && request === '/tx') {
        fs.appendFileSync(path.join(folder, 'sent'), `${options.body}\n`);
        return new Response('ab'.repeat(32));
    }
    throw new Error(`Unexpected network request in test: ${method} ${url}`);
};
