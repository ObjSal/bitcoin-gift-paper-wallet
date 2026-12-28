// Preload with `node --require` so the MCP server under test never reaches the
// network. Every address is empty; any other request is an error.
globalThis.fetch = async (url, options = {}) => {
    const method = (options.method || 'GET').toUpperCase();
    if (method === 'GET' && /^https:\/\/mempool\.space\/(testnet4\/)?api\/address\/[a-z0-9]+\/utxo$/.test(String(url))) {
        return new Response('[]', { status: 200, headers: { 'Content-Type': 'application/json' } });
    }
    throw new Error(`Unexpected network request in test: ${method} ${url}`);
};
