#!/usr/bin/env python3
"""Run every test suite and print one table.

    python3 tests/run_all.py                   # all that run on this computer
    python3 tests/run_all.py --list            # the plan
    python3 tests/run_all.py --only qr,pages   # some of them

A suite that cannot run is shown as SKIP with the reason; with --require it fails.
Logs: tests/_logs/<suite>.log
"""

import argparse
import concurrent.futures
import importlib.util
import os
import pathlib
import shutil
import socket
import subprocess
import sys
import tempfile
import time

TESTS = pathlib.Path(__file__).resolve().parent
ROOT = TESTS.parent
LOGS = TESTS / "_logs"
NODE_PORT = 18443  # server.py and the regtest suites always use this one

# name: (file, what it needs)
SUITES = {
    "js-crypto": ("run_js_crypto_tests.py", "playwright"),
    "js-random": ("test_csprng_binding.js", "node"),
    "py-crypto": ("test_bitcoin.py", ""),
    "py-random": ("test_csprng_binding.py", ""),
    "qr": ("test_qr_codes.py", "playwright PIL node"),
    "server": ("test_server_security.py", ""),
    "mcp-js": ("test_mcp_server.js", "node npm-packages"),
    "pages": ("test_pages_static.py", "playwright"),
    "rescue": ("test_broken_bill_rescue.py", "bitcoind playwright PIL node"),
    "segwit-backup": ("test_segwit_backup_key.py", "bitcoind node"),
    "segwit-bills": ("test_segwit_backup_bills.py", "bitcoind playwright PIL pypdfium2 node"),
    # These share the port of the node, so they run one after another.
    "spending": ("test_regtest_spending.py", "bitcoind port"),
    "ui": ("test_ui_playwright.py", "bitcoind port playwright"),
    "mcp-e2e": ("test_mcp_e2e.js", "bitcoind port node npm-packages"),
}
ELSEWHERE = {
    "test_segwit_backup_bills_testnet4.py": "needs testnet4 coins; run it by hand",
    "test_mcp_windows_open.js": "Windows only; GitHub runs it on every pull request",
    "test_ui_playwright_testnet4.py": "needs a funded testnet4 key; run it by hand",
}
TIMEOUT = 600


def port_in_use():
    with socket.socket() as s:
        return s.connect_ex(("127.0.0.1", NODE_PORT)) == 0


def missing(needs):
    for need in needs.split():
        if need in ("node", "bitcoind"):
            if not shutil.which(need):
                return f"{need} is not installed"
        elif need == "npm-packages":
            if not (ROOT / "mcp" / "node_modules").is_dir():
                return "run npm ci in mcp/"
        elif need == "port":
            if port_in_use():
                return f"another program uses port {NODE_PORT}"
        elif importlib.util.find_spec(need) is None:
            return f"the Python package {need} is not installed"
    return None


def run(name, env):
    """(name, PASS, FAIL or SKIP, detail, seconds)"""
    file, needs = SUITES[name]
    reason = missing(needs)
    if reason:
        return name, "SKIP", reason, 0
    command = ["node" if file.endswith(".js") else sys.executable, str(TESTS / file)]
    start = time.monotonic()
    log = LOGS / f"{name}.log"
    with open(log, "w", encoding="utf-8") as out:
        try:
            code = subprocess.run(command, cwd=ROOT, env=env, stdin=subprocess.DEVNULL,
                                  stdout=out, stderr=subprocess.STDOUT, timeout=TIMEOUT).returncode
        except subprocess.TimeoutExpired:
            code = f"none, stopped after {TIMEOUT} s"
    seconds = time.monotonic() - start
    lines = log.read_text(encoding="utf-8", errors="replace").splitlines()
    verdict = next((x.strip() for x in reversed(lines) if " passed" in x or x.startswith("PASS: All")), "")
    if code != 0:
        return name, "FAIL", f"exit code {code}; see {log.relative_to(ROOT)}", seconds
    if not verdict:
        return name, "FAIL", f"no result line; see {log.relative_to(ROOT)}", seconds
    return name, "PASS", verdict[:70], seconds


def main():
    parser = argparse.ArgumentParser(description=__doc__, formatter_class=argparse.RawDescriptionHelpFormatter)
    parser.add_argument("--list", action="store_true", help="show the plan and run nothing")
    parser.add_argument("--only", help="names of suites, with commas")
    parser.add_argument("--require", action="store_true", help="a skipped suite is a failure")
    args = parser.parse_args()

    # A new test file must be added above, or nobody would run it.
    known = {file for file, _ in SUITES.values()} | set(ELSEWHERE)
    unknown = sorted(f.name for f in TESTS.glob("test_*.[jp][sy]") if f.name not in known)
    if unknown:
        sys.exit(f"not in tests/run_all.py: {', '.join(unknown)}")
    names = args.only.split(",") if args.only else list(SUITES)
    wrong = [n for n in names if n not in SUITES]
    if wrong:
        sys.exit(f"no such suite: {', '.join(wrong)}. There are: {', '.join(SUITES)}")

    if args.list:
        for name in names:
            reason = missing(SUITES[name][1])
            print(f"  {name:<13} {SUITES[name][0]:<37} {'SKIP: ' + reason if reason else 'runs'}")
        for file, reason in ELSEWHERE.items():
            print(f"  {'-':<13} {file:<37} not here: {reason}")
        return 0

    LOGS.mkdir(exist_ok=True)
    with tempfile.TemporaryDirectory() as fake:
        # The MCP suites open bills and pages; no window should appear.
        for opener in ("open", "xdg-open"):
            path = pathlib.Path(fake) / opener
            path.write_text("#!/bin/sh\nexit 0\n")
            path.chmod(0o755)
        env = {**os.environ, "PATH": fake + os.pathsep + os.environ["PATH"]}
        alone = [n for n in names if "port" in SUITES[n][1].split()]
        with concurrent.futures.ThreadPoolExecutor(4) as pool:
            jobs = [pool.submit(run, n, env) for n in names if n not in alone]
            jobs.append(pool.submit(lambda: [run(n, env) for n in alone]))
            results = []
            for job in concurrent.futures.as_completed(jobs):
                done = job.result()
                results += done if isinstance(done, list) else [done]

    results.sort(key=lambda r: names.index(r[0]))
    print(f"{'Suite':<14}{'Result':<8}{'Time':>6}  Detail")
    for name, result, detail, seconds in results:
        print(f"{name:<14}{result:<8}{seconds:>5.0f}s  {detail}")
    counts = {r: sum(x[1] == r for x in results) for r in ("PASS", "FAIL", "SKIP")}
    print(f"\n{counts['PASS']} passed, {counts['FAIL']} failed, {counts['SKIP']} skipped")
    return 1 if counts["FAIL"] or (args.require and counts["SKIP"]) else 0


if __name__ == "__main__":
    sys.exit(main())
