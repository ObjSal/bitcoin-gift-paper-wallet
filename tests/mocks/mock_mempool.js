// Preload with `node --require` so the MCP server under test never reaches the
// network. Every address is empty; any other request is an error.
//
// TEST_MEMPOOL: a folder that stands in for the network. coins.json in it gives
// the coins ({ address: [{ txid, vout, value }] }), the recommended fee is
// 3 sat/vB or the answer in the file "fees" (none if that is empty), and each
// broadcast transaction becomes a line of the file "sent". Each request becomes
// a line of the file "requests". REGTEST below is the local server for regtest.
const fs = require('fs');
const path = require('path');

const folder = process.env.TEST_MEMPOOL;
const REGTEST = 'http://regtest.invalid';
if (folder) process.env.REGTEST_SERVER_URL = REGTEST;

globalThis.fetch = async (url, options = {}) => {
    const method = (options.method || 'GET').toUpperCase();
    const [, , request] = String(url).match(/^https:\/\/mempool\.space\/(testnet4\/)?api(\/.*)$/) || [];
    const coins = request && request.match(/^\/address\/([a-z0-9]+)\/utxo$/);
    const coinsOf = address => (folder ? JSON.parse(fs.readFileSync(path.join(folder, 'coins.json'), 'utf8')) : {})[address] || [];
    const send = rawHex => fs.appendFileSync(path.join(folder, 'sent'), `${rawHex}\n`);
    if (folder) fs.appendFileSync(path.join(folder, 'requests'), `${method} ${url}\n`);
    if (method === 'GET' && coins) return Response.json(coinsOf(coins[1]));
    if (folder && method === 'POST' && url === `${REGTEST}/api/utxos`) {
        return Response.json({ utxos: coinsOf(JSON.parse(options.body).address) });
    }
    if (folder && method === 'POST' && url === `${REGTEST}/api/broadcast`) {
        send(JSON.parse(options.body).raw_hex);
        return Response.json({ txid: 'ab'.repeat(32) });
    }
    if (folder && method === 'GET' && request === '/v1/fees/recommended') {
        const fees = path.join(folder, 'fees');
        const answer = fs.existsSync(fees) ? fs.readFileSync(fees, 'utf8') : '{"fastestFee":5,"halfHourFee":3,"hourFee":1}';
        return new Response(answer, { status: answer ? 200 : 503 });
    }
    if (folder && method === 'POST' && request === '/tx') {
        send(options.body);
        return new Response('ab'.repeat(32));
    }
    throw new Error(`Unexpected network request in test: ${method} ${url}`);
};
