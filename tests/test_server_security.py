#!/usr/bin/env python3
"""Security hardening checks for the local HTTP server."""

import os
import sys
import threading
import urllib.error
import urllib.request

sys.path.insert(0, os.path.join(os.path.dirname(os.path.abspath(__file__)), "..", "server"))

from server import ReusableTCPServer, WalletHandler, _is_local_origin  # noqa: E402


def test_is_local_origin():
    assert _is_local_origin("http://localhost:8080")
    assert _is_local_origin("http://127.0.0.1:9")
    assert _is_local_origin("https://localhost")
    assert not _is_local_origin("https://evil.example")
    assert not _is_local_origin("null")
    assert not _is_local_origin("")
    assert not _is_local_origin(None)
    print("OK  _is_local_origin allowlist")


def test_cors_and_bind_headers():
    httpd = ReusableTCPServer(("127.0.0.1", 0), WalletHandler)
    port = httpd.server_address[1]
    thread = threading.Thread(target=httpd.serve_forever, daemon=True)
    thread.start()
    try:
        # Same-origin style health check (no Origin) works
        with urllib.request.urlopen(f"http://127.0.0.1:{port}/api/health", timeout=5) as resp:
            body = resp.read()
            assert b'"status": "ok"' in body or b'"status":"ok"' in body
            assert resp.headers.get("Access-Control-Allow-Origin") is None
            assert resp.headers.get("Content-Security-Policy")
            assert resp.headers.get("Referrer-Policy") == "no-referrer"
            assert resp.headers.get("X-Frame-Options") == "DENY"
        print("OK  health response has CSP/referrer/frame deny, no wildcard CORS")

        # Localhost Origin is reflected
        req = urllib.request.Request(
            f"http://127.0.0.1:{port}/api/health",
            headers={"Origin": f"http://localhost:{port}"},
        )
        with urllib.request.urlopen(req, timeout=5) as resp:
            assert resp.headers.get("Access-Control-Allow-Origin") == f"http://localhost:{port}"
        print("OK  localhost Origin is allowed for CORS")

        # Foreign Origin is not reflected
        req = urllib.request.Request(
            f"http://127.0.0.1:{port}/api/health",
            headers={"Origin": "https://evil.example"},
        )
        with urllib.request.urlopen(req, timeout=5) as resp:
            assert resp.headers.get("Access-Control-Allow-Origin") is None
        print("OK  foreign Origin does not get Access-Control-Allow-Origin")

        # HTML pages include CSP meta (defense in depth with header)
        with urllib.request.urlopen(f"http://127.0.0.1:{port}/sweep.html", timeout=5) as resp:
            html = resp.read().decode("utf-8", errors="replace")
            assert "Content-Security-Policy" in html
            assert 'name="referrer" content="no-referrer"' in html
            assert "populateFromUrl" in html
            assert "history.replaceState" in html
        print("OK  sweep.html has CSP meta, referrer policy, and URL cleanup")
    finally:
        httpd.shutdown()
        httpd.server_close()


def test_routes():
    """The server makes no keys and takes none. The routes that did are gone."""
    httpd = ReusableTCPServer(("127.0.0.1", 0), WalletHandler)
    threading.Thread(target=httpd.serve_forever, daemon=True).start()

    def ask(path, body=None):
        """(status, body). Never print the body: a route that makes keys would show one."""
        url = f"http://127.0.0.1:{httpd.server_address[1]}{path}"
        try:
            with urllib.request.urlopen(urllib.request.Request(url, data=body), timeout=5) as resp:
                return resp.status, resp.read()
        except urllib.error.HTTPError as e:
            return e.code, e.read()

    try:
        gone = [("GET", "/api/generate"), ("GET", "/api/download")] + [("POST", f"/api/{name}") for name in (
            "generate", "download", "sweep", "sweep/derive", "recover", "recover/derive")]
        found = [f"{method} {path}: {status}" for method, path in gone
                 for status in [ask(path, b"{}" if method == "POST" else None)[0]] if status != 404]
        assert not found, f"still there: {', '.join(found)}"
        print(f"OK  the {len(gone)} routes that handled keys answer 404")

        # These refuse an empty request before they need a node or the network.
        for name, error in (("utxos", b"Missing address"), ("broadcast", b"raw_hex is required"),
                            ("faucet", b"Faucet requires --regtest mode"), ("mine", b"Mining requires --regtest mode")):
            status, body = ask(f"/api/{name}", b"{}")
            assert status == 400 and error in body, f"/api/{name} answers {status}"
        assert ask("/api/health")[0] == 200
        print("OK  health, utxos, broadcast, faucet and mine still answer")
    finally:
        httpd.shutdown()
        httpd.server_close()


if __name__ == "__main__":
    test_is_local_origin()
    test_cors_and_bind_headers()
    test_routes()
    print("\nAll server security checks passed.")
