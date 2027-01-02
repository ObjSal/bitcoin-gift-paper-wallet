# ₿itcoin Gift Paper Wallet

A self-contained Bitcoin paper wallet generator that creates gift-ready Bitcoin bills as printable images. Generate a wallet, print the bill, load it with Bitcoin, and give it as a gift.

**Zero external dependencies.** All cryptography — secp256k1, SHA-256, RIPEMD-160, bech32/bech32m, ECDSA, Schnorr — is hand-rolled in pure JavaScript and runs entirely in your browser. No npm, no CDN, no third-party libraries. Works offline.

## Demo

<div align="center">

https://github.com/user-attachments/assets/b580e8f3-7807-47d5-8d5d-7137397fb7af

*Creating Bitcoin paper wallets across all networks in Claude Desktop via MCP*

</div>

## What It Does

1. **Generate** a Bitcoin paper wallet (SegWit or Taproot) with a printable bill image
2. **Sweep** funds from the paper wallet to any Bitcoin address
3. **Recover** funds using an optional backup key (Taproot script-path spend)

Each bill is printed on one side. It shows the public address and the private key, each as text and as a QR code, on a bill picture.

On the website you pick one of three bill designs: **Genesis note** (chosen at first), **Cypherpunk banknote** and **Terminal**.

## Who It's For

- **Gift givers** who want to give Bitcoin as a physical, tangible present
- **Bitcoin educators** teaching people about keys, addresses, and self-custody
- **Developers** who want a reference implementation of Bitcoin cryptography in pure JS, checked by a second one in Python
- **Claude users** who want to generate wallets directly from Claude Desktop or Claude Code via MCP
- **Anyone** who needs a simple, auditable paper wallet generator with no dependencies

## Quick Start

### Option 1: Use the Website (easiest)

Visit **[byteapps.com/bitcoin-gift-paper-wallet](https://byteapps.com/bitcoin-gift-paper-wallet/)** — no install needed. Works with mainnet and testnet4. All crypto runs in your browser.

### Option 2: Claude Desktop / Claude Code (via MCP)

Download the `.mcpb` bundle from the [latest GitHub release](https://github.com/ByteApps/bitcoin-gift-paper-wallet/releases) (named `bitcoin-gift-wallet-v<version>.mcpb`) and double-click to install. Then ask Claude:

- *"Generate a bitcoin paper wallet"*
- *"Create a taproot wallet with a backup key"*
- *"Make me 3 segwit gift wallets for holiday gifts"*

See the [MCP Server](#mcp-server-claude-desktop--claude-code) section for manual setup and more examples.

### Option 3: Run Locally (no dependencies)

```bash
# Clone the repo
git clone https://github.com/ByteApps/bitcoin-gift-paper-wallet.git
cd bitcoin-gift-paper-wallet

# Serve with any static file server
python3 -m http.server 8080

# Open http://localhost:8080 in your browser
```

That's it. All crypto, QR generation, and bill rendering happen client-side in JavaScript.

> **Bills made before 2026-12-31:** some private key QR codes do not work. See [how to check a bill and get the coins](docs/broken_private_key_qr.md).

### Option 4: Run with Python Server (for regtest testing)

```bash
# Start in standard mode: mainnet/testnet4 via mempool.space (needs only Python)
python3 server/server.py 8080

# Or start in regtest mode (requires Bitcoin Core: brew install bitcoin)
python3 server/server.py 8080 --regtest
```

Regtest mode starts a local `bitcoind`, creates a wallet, mines 101 blocks, and enables the faucet page. Transactions confirm instantly (1 block mined after each broadcast).

## How It Works

### Architecture

```
Static site:               All JS crypto → mempool.space API
Local Python server:       All JS crypto → regtest via server API (bitcoin-cli bridge)
```

All pages auto-detect the Python server on load via a `/api/health` probe. If no server is found, the regtest option and faucet link are hidden.

### Cryptography

Every cryptographic operation runs in your browser:

- **Key generation**: `crypto.getRandomValues()` (OS CSPRNG) with rejection sampling for valid secp256k1 range
- **Address derivation**: Pure JS secp256k1 point multiplication, bech32/bech32m encoding (BIP173/BIP350)
- **Signing**: ECDSA with RFC 6979 deterministic nonces (SegWit), Schnorr with BIP340 nonce derivation (Taproot)
- **Transaction construction**: Full SegWit v0 and Taproot v1 transaction building, sighash computation (BIP143/BIP341)

A second implementation in Python (`server/bitcoin_crypto.py`) is used by the tests only and is cross-validated against the JavaScript with 10 fixed test vectors.

### Address Types

| Type | Prefix | Description |
|------|--------|-------------|
| **SegWit** (P2WPKH) | `bc1q...` | Standard native SegWit. Widely supported by all wallets. |
| **Taproot** (P2TR) | `bc1p...` | Modern Taproot. Supports optional backup key for recovery. |

### Taproot Backup Key

When generating a Taproot address, you can optionally enable a **backup recovery key**. This creates a script tree with a single leaf containing `<backup_pubkey> OP_CHECKSIG`, allowing the giver to recover funds if the recipient loses the bill.

- **Bill shows**: Tweaked private key (for key-path spending via sweep page)
- **Giver keeps**: Backup key + internal pubkey (for script-path spending via recover page)

### SegWit Backup

An ordinary SegWit bill has no second key. **Download Backup** saves `bill_private_key_<start of the address>.json`, a copy of the bill's key with its address and network.

- **Whoever has the file can take the coins** until the recipient moves them. Move it somewhere safe: the Downloads folder is often copied to a cloud service.
- **To get the coins back**: enter the key from the file on the sweep page, not the recover page, and choose SegWit and the network from the file.

### SegWit Backup Key (experimental)

A SegWit bill with a separate backup key. To make one, choose SegWit, then tick **Separate Backup Key**. It is off by default. The sweep and recover pages handle it, and so does the Claude Desktop tool since version 1.5.3: `generate_segwit_wallet` with `backup_key`. Older versions of the tool find no coins on such a bill.

- **The bill** shows two keys and "collect.byteapps.com", which opens the sweep page; bills made before this, and those of the Claude Desktop tool up to 1.5.4, say "SegWit (backup key)" instead. It opens with the sweep page, type `segwit_backup`. Its address differs from the usual SegWit address of the same key, so other wallets show 0.
- **The backup file**, `segwit_backup_key_<start of the address>.json`, holds the backup key and not the bill's key. Save it with **Download Backup Key**; the page does not show the key. Import it on the recover page. Whoever has the file can take the coins. The `.json` that the Claude Desktop tool saves can be imported too, but it also holds the bill's key.
- **Which key spent the coins** shows in the transaction. Open it in a block explorer, show its details and count the items in the witness of each input:

  | Items | Spent with |
  |---|---|
  | two: signature, script | the bill's key: the recipient, or a giver who kept a copy |
  | three: signature, an empty item, script | the backup key: the giver, or somebody with the backup file |

  This is a strong hint, not proof: the bill's key also suffices to compute the backup key.

**The format is fixed for ever**, because such bills can hold real bitcoin since 2027-01-02. With it, the coins can also be moved without this site:

- **Link**: `sweep.html#wif=…&network=…&type=segwit_backup`, where `wif` is the bill's key.
- **Backup key**: `HMAC-SHA256(key, message)`, where the key is the bill's private key as 32 bytes, big-endian, and the message is the ASCII text `bitcoin-gift-paper-wallet/segwit-backup/v1`. The result, read big-endian, is the private key. It is the same on every network. If it is 0, not below the order of the curve, or the bill's key, there is no such bill.
- **Script**: `<bill public key> CHECKSIG IFDUP NOTIF <backup public key> CHECKSIG ENDIF`, both keys compressed. The address is its P2WSH address. As a descriptor for Bitcoin Core: `wsh(or_d(pk(<bill key>),pk(<backup key>)))`. To take the coins, put in the key you have as WIF and the other one as a public key in hex.
- **Backup file**: JSON with `warning`, `address`, `network`, `type`, `segwit_backup_private_key_wif`, `bill_public_key_hex`, `script_hex` and `private_descriptor`. The last one can be imported into Bitcoin Core.

Test vectors for all networks: `tests/fixtures/segwit_backup_vectors.json`.

### Networks

| Network | SegWit | Taproot | UTXO Source |
|---------|--------|---------|-------------|
| Mainnet | `bc1q...` | `bc1p...` | mempool.space API |
| Testnet4 | `tb1q...` | `tb1p...` | mempool.space/testnet4 API |
| Regtest | `bcrt1q...` | `bcrt1p...` | Local bitcoin-cli (requires server) |

## Testing

The project has comprehensive test coverage across JavaScript, Python, and end-to-end browser tests. GitHub Actions runs these on every pull request and push to `main`.

### Continuous Integration

Workflow: [`.github/workflows/ci.yml`](.github/workflows/ci.yml)

**Required status check to enable:** `All checks passed`

| Job | What it runs |
|-----|----------------|
| **Unit & MCP** | In-browser JS crypto suite (via Playwright runner), Python crypto tests, QR codes read back, server security tests, MCP server tests |
| **GitHub Pages static** | Serves the site under `/bitcoin-gift-paper-wallet/` with **no Python backend**, mocks `mempool.space`, and checks the generate, sweep and recover flows through signing and a mocked broadcast, plus the live-site security fixes (key only in the QR fragment, legacy `?wif=` cleanup, CSP) |
| **Regtest** | Installs a verified Bitcoin Core release, then runs the spending, SegWit backup key (format, and bills in the browser), Playwright UI, bill rescue, and MCP E2E suites |
| **Windows file opener** | Opens a bill through the Node MCP server on Windows and checks that shell characters in its name are not run as commands |
| **All checks passed** | Gate job that only succeeds when every job above is green |

Every suite also fails if it runs a different number of tests than it expects, so update the expected count when you add or remove one.

Skipped in CI (they need a funded private key outside CI): `tests/test_ui_playwright_testnet4.py` and `tests/test_segwit_backup_bills_testnet4.py`.

No CI test contacts `mempool.space`: the Pages and MCP server tests use canned responses, and the regtest suites use a local Bitcoin Core node.

**All suites with one command:** `python3 tests/run_all.py` prints one table; `--list` shows what runs on your computer and `--only qr,pages` picks some. On a fresh Ubuntu 24.04 machine (x86_64), such as a Claude cloud session, `scripts/cloud-setup.sh` installs everything they need. Every test file must be listed in `tests/run_all.py`, or it refuses to start.

```bash
# JavaScript crypto tests (browser UI)
open tests/test_bitcoin_crypto.html
# Same suite, fails the process on failure (what CI runs)
pip install playwright && playwright install chromium
python3 tests/run_js_crypto_tests.py

# Python crypto unit tests
python3 tests/test_bitcoin.py

# QR codes read back by an independent reader, bills included (requires Node, Pillow, Playwright)
python3 tests/test_qr_codes.py

# Local server security hardening checks
python3 tests/test_server_security.py

# Static GitHub Pages simulation (no backend; mempool mocked)
python3 tests/test_pages_static.py

# Regtest on-chain spending tests (requires Bitcoin Core)
python3 tests/test_regtest_spending.py

# SegWit bill with a separate backup key: format and spending (requires Bitcoin Core, Node)
python3 tests/test_segwit_backup_key.py

# The same bills in the browser: picture, PDF, every way in, mix-ups (requires Bitcoin Core, Node, requirements.txt)
python3 tests/test_segwit_backup_bills.py

# Playwright browser UI test (requires Bitcoin Core + Playwright)
pip install playwright && playwright install chromium
python3 tests/test_ui_playwright.py

# Rescue steps of docs/broken_private_key_qr.md (requires Bitcoin Core, Node, Pillow, Playwright)
python3 tests/test_broken_bill_rescue.py

# Testnet4 browser UI test (manual; requires pre-funded testnet4 address — not in CI)
python3 tests/test_ui_playwright_testnet4.py --wif "cXXX..." --address "tb1q..."

# SegWit bills with a backup key and real testnet4 coins (manual; keys are saved outside the repository)
# The funding key is read from TESTNET4_WIF and TESTNET4_ADDRESS, or from a file with these two lines (--key-file)
python3 tests/test_segwit_backup_bills_testnet4.py --save-to ~/testnet4-bills
python3 tests/test_segwit_backup_bills_testnet4.py --save-to ~/testnet4-bills --finish   # after a stopped run

# Node.js MCP server tests (requires npm ci in mcp/)
cd mcp && npm ci && cd ..
node tests/test_mcp_server.js

# Windows file opener check (Windows only; requires npm ci in mcp/)
node tests/test_mcp_windows_open.js

# MCP E2E tests (requires Bitcoin Core + npm ci in mcp/)
node tests/test_mcp_e2e.js
```

## Security

A full security assessment is available in [`docs/security_assessment.md`](docs/security_assessment.md). Key highlights:

**Strengths:**
- Zero external dependencies eliminates supply chain risk
- CSPRNG entropy via `crypto.getRandomValues()` (same OS kernel source as Bitcoin Core)
- RFC 6979 deterministic ECDSA nonces prevent catastrophic nonce reuse
- BIP340 Schnorr nonce derivation with auxiliary randomness
- All signing happens client-side in the browser — private keys never leave your machine
- Cross-validated against Python reference implementation with 10 fixed test vectors

**Recommendations for maximum security:**
- Generate wallets on an **offline/air-gapped computer**
- Use an **incognito/private browsing window** (disables most extensions)
- Print using a **direct USB-connected printer** (not a network printer)
- Verify the source code before use — it's fully auditable

## MCP Server (Claude Desktop / Claude Code)

Generate paper wallets directly from Claude using [MCP](https://modelcontextprotocol.io/) — no browser needed. Bill images render **inline in Claude Desktop conversations** via MCP Apps. The server reuses the project's own crypto modules, the same files as the website.

### Option 1: Download the .mcpb bundle (easiest)

Download the `.mcpb` bundle from the [latest GitHub release](https://github.com/ByteApps/bitcoin-gift-paper-wallet/releases) (named `bitcoin-gift-wallet-v<version>.mcpb`) and double-click to install in Claude Desktop. No extra software required — Claude Desktop includes its own Node.js runtime.

> **Note:** The .mcpb bundle includes pre-compiled native binaries for macOS (ARM & Intel), Windows (x64), and Linux (x64 & ARM64). It has been tested on macOS — if you encounter issues on Windows or Linux, please [open an issue](https://github.com/ByteApps/bitcoin-gift-paper-wallet/issues) so we can fix it.

### Option 2: Node.js manual setup (from source)

```bash
cd mcp && npm install
```

Add to your Claude Desktop config (`~/Library/Application Support/Claude/claude_desktop_config.json`):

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

> **You use the former Python version?** It was removed. Follow option 2. Your bills stay in `generated-bills/` of this folder, and the server finds them there. The `.mcpb` bundle does not: it uses `~/bitcoin-gift-wallet/generated-bills/`.

Both options expose the same tools. Restart Claude Desktop after editing the config, then ask Claude: *"Generate a taproot paper wallet"*.

See [`docs/mcp_setup.md`](docs/mcp_setup.md) for Claude Code configuration and more details.

### MCP Tools

| Tool | Description |
|------|-------------|
| `generate_segwit_wallet` | Generate a SegWit (bc1q...) wallet + bill image, with optional separate backup key (experimental) |
| `generate_taproot_wallet` | Generate a Taproot (bc1p...) wallet, with optional backup key |
| `check_balance` | Check the Bitcoin balance of any address |
| `check_all_balances` | Check balances of all generated wallets at once |
| `sweep_wallet` | Sweep all funds from a paper wallet to a destination address (with optional tip) |
| `recover_wallet` | Recover funds using the backup key (Taproot, or SegWit with a backup key, with optional tip) |
| `open_wallet_app` | Open the web app (generator, sweep, or recover page) |
| `list_generated_wallets` | List previously generated bill images |
| `open_wallet_bill` | Open a specific bill by filename |

### Testing on Regtest

You can use the MCP tools with a local regtest network for testing. This lets you generate wallets, fund them with test Bitcoin, and sweep/recover — all without real funds.

The `.mcpb` bundle ships with `REGTEST_SERVER_URL=http://127.0.0.1:8080` pre-configured, so you only need to start the regtest server:

1. **Install Bitcoin Core** and start the regtest server:

```bash
brew install bitcoin                         # macOS
python3 server/server.py 8080 --regtest      # starts bitcoind + server
```

2. **Restart Claude Desktop**, then ask Claude:

- *"Generate a regtest taproot wallet with backup key"*
- *"Fund the wallet with 1 BTC"* (uses the regtest faucet)
- *"How much bitcoin do I have?"*
- *"Sweep my paper wallet to bcrt1q..."*

Transactions confirm instantly on regtest (1 block mined after each broadcast).

**Overriding the regtest URL:** If your server runs on a different port, add an `env` block to your Claude Desktop config (`~/Library/Application Support/Claude/claude_desktop_config.json`):

```json
{
  "mcpServers": {
    "bitcoin-gift-wallet": {
      "env": {
        "REGTEST_SERVER_URL": "http://127.0.0.1:9090"
      }
    }
  }
}
```

The env var only affects regtest operations — mainnet and testnet4 always use mempool.space directly.

### Example Prompts

Once the MCP server is installed, try asking Claude:

- *"Generate a bitcoin paper wallet"*
- *"Create a taproot wallet with a backup key"*
- *"Make me a segwit gift wallet on testnet"*
- *"Generate 3 taproot paper wallets for holiday gifts"*
- *"How much bitcoin do I have?"*
- *"Check the balance of bc1q..."*
- *"Sweep my paper wallet to bc1q..."*
- *"Show me the wallets I've already generated"*
- *"Open the sweep page so I can send funds from a paper wallet"*

## Project Structure

### Pages

| Page | Description |
|------|-------------|
| **Generator** (`index.html`) | Create wallets and print bills — SegWit (P2WPKH) or Taproot (P2TR) |
| **Sweep** (`sweep.html`) | Recipient enters the private key from the bill to send funds to their own wallet |
| **Recover** (`recover.html`) | Giver uses the backup key of a Taproot bill, or the backup file of a SegWit bill with a backup key, to recover funds |
| **Faucet** (`faucet.html`) | Fund addresses with test Bitcoin on a local regtest network (requires server) |
| **Donate** (`donate.html`) | Support the project with a Bitcoin donation |

### Directory Layout

```
index.html                          # Generator page
sweep.html                          # Recipient sweep page
recover.html                        # Backup recovery page
faucet.html                         # Regtest faucet page
donate.html                         # Donation page
js/
    bitcoin_crypto.js               # Pure JS Bitcoin cryptography (zero dependencies)
    qr_generator.js                 # Pure JS QR code generation
    bill_generator.js               # HTML5 Canvas bill rendering
assets/
    bills/                          # The bill pictures of the three designs (1843x784), and a thumbnail of each
    donate_qr.png                   # Donation QR code
art/                                # Scripts that draw the bill pictures; not part of the site
server/
    server.py                       # Local HTTP server, with a regtest node for tests
    bitcoin_crypto.py               # Second implementation in Python, for tests
mcp/
    mcp_server.js                   # MCP server
    manifest.json                   # MCPB bundle manifest
    package.json                    # Node.js dependencies
    build.sh                        # Build .mcpb bundle for distribution
tests/
    test_bitcoin_crypto.html        # In-browser JS test suite
    run_js_crypto_tests.py          # Playwright runner that fails CI on JS suite failure
    run_all.py                      # Runs every suite and prints one table
    test_bitcoin.py                 # Python crypto unit tests
    test_qr_codes.py                # QR codes read back, bills included
    qr_reader.py                    # The reader: runs vendor/jsQR.js in Node
    fixtures/                       # QR digests and their script, frozen vectors of the SegWit backup key
    vendor/                         # jsQR 1.4.0 (Apache-2.0), used by tests only
    test_server_security.py         # Local server bind/CORS/CSP checks
    test_pages_static.py            # GitHub Pages static-site simulation
    test_regtest_spending.py        # On-chain spending tests
    test_segwit_backup_key.py       # SegWit bill with a separate backup key (regtest)
    test_segwit_backup_bills.py     # The same bills in the browser (regtest)
    test_segwit_backup_bills_testnet4.py  # The same with real testnet4 coins (manual / not in CI)
    backup_bill_steps.py            # The steps that these two share
    test_ui_playwright.py           # Playwright browser UI test (regtest)
    test_broken_bill_rescue.py      # Rescue steps of docs/broken_private_key_qr.md (regtest)
    test_ui_playwright_testnet4.py  # Testnet4 Playwright test (manual / not in CI)
    test_mcp_server.js              # MCP server tests
    test_mcp_e2e.js                 # MCP E2E tests with regtest
.github/workflows/ci.yml            # GitHub Actions CI (required check: CI)
scripts/ci/install-bitcoin-core.sh  # Verified Bitcoin Core install for CI
docs/
    security_assessment.md          # Full security assessment
    mcp_setup.md                    # MCP server setup guide
```

## Support This Project

Building and maintaining zero-dependency Bitcoin tools takes time, caffeine, and compute. If you find this project useful, consider buying me a coffee — with Bitcoin!

<div align="center">

<img src="assets/donate_qr.png" alt="Donate Bitcoin" width="200">

**`bc1qkmg7qek6vuuw6hqp9sm06krzcr7pwd5jhcr43f`**

</div>

Your donation helps cover the cost of Claude (the AI that helped build this), keeps the coffee flowing, and fuels development of more open-source Bitcoin tools. No VC funding, no ads, no tracking — just open-source code and generous supporters like you.

## License

This project is provided as-is, without warranty of any kind. The author is not responsible for any loss of funds. Always verify addresses and back up private keys before sending real Bitcoin.
