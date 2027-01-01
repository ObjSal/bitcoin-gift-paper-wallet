# Plan: remove the second version in Python

**Why.** The project began in Python and moved to JavaScript in the browser. Every bill feature still exists twice, so every fix has to be
made twice, and bugs hide in the half that nobody uses. The website runs no Python, and the released Claude Desktop tool is
JavaScript.

## Remove

| What | Used by |
|---|---|
| `mcp/mcp_server.py`, `tests/test_mcp_server.py`, `tests/mocks/mcp_server_*.py` | people who set it up by hand (README, option 3; `docs/mcp_setup.md`). They move to `mcp_server.js` |
| `server/bill_generator.py`, `server/qr_generator.py` | the above, the routes below, and tests |
| `/api/generate`, `/api/download`, `/api/sweep`, `/api/sweep/derive`, `/api/recover`, `/api/recover/derive` in `server/server.py` | only `tests/test_e2e_api.py`; no page calls them |

## Keep

- `server/server.py` with `/api/health`, `/api/utxos`, `/api/broadcast`, `/api/faucet`, `/api/mine`: the pages and
  `mcp_server.js` use it on regtest.
- `server/bitcoin_crypto.py`, for tests only: a second implementation that checks the JavaScript. The code in
  `docs/broken_private_key_qr.md` also imports `private_key_to_wif` from it, so **its path must not change**.
- Tests in Python that test the website.

## Also open in `mcp_server.js` (from the review of #16, no key is lost)

- After a crash, a bill with an empty or cut-off picture is listed like a normal one. `bill` should then be null, and
  `open_wallet_bill` should refuse it before it starts the viewer.
- When only the picture cannot be saved, the error should name the `.json` that was kept (its file name, never its contents).

## Order

1. **List what each test proves** before deleting it. What only the Python half proves can go; what proves something about the pages or
   `mcp_server.js` is moved first. Known cases:
   - `tests/test_qr_codes.py` compares both QR generators. The JavaScript one stays covered by the digests of an independent encoder.
   - `tests/test_broken_bill_rescue.py` draws its bills with `bill_generator.py`. Draw them with `js/bill_generator.js` instead and keep all five tests.
   - `tests/test_e2e_api.py` spends through the routes that go. `tests/test_ui_playwright.py` and `tests/test_mcp_e2e.js` must
     cover the same kinds of spending (SegWit, Taproot with and without a backup key, several coins, recovery) before it is deleted.
2. Remove the MCP server, then the routes, then the two generators, one commit each.
3. Update `tests/run_all.py`, `ci.yml`, README, `docs/mcp_setup.md`, `docs/security_assessment.md`, `CLAUDE.md` and the plan's status.
4. `key-crypto-reviewer` reviews the whole change; the question to ask is which protection is lost.

**Done when** `python3 tests/run_all.py` and "All checks passed" are green, no remaining file mentions a removed one
(`git grep -nE "mcp_server\.py|bill_generator\.py|qr_generator\.py"`), and the live pages are unchanged
(`git diff --stat <before> -- '*.html' js assets` is empty).
