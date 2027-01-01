#!/usr/bin/env python3
"""Security hardening checks for the local HTTP server."""

import http.client
import os
import pathlib
import sys
import tempfile
import threading
import urllib.error
import urllib.request

sys.path.insert(0, os.path.join(os.path.dirname(os.path.abspath(__file__)), "..", "server"))

import server  # noqa: E402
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


def check_hidden(root, hidden, served):
    """Ask a server for the folder root. The paths go out exactly as written."""
    old_root, server._PROJECT_ROOT = server._PROJECT_ROOT, str(root)
    httpd = ReusableTCPServer(("127.0.0.1", 0), WalletHandler)
    threading.Thread(target=httpd.serve_forever, daemon=True).start()

    def ask(method, path):
        conn = http.client.HTTPConnection("127.0.0.1", httpd.server_address[1], timeout=5)
        try:
            conn.putrequest(method, path)
            conn.endheaders()
            resp = conn.getresponse()
            return resp.status, [h for h in resp.getheaders() if h[0] != "Date"], resp.read()
        finally:
            conn.close()

    try:
        wrong = []
        for method in ("GET", "HEAD"):
            nothing = ask(method, "/no-such-file")
            assert nothing[0] == 404
            # The whole answer is that of a missing file, so it tells nothing about the name.
            wrong += [f"{method} {path}: {answer[0]}" for path in hidden
                      for answer in [ask(method, path)] if answer != nothing]
            wrong += [f"{method} {path}: {status}, should be served" for path in served
                      for status in [ask(method, path)[0]] if status != 200]
        assert not wrong, "; ".join(wrong)
    finally:
        server._PROJECT_ROOT = old_root
        httpd.shutdown()
        httpd.server_close()


def test_saved_bills():
    """generated-bills/ is never handed out. The test makes its own and never touches the real one."""
    with tempfile.TemporaryDirectory() as tmp:
        # The project may lie below a folder with the same name.
        root = pathlib.Path(tmp, "generated-bills", "project")
        bills = root / "generated-bills"
        # On a file system that ignores capitals, two of these are one folder.
        for folder in (bills, root / "GENERATED-BILLS", root / "other" / "generated-bills", root / "js", root / "page"):
            folder.mkdir(parents=True, exist_ok=True)
            (folder / "marker.txt").write_text("harmless")
        (bills / "sub").mkdir()
        (bills / "sub" / "marker.txt").write_text("harmless")
        for name in ("index.html", "js/code.js", "generated-bills.txt"):
            (root / name).write_text("harmless")
        (root / "link").symlink_to(bills)
        (root / "js" / "link.txt").symlink_to(bills / "marker.txt")
        (root / "js" / "good.txt").symlink_to(root / "index.html")
        (root / "page" / "index.html").symlink_to(bills / "marker.txt")

        served = ["/index.html", "/js/code.js", "/js/", "/js/good.txt", "/generated-bills.txt", "/page/marker.txt"]
        folders = ["/generated-bills", "/GENERATED-BILLS", "/Generated-Bills", "/%67enerated-bills", "/generated%2Dbills",
                   "//generated-bills", "/./generated-bills", "/js/../generated-bills", "/js/%2e%2e/generated-bills",
                   "/generated-bills/../generated-bills", "/generated-bills/sub", "/other/generated-bills", "/link"]
        hidden = [folder + end for folder in folders
                  for end in ("", "/", "?a=b", "/marker.txt", "//marker.txt", "%2Fmarker.txt", "/marker.txt?a=b",
                              "/marker.txt/", "/missing.txt")]
        hidden += ["/js/link.txt", "/page/"]
        check_hidden(root, hidden, served)
        print(f"OK  generated-bills/ answers like a missing file ({len(hidden)} paths, GET and HEAD)")

        # The folder is a link: its target is refused under its own name too.
        root = pathlib.Path(tmp, "linked")
        for folder in (root / "private", root / "js", pathlib.Path(tmp, "outside")):
            folder.mkdir(parents=True)
            (folder / "marker.txt").write_text("harmless")
        for target in (root / "private", pathlib.Path(tmp, "outside")):
            (root / "generated-bills").symlink_to(target)
            (root / "link").symlink_to(target)
            names = ["generated-bills", "link"] + (["private"] if target.parent == root else [])
            check_hidden(root, [f"/{name}{end}" for name in names
                                      for end in ("", "/", "/marker.txt", "/missing.txt")], ["/js/marker.txt"])
            (root / "generated-bills").unlink()
            (root / "link").unlink()
        print("OK  the target of a linked generated-bills is refused too")

        # No such folder: the same answer, and the rest is served.
        check_hidden(root, ["/generated-bills", "/generated-bills/", "/generated-bills/marker.txt"],
                           ["/js/marker.txt", "/private/marker.txt"])
        print("OK  without the folder the answer is the same")


def test_hidden_files():
    """No name with a leading dot is handed out. The test never asks for the real .git."""
    with tempfile.TemporaryDirectory() as tmp:
        # The project may lie below a hidden folder.
        base = pathlib.Path(tmp, ".local")
        root = base / "project"
        for folder in (root / ".git" / "sub", root / "js" / ".cache", root / "v1.2", base / "shared", base / ".secret"):
            folder.mkdir(parents=True)
            (folder / "marker.txt").write_text("harmless")
        for name in ("index.html", "js/code.min.js", ".env", ".git/config", "js/.git"):  # in a worktree .git is a file
            (root / name).write_text("harmless")
        for link, target in (("link", root / ".git"), ("env.txt", root / ".env"), ("secret", base / ".secret"),
                             (".page", root / "index.html"), (".js", root / "js"),
                             ("shared", base / "shared"), ("good.txt", root / "index.html")):
            (root / link).symlink_to(target)

        served = ["/index.html", "/js/", "/js/code.min.js", "/v1.2/marker.txt", "/./js/code.min.js",
                  "/good.txt", "/shared/marker.txt"]
        hidden = [folder + end for folder in ("/.git", "/%2egit", "/%2Egit", "//.git", "/./.git", "/js/../.git", "/js/.cache",
                                              "/.git/sub", "/link", "/secret", "/.js")
                  for end in ("", "/", "?a=b", "/marker.txt", "%2Fmarker.txt", "/missing.txt")]
        hidden += ["/.git/config", "/.env", "/%2eenv", "/.env?a=b", "/js/.git", "/env.txt", "/.page", "/.missing"]
        check_hidden(root, hidden, served)
        print(f"OK  hidden files and folders answer like a missing file ({len(hidden)} paths, GET and HEAD)")


if __name__ == "__main__":
    test_is_local_origin()
    test_cors_and_bind_headers()
    test_routes()
    test_saved_bills()
    test_hidden_files()
    print("\nAll server security checks passed.")
