"""
Local web server for the Bitcoin Gift Wallet pages, for tests and for trying them.
Serves the HTML frontend, looks up UTXOs, broadcasts signed transactions and
runs a throwaway regtest node. No route receives a key: the pages and
mcp_server.js sign by themselves.
"""

import json
import os
import resource
import shutil
import signal
import subprocess
import sys
import tempfile
import time
from pathlib import Path
from http.server import HTTPServer, SimpleHTTPRequestHandler
from urllib.parse import urlparse
from urllib.request import urlopen, Request

# Resolve file paths relative to this script's directory
_DIR = os.path.dirname(os.path.abspath(__file__))
_PROJECT_ROOT = os.path.dirname(_DIR)

# Global regtest node — set when running with --regtest
_regtest_node = None


# ============================================================
# Managed regtest node (started with --regtest flag)
# ============================================================

class RegtestNode:
    """Manage a Bitcoin Core regtest node for local development/testing."""

    def __init__(self):
        self.datadir = tempfile.mkdtemp(prefix="btc_regtest_")
        self.process = None
        self.rpc_port = 18443
        self.wallet_name = "giftwallet"

    def _cli(self, *args, wallet=None, timeout=30):
        """Run bitcoin-cli with managed node credentials."""
        cmd = [
            "bitcoin-cli",
            f"-datadir={self.datadir}",
            "-regtest",
            f"-rpcport={self.rpc_port}",
            "-rpcuser=test",
            "-rpcpassword=test",
        ]
        if wallet:
            cmd.append(f"-rpcwallet={wallet}")
        cmd.extend(args)

        proc = subprocess.Popen(
            cmd, stdout=subprocess.PIPE, stderr=subprocess.PIPE,
            stdin=subprocess.DEVNULL,
        )
        try:
            stdout, stderr = proc.communicate(timeout=timeout)
        except subprocess.TimeoutExpired:
            proc.kill()
            proc.wait(timeout=5)
            raise RuntimeError(
                f"bitcoin-cli {' '.join(args)} timed out after {timeout}s"
            )

        stdout_str = stdout.decode("utf-8", errors="replace").strip()
        stderr_str = stderr.decode("utf-8", errors="replace").strip()

        if proc.returncode != 0:
            raise RuntimeError(
                f"bitcoin-cli {' '.join(args)} failed (rc={proc.returncode}): "
                f"{stderr_str}"
            )
        return stdout_str

    def start(self):
        """Start bitcoind in regtest mode with a funded wallet."""
        print(f"  Starting bitcoind (datadir: {self.datadir})...")

        # Detect version
        try:
            ver_out = subprocess.run(
                ["bitcoind", "--version"], capture_output=True, text=True,
                timeout=10,
            ).stdout
            print(f"  {ver_out.strip().splitlines()[0]}")
        except Exception:
            pass

        # Write bitcoin.conf
        conf_path = os.path.join(self.datadir, "bitcoin.conf")
        with open(conf_path, "w") as f:
            f.write("regtest=1\nserver=1\ntxindex=1\n")
            f.write("rpcuser=test\nrpcpassword=test\n")
            f.write("[regtest]\n")
            f.write(f"rpcport={self.rpc_port}\n")
            f.write("fallbackfee=0.00001\n")

        # macOS fix: concrete file descriptor limit (unlimited = -1 crashes bitcoind)
        soft, hard = resource.getrlimit(resource.RLIMIT_NOFILE)
        if soft == resource.RLIM_INFINITY or soft < 1024:
            resource.setrlimit(resource.RLIMIT_NOFILE, (4096, hard))

        # Start bitcoind (foreground, devnull to prevent pipe buffer deadlock)
        self.process = subprocess.Popen(
            ["bitcoind", f"-datadir={self.datadir}", "-regtest", "-daemon=0"],
            stdout=subprocess.DEVNULL, stderr=subprocess.DEVNULL,
        )

        # Wait for ready
        for i in range(30):
            try:
                info = self._cli("getblockchaininfo", timeout=10)
                if "regtest" in info:
                    print("  bitcoind is ready.")
                    break
            except RuntimeError:
                pass
            time.sleep(1)
        else:
            raise RuntimeError("bitcoind failed to start within 30 seconds")

        # Create descriptor wallet (handle stale state gracefully)
        try:
            self._cli("-named", "createwallet",
                      f"wallet_name={self.wallet_name}",
                      "descriptors=true")
            print("  Created descriptor wallet.")
        except RuntimeError as e:
            if "already exists" in str(e):
                try:
                    self._cli("loadwallet", self.wallet_name)
                    print("  Loaded existing wallet.")
                except RuntimeError as e2:
                    if "already loaded" in str(e2):
                        print("  Wallet already loaded.")
                    else:
                        raise
            else:
                raise

        # Mine initial blocks (101 for mature coinbase)
        mining_addr = self._cli("getnewaddress", wallet=self.wallet_name)
        self._cli("generatetoaddress", "101", mining_addr,
                  wallet=self.wallet_name)
        print("  Mined 101 blocks (coinbase mature).")

    def stop(self):
        """Stop bitcoind and clean up temp datadir."""
        if self.process:
            try:
                self._cli("stop", timeout=10)
                self.process.wait(timeout=15)
            except Exception:
                try:
                    self.process.kill()
                    self.process.wait(timeout=5)
                except Exception:
                    pass
        if os.path.exists(self.datadir):
            shutil.rmtree(self.datadir, ignore_errors=True)
        print("  bitcoind stopped and cleaned up.")

    def fund_address(self, address, amount_btc="1.0"):
        """Fund an address: create tx → sign → broadcast → mine 1 block."""
        outputs_json = json.dumps([{address: float(amount_btc)}])
        raw_hex = self._cli("createrawtransaction", "[]", outputs_json,
                            wallet=self.wallet_name)
        funded_json = self._cli("fundrawtransaction", raw_hex,
                                wallet=self.wallet_name)
        funded = json.loads(funded_json)
        signed_json = self._cli("signrawtransactionwithwallet", funded["hex"],
                                wallet=self.wallet_name)
        signed = json.loads(signed_json)
        if not signed.get("complete"):
            raise RuntimeError(f"Signing incomplete: {signed}")
        txid = self._cli("sendrawtransaction", signed["hex"])
        # Mine to confirm
        self.mine(1)
        return txid

    def mine(self, blocks=1):
        """Mine blocks to confirm pending transactions."""
        mining_addr = self._cli("getnewaddress", wallet=self.wallet_name)
        self._cli("generatetoaddress", str(blocks), mining_addr,
                  wallet=self.wallet_name)

    def get_new_address(self):
        """Get a fresh address from the regtest wallet."""
        return self._cli("getnewaddress", wallet=self.wallet_name)


# ============================================================
# UTXO lookup and broadcast helpers
# ============================================================

def _mempool_base_url(network):
    """Return the mempool.space base API URL for the given network."""
    if network == "testnet4":
        return "https://mempool.space/testnet4/api"
    elif network == "signet":
        return "https://mempool.space/signet/api"
    else:
        return "https://mempool.space/api"


def _fetch_utxos_mempool(address, network):
    """Fetch UTXOs from mempool.space API (mainnet/testnet/signet)."""
    url = f"{_mempool_base_url(network)}/address/{address}/utxo"
    req = Request(url, headers={"User-Agent": "BitcoinGiftWallet/1.0"})
    resp = urlopen(req, timeout=15)
    data = json.loads(resp.read().decode("utf-8"))
    utxos = []
    for u in data:
        utxos.append({
            "txid": u["txid"],
            "vout": u["vout"],
            "value_sat": u["value"],
            "confirmed": u.get("status", {}).get("confirmed", False),
        })
    return utxos


def _fetch_utxos_regtest(address):
    """Fetch UTXOs from a local regtest node using scantxoutset."""
    try:
        result = subprocess.run(
            ["bitcoin-cli", "-regtest",
             "-rpcuser=test", "-rpcpassword=test", "-rpcport=18443",
             "scantxoutset", "start", json.dumps([f"addr({address})"])],
            capture_output=True, text=True, timeout=30
        )
        if result.returncode != 0:
            raise RuntimeError(f"bitcoin-cli error: {result.stderr.strip()}")
        data = json.loads(result.stdout)
        utxos = []
        for u in data.get("unspents", []):
            utxos.append({
                "txid": u["txid"],
                "vout": u["vout"],
                "value_sat": int(round(u["amount"] * 1e8)),
                "confirmed": True,
            })
        return utxos
    except FileNotFoundError:
        raise RuntimeError("bitcoin-cli not found. Is Bitcoin Core installed?")


def fetch_utxos(address, network):
    """Fetch UTXOs for an address on the specified network."""
    if network == "regtest":
        return _fetch_utxos_regtest(address)
    else:
        return _fetch_utxos_mempool(address, network)


def _broadcast_mempool(raw_hex, network):
    """Broadcast a raw transaction via mempool.space API."""
    url = f"{_mempool_base_url(network)}/tx"
    req = Request(url, data=raw_hex.encode("utf-8"),
                  headers={"Content-Type": "text/plain"},
                  method="POST")
    resp = urlopen(req, timeout=15)
    txid = resp.read().decode("utf-8").strip()
    return txid


def _broadcast_regtest(raw_hex):
    """Broadcast a raw transaction to local regtest node.

    If the managed regtest node is running, auto-mines 1 block so the
    transaction is immediately confirmed (otherwise regtest txs stay
    in mempool forever).
    """
    result = subprocess.run(
        ["bitcoin-cli", "-regtest",
         "-rpcuser=test", "-rpcpassword=test", "-rpcport=18443",
         "sendrawtransaction", raw_hex],
        capture_output=True, text=True, timeout=15
    )
    if result.returncode != 0:
        raise RuntimeError(f"Broadcast failed: {result.stderr.strip()}")
    txid = result.stdout.strip()

    # Auto-mine so the tx is confirmed immediately
    if _regtest_node:
        try:
            _regtest_node.mine(1)
        except Exception:
            pass  # non-fatal — tx is broadcast even if mine fails

    return txid


def broadcast_tx(raw_hex, network):
    """Broadcast a raw transaction on the specified network."""
    if network == "regtest":
        return _broadcast_regtest(raw_hex)
    else:
        return _broadcast_mempool(raw_hex, network)


# ============================================================
# Request handler
# ============================================================

# CSP applied as an HTTP header (frame-ancestors only works via headers, not meta).
_CSP = (
    "default-src 'self'; base-uri 'self'; form-action 'self'; "
    "script-src 'self' 'unsafe-inline'; style-src 'self' 'unsafe-inline'; "
    "img-src 'self' data: blob:; connect-src 'self' https://mempool.space; "
    "object-src 'none'; frame-src 'none'; frame-ancestors 'none'"
)


def _is_local_origin(origin):
    """Return True if Origin is a localhost / 127.0.0.1 URL (any port)."""
    if not origin:
        return False
    try:
        parsed = urlparse(origin)
    except Exception:
        return False
    if parsed.scheme not in ("http", "https"):
        return False
    host = (parsed.hostname or "").lower()
    return host in ("localhost", "127.0.0.1", "::1")


def _is_private(path, root):
    """Return True if path leads to a saved bill or to a hidden file, or to a
    folder of either kind.

    Looks at the real file behind links. A folder named generated-bills is
    refused anywhere in the project (another checkout can lie there) and in any
    capitals. samefile finds the folder when it is itself a link.

    Hidden is what has a name with a leading dot, or lies below one, in the
    request or in the real path. Folders that the project itself lies in do not
    count, so a project below ~/.local works, and so does a link to its neighbour.
    """
    try:
        if any(name.startswith(".") for name in Path(path).relative_to(root).parts):
            return True
        root = Path(root).resolve()
        bills = root / "generated-bills"
        real = Path(path).resolve()
        for folder in (real, *real.parents):
            if folder == root:
                return False
            if folder.name.casefold() == bills.name:
                return True
            if folder.name.startswith(".") and folder not in root.parents:
                return True
            if folder.exists() and bills.exists() and folder.samefile(bills):
                return True
        return False
    except (OSError, ValueError, RuntimeError):
        return True  # cannot tell, so not served


class WalletHandler(SimpleHTTPRequestHandler):
    """HTTP request handler for the wallet generator."""

    def __init__(self, *args, **kwargs):
        super().__init__(*args, directory=_PROJECT_ROOT, **kwargs)

    def _cors_origin(self):
        """Allow CORS only from localhost origins (same-machine tooling)."""
        origin = self.headers.get("Origin")
        if _is_local_origin(origin):
            return origin
        return None

    def _add_security_headers(self):
        self.send_header("Content-Security-Policy", _CSP)
        self.send_header("Referrer-Policy", "no-referrer")
        self.send_header("X-Frame-Options", "DENY")
        self.send_header("X-Content-Type-Options", "nosniff")

    def _add_cors_headers(self):
        allowed = self._cors_origin()
        if allowed:
            self.send_header("Access-Control-Allow-Origin", allowed)
            self.send_header("Vary", "Origin")

    def send_head(self):
        """Every file for GET and HEAD comes through here, except the four
        pages that do_GET names. Saved bills hold private keys, and .git or
        .env can hold a token: they get the answer of a file that does not
        exist, whether they do or not.
        """
        path = self.translate_path(self.path)
        # For a folder, the base class serves the index page in it.
        if any(_is_private(os.path.join(path, name), self.directory)
               for name in ("", "index.html", "index.htm")):
            self.send_error(404, "File not found")
            return None
        return super().send_head()

    def do_GET(self):
        parsed = urlparse(self.path)

        if parsed.path == "/" or parsed.path == "/index.html":
            self._serve_file("index.html", "text/html")
        elif parsed.path == "/sweep.html":
            self._serve_file("sweep.html", "text/html")
        elif parsed.path == "/recover.html":
            self._serve_file("recover.html", "text/html")
        elif parsed.path == "/faucet.html":
            self._serve_file("faucet.html", "text/html")
        elif parsed.path == "/api/health":
            self._handle_health()
        else:
            super().do_GET()

    def do_POST(self):
        parsed = urlparse(self.path)
        body = self._read_json_body()
        if body is None:
            return  # error already sent

        if parsed.path == "/api/utxos":
            self._handle_utxos(body)
        elif parsed.path == "/api/faucet":
            self._handle_faucet(body)
        elif parsed.path == "/api/mine":
            self._handle_mine(body)
        elif parsed.path == "/api/broadcast":
            self._handle_broadcast(body)
        else:
            self._send_json({"error": "Not found"}, 404)

    def do_OPTIONS(self):
        """Handle CORS preflight requests (localhost origins only)."""
        allowed = self._cors_origin()
        if not allowed:
            self.send_response(403)
            self.end_headers()
            return
        self.send_response(204)
        self.send_header("Access-Control-Allow-Origin", allowed)
        self.send_header("Access-Control-Allow-Methods", "GET, POST, OPTIONS")
        self.send_header("Access-Control-Allow-Headers", "Content-Type")
        self.send_header("Vary", "Origin")
        self.end_headers()

    def _read_json_body(self):
        """Read and parse JSON request body. Returns dict or sends error."""
        content_length = int(self.headers.get("Content-Length", 0))
        body = self.rfile.read(content_length)
        try:
            return json.loads(body) if body else {}
        except json.JSONDecodeError:
            self._send_json({"error": "Invalid JSON"}, 400)
            return None

    def _serve_file(self, filename, content_type):
        filepath = os.path.join(_PROJECT_ROOT, filename)
        try:
            with open(filepath, "rb") as f:
                content = f.read()
            self.send_response(200)
            self.send_header("Content-Type", content_type)
            self.send_header("Content-Length", len(content))
            self._add_security_headers()
            self.end_headers()
            self.wfile.write(content)
        except FileNotFoundError:
            self.send_error(404)

    def _send_json(self, data, status=200):
        response = json.dumps(data).encode("utf-8")
        self.send_response(status)
        self.send_header("Content-Type", "application/json")
        self.send_header("Content-Length", len(response))
        self._add_cors_headers()
        self._add_security_headers()
        self.end_headers()
        self.wfile.write(response)

    # ------------------------------------------------------------------
    # UTXO lookup (shared by sweep and recover pages)
    # ------------------------------------------------------------------

    def _handle_utxos(self, params):
        """Look up UTXOs for an address on the specified network.
        POST /api/utxos  {address, network}
        """
        address = params.get("address")
        network = params.get("network", "mainnet")

        if not address:
            self._send_json({"error": "Missing address"}, 400)
            return

        try:
            utxos = fetch_utxos(address, network)
            total_sat = sum(u["value_sat"] for u in utxos)
            self._send_json({
                "success": True,
                "address": address,
                "utxos": utxos,
                "total_sat": total_sat,
                "count": len(utxos),
            })
        except Exception as e:
            self._send_json({"error": str(e)}, 500)

    # ------------------------------------------------------------------
    # Faucet: fund addresses on regtest
    # ------------------------------------------------------------------

    def _handle_faucet(self, params):
        """Fund an address on regtest via the managed node.
        POST /api/faucet  {address, amount}
        """
        if not _regtest_node:
            self._send_json(
                {"error": "Faucet requires --regtest mode"}, 400)
            return

        address = params.get("address")
        amount = params.get("amount", "1.0")

        if not address:
            self._send_json({"error": "Missing address"}, 400)
            return

        try:
            amount_str = str(float(amount))
            txid = _regtest_node.fund_address(address, amount_str)
            self._send_json({
                "success": True,
                "txid": txid,
                "address": address,
                "amount_btc": amount_str,
                "amount_sat": int(float(amount_str) * 1e8),
            })
        except Exception as e:
            self._send_json({"error": str(e)}, 500)

    def _handle_mine(self, params):
        """Mine blocks on regtest.
        POST /api/mine  {blocks}
        """
        if not _regtest_node:
            self._send_json(
                {"error": "Mining requires --regtest mode"}, 400)
            return

        blocks = int(params.get("blocks", 1))
        if blocks < 1 or blocks > 100:
            self._send_json({"error": "blocks must be 1-100"}, 400)
            return

        try:
            _regtest_node.mine(blocks)
            self._send_json({
                "success": True,
                "blocks_mined": blocks,
            })
        except Exception as e:
            self._send_json({"error": str(e)}, 500)

    def _handle_health(self):
        """GET /api/health — Server availability check for dual-mode pages."""
        self._send_json({
            "status": "ok",
            "regtest": _regtest_node is not None,
        })

    def _handle_broadcast(self, params):
        """POST /api/broadcast  {raw_hex, network}
        Broadcast a raw signed transaction.  Used by the client-side JS
        sweep/recover pages in dual-mode (regtest via server, mainnet/testnet4
        via mempool.space directly from the browser).
        """
        raw_hex = params.get("raw_hex", "")
        network = params.get("network", "regtest")

        if not raw_hex:
            self._send_json({"error": "raw_hex is required"}, 400)
            return

        try:
            txid = broadcast_tx(raw_hex, network)
            self._send_json({"txid": txid})
        except Exception as e:
            self._send_json({"error": str(e)}, 500)

    def log_message(self, format, *args):
        """Override to show cleaner logs."""
        sys.stderr.write(f"[Server] {args[0]}\n")


class ReusableTCPServer(HTTPServer):
    """HTTPServer subclass that sets SO_REUSEADDR to avoid 'Address already in use'."""
    allow_reuse_address = True
    allow_reuse_port = True


def run_server(port=8080, regtest=False, bind="127.0.0.1"):
    """Start the HTTP server, optionally with a managed regtest node.

    Binds to localhost by default: the server hands out every file of the
    project except the saved bills in generated-bills/ and hidden files and
    folders, such as .git. Pass bind='0.0.0.0' to listen on all interfaces.
    """
    global _regtest_node

    if regtest:
        # Check Bitcoin Core is installed
        for binary in ["bitcoind", "bitcoin-cli"]:
            if shutil.which(binary) is None:
                print(f"ERROR: '{binary}' not found in PATH.")
                print("Install Bitcoin Core: brew install bitcoin (macOS)")
                sys.exit(1)

        print("=" * 60)
        print("Starting Bitcoin Core regtest node...")
        print("=" * 60)
        _regtest_node = RegtestNode()
        _regtest_node.start()
        print()

    server = ReusableTCPServer((bind, port), WalletHandler)
    host_label = "localhost" if bind in ("127.0.0.1", "localhost", "::1") else bind
    print(f"Bitcoin Gift Wallet Server running on http://{host_label}:{port}")
    print(f"  Bind:      {bind}:{port}")
    print(f"  Generator: http://{host_label}:{port}/")
    print(f"  Sweep:     http://{host_label}:{port}/sweep.html")
    print(f"  Recover:   http://{host_label}:{port}/recover.html")
    if regtest:
        print(f"  Faucet:    http://{host_label}:{port}/faucet.html")
        print(f"\n  Mode: REGTEST (test coins, no real value)")
    if bind == "0.0.0.0":
        print("\n  WARNING: Bound to all interfaces. Everyone on the network can use")
        print("  this server and read every file of this project, except hidden ones")
        print("  and the folder generated-bills/. Keep no copies of bills elsewhere in the project.")
    print("\nPress Ctrl+C to stop")

    def stop(_signal, _frame):
        raise KeyboardInterrupt

    # A plain kill must stop our bitcoind too, or it keeps running and holds its port.
    signal.signal(signal.SIGTERM, stop)
    try:
        server.serve_forever()
    except KeyboardInterrupt:
        print("\nShutting down...")
        server.server_close()
        if _regtest_node:
            _regtest_node.stop()
            _regtest_node = None
        print("Done.")


if __name__ == "__main__":
    # Parse args: [port] [--regtest] [--bind ADDR]
    port = 8080
    regtest = False
    bind = "127.0.0.1"
    args = sys.argv[1:]
    i = 0
    while i < len(args):
        arg = args[i]
        if arg == "--regtest":
            regtest = True
        elif arg == "--bind":
            if i + 1 >= len(args):
                print("ERROR: --bind requires an address (e.g. 127.0.0.1 or 0.0.0.0)")
                sys.exit(1)
            bind = args[i + 1]
            i += 1
        elif arg.startswith("--bind="):
            bind = arg.split("=", 1)[1]
        else:
            try:
                port = int(arg)
            except ValueError:
                print(f"Unknown argument: {arg}")
                print("Usage: python3 server.py [port] [--regtest] [--bind ADDR]")
                sys.exit(1)
        i += 1

    run_server(port, regtest=regtest, bind=bind)
