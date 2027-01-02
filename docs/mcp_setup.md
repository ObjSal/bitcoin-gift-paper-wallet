# Bitcoin Gift Wallet — MCP Server Setup

## One-Click Install (.mcpb bundle)

Download the `.mcpb` bundle from the [latest GitHub release](https://github.com/ByteApps/bitcoin-gift-paper-wallet/releases) (named `bitcoin-gift-wallet-v<version>.mcpb`) and double-click to install in Claude Desktop. No Node.js, npm, or manual configuration required.

---

## Manual Setup (from source)

The MCP server runs on Node.js and reuses the crypto modules of the website.

If you set up the former Python version, which was removed: follow the steps below. Your bills stay in `generated-bills/` of this folder, and the server finds them there. The `.mcpb` bundle does not: it uses `~/bitcoin-gift-wallet/generated-bills/`.

### 1. Install dependencies (one-time)

```bash
cd bitcoin-gift-paper-wallet/mcp
npm install
```

This installs two packages:
- `@modelcontextprotocol/sdk` — MCP protocol (Claude Desktop communication)
- `@napi-rs/canvas` — Node.js Canvas API (bill image rendering)

### 2. Add to Claude Desktop config

Edit `~/Library/Application Support/Claude/claude_desktop_config.json`:

```json
{
  "mcpServers": {
    "bitcoin-gift-wallet": {
      "command": "node",
      "args": ["/path/to/bitcoin-gift-paper-wallet/mcp/mcp_server.js"]
    }
  }
}
```

### 3. Add to Claude Code

Add to `.claude/settings.local.json` or `~/.claude/settings.json`:

```json
{
  "mcpServers": {
    "bitcoin-gift-wallet": {
      "command": "node",
      "args": ["/path/to/bitcoin-gift-paper-wallet/mcp/mcp_server.js"]
    }
  }
}
```

### 4. Restart Claude Desktop / Claude Code

Quit fully and reopen. You should see `bitcoin-gift-wallet` appear in the tools indicator.

---

## Regtest Support

The bundle ships with `REGTEST_SERVER_URL=http://127.0.0.1:8080` pre-configured. When the local Python server is running in regtest mode (`./run.sh --regtest`), all MCP tools automatically work with regtest — no extra setup needed.

To override the URL (e.g., different port or remote server), add an `env` block to your Claude Desktop config (`~/Library/Application Support/Claude/claude_desktop_config.json`):

```json
{
  "mcpServers": {
    "bitcoin-gift-wallet": {
      "command": "node",
      "args": ["/path/to/bitcoin-gift-paper-wallet/mcp/mcp_server.js"],
      "env": {
        "REGTEST_SERVER_URL": "http://127.0.0.1:9090"
      }
    }
  }
}
```

For Claude Code, set the env var in `.claude/settings.local.json`:

```json
{
  "mcpServers": {
    "bitcoin-gift-wallet": {
      "command": "node",
      "args": ["/path/to/bitcoin-gift-paper-wallet/mcp/mcp_server.js"],
      "env": {
        "REGTEST_SERVER_URL": "http://127.0.0.1:8080"
      }
    }
  }
}
```

To disable regtest (use only mainnet/testnet4), set `REGTEST_SERVER_URL` to an empty string.

**Note:** The env var only affects regtest operations. Mainnet and testnet4 always use mempool.space directly, regardless of this setting.

---

## Available Tools

| Tool | Description |
|------|-------------|
| `generate_segwit_wallet` | Generate a SegWit (bc1q...) wallet + display bill inline, with optional separate backup key (experimental) |
| `generate_taproot_wallet` | Generate a Taproot (bc1p...) wallet, with optional backup key |
| `check_balance` | Check the balance of an address via mempool.space (or regtest) |
| `check_all_balances` | Check balances of all previously generated wallets |
| `sweep_wallet` | Sweep all funds from a paper wallet to a destination address, with optional tip |
| `recover_wallet` | Recover funds using the backup key (Taproot, or SegWit with a backup key), with optional tip |
| `open_wallet_app` | Open index / sweep / recover page in browser |
| `list_generated_wallets` | List all previously generated bills with metadata |
| `open_wallet_bill` | Reopen a specific bill by filename |

Generated bills are saved to `generated-bills/` in the project root (or `~/bitcoin-gift-wallet/generated-bills/` in bundle mode). An existing bill is never overwritten: when two bills have the same type and second, the second one's name ends in `-2`.

---

## Example Prompts

- *"Generate a taproot paper wallet"*
- *"Make me a segwit gift wallet on testnet"*
- *"Generate a taproot wallet with a backup key"*
- *"Show me the wallets I've already generated"*
- *"Open the sweep page"*

---

## How It Works

The MCP server reuses the exact same crypto modules as the website:

```
mcp/mcp_server.js (Node.js)
  ├── js/bitcoin_crypto.js  — key generation (pure JS, same as browser)
  ├── js/qr_generator.js    — QR codes (pure JS, same as browser)
  └── js/bill_generator.js  — bill rendering (Canvas API, same as browser)
       └── @napi-rs/canvas  — provides createCanvas/loadImage in Node.js
```

---

## Building the .mcpb Bundle

To build the downloadable bundle for distribution:

```bash
cd mcp
./build.sh
```

This creates `mcp/dist/bitcoin-gift-wallet-v<version>.mcpb` (version from `manifest.json`) — a self-contained bundle with all JS modules, assets, and Node.js dependencies.

The bundle is built using `@anthropic-ai/mcpb`. In bundle mode, generated bills are saved to `~/bitcoin-gift-wallet/generated-bills/`.

### Releasing

GitHub builds the released bundle, in two steps. Each one is a pull request.

1. **Draft**: raise the version in `mcp/manifest.json`, `mcp/package.json` and `mcp/package-lock.json`, and write
   `mcp/release-notes/<version>.md`. After the merge, `release.yml` builds the bundle, compares every file in it with this
   repository, runs the MCP tests with it, and makes a draft release. An existing release is never changed; to build a draft again,
   delete it and start the workflow "Release draft" by hand.
2. **Publish**, only after the owner approved the draft: put `<version> <SHA-256 of the bundle>` into `mcp/approved-release`, in a pull
   request with nothing else. The checksum is in the "Release draft" run on `main` that made the draft; do not take it from the draft,
   whose file could have been replaced. After the merge, `release-publish.yml` publishes the draft if it holds exactly that file. The
   owner can also press "Publish release" on the draft. GitHub does not know who approved: whoever can merge to `main` can publish.

---

## Security Notes

- Private keys generated via OS CSPRNG (`crypto.getRandomValues()`)
- No network calls — all generation is local
- Bill PNGs saved to local disk only
- Claude sees the address and WIF in the tool result — use on a trusted machine only
