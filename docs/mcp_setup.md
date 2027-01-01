# Bitcoin Gift Wallet — MCP Server Setup

## One-Click Install (.mcpb bundle)

Download the `.mcpb` bundle from the [latest GitHub release](https://github.com/ByteApps/bitcoin-gift-paper-wallet/releases) (named `bitcoin-gift-wallet-v<version>.mcpb`) and double-click to install in Claude Desktop. No Node.js, npm, or manual configuration required.

---

## Manual Setup (from source)

Two MCP server implementations are provided: **Node.js** (recommended) and **Python**. Both expose the same tools and reuse the project's existing crypto modules.

## Node.js MCP Server (recommended)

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

## Python MCP Server

### 1. Install dependencies (one-time)

```bash
pip install "mcp>=1.30,<2" Pillow
```

### 2. Add to Claude Desktop config

```json
{
  "mcpServers": {
    "bitcoin-gift-wallet": {
      "command": "python3",
      "args": ["/path/to/bitcoin-gift-paper-wallet/mcp/mcp_server.py"]
    }
  }
}
```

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
| `generate_segwit_wallet` | Generate a SegWit (bc1q...) wallet + display bill inline |
| `generate_taproot_wallet` | Generate a Taproot (bc1p...) wallet, with optional backup key |
| `check_balance` | Check the balance of an address via mempool.space (or regtest) |
| `check_all_balances` | Check balances of all previously generated wallets |
| `sweep_wallet` | Sweep all funds from a paper wallet to a destination address, with optional tip |
| `recover_wallet` | Recover funds using the backup key (script-path spend), with optional tip |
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

The MCP servers reuse the exact same crypto modules as the website:

```
mcp/mcp_server.js (Node.js)
  ├── js/bitcoin_crypto.js  — key generation (pure JS, same as browser)
  ├── js/qr_generator.js    — QR codes (pure JS, same as browser)
  └── js/bill_generator.js  — bill rendering (Canvas API, same as browser)
       └── @napi-rs/canvas  — provides createCanvas/loadImage in Node.js

mcp/mcp_server.py (Python)
  ├── server/bitcoin_crypto.py  — key generation (Python reference)
  └── server/bill_generator.py  — bill rendering (Pillow)
```

---

## Building the .mcpb Bundle

To build the downloadable bundle for distribution:

```bash
cd mcp
./build.sh
```

This creates `mcp/dist/bitcoin-gift-wallet-v<version>.mcpb` (version from `manifest.json`) — a self-contained bundle with all JS modules, assets, and Node.js dependencies. Upload to GitHub Releases for distribution.

The bundle is built using `@anthropic-ai/mcpb`. In bundle mode, generated bills are saved to `~/bitcoin-gift-wallet/generated-bills/`.

---

## Security Notes

- Private keys generated via OS CSPRNG (`crypto.getRandomValues()` / `secrets.token_bytes()`)
- No network calls — all generation is local
- Bill PNGs saved to local disk only
- Claude sees the address and WIF in the tool result — use on a trusted machine only
