# Bitcoin Gift Paper Wallet

A static website that makes printable Bitcoin gift bills (`index.html`), and moves their coins (`sweep.html`, `recover.html`).
All of it runs in the browser. `main` is the live site: https://byteapps.com/bitcoin-gift-paper-wallet/. README has the details.

## Where things are

- `js/` — the real code: `bitcoin_crypto.js`, `qr_generator.js`, `bill_generator.js`. No dependencies.
- `assets/bills/` — the pictures of the three bill designs, drawn by the scripts in `art/`. Where address, key and codes go on them
  is in `LAYOUTS` of `js/bill_generator.js`.
- `mcp/mcp_server.js` — the Claude Desktop tool, released as a `.mcpb` bundle (`mcp/build.sh`). It uses the same `js/` files.
- `server/server.py` — a local server with a throwaway regtest node, for tests and for trying the pages. Not part of the site.
- `server/bitcoin_crypto.py` — a second implementation in Python that checks the JavaScript, for tests only. Its path must not change:
  the document below imports it.
- `docs/broken_private_key_qr.md` — how owners of bills with an old bug get their coins. It must stay correct and online.

## What must never break

- **Bills already printed.** Their links and keys must work for ever, so the format of sweep links and the meaning of the types
  `segwit`, `taproot`, `taproot_tweaked` and `segwit_backup` never change. For `segwit_backup`, that includes how the backup key is made
  from the bill's key, the order of the keys in the script, and the backup file: see README, "SegWit Backup Key".
  Old bills link to the former address of the site, which forwards here.
- **The key on a bill opens the address on it.** A Taproot bill with a backup key carries the *tweaked* key, one without carries
  the untweaked key.
- **A private key is never changed**, not even to capitals for a smaller QR code: a WIF is case-sensitive.
- **No saved bill is overwritten.** It can be the only copy of a key.
- `js/qr_generator.js` is the same file as `qr_generator.js` in [Dustpan](https://github.com/ByteApps/dustpan). Change both.
- The Content Security Policy stays as narrow as it is, and no page loads anything from another site.

## Working rules

- **Starting cold**: read the newest file in `handoffs/`, if there is one, and `plans/README.md`.
- **Keys and signing**: every change to such code, however small, is written by the `key-crypto-implementer` agent and
  reviewed by `key-crypto-reviewer` before it merges. A must-fix is fixed and reviewed again. If the reviewer's model is
  unavailable, the merge waits.
- **Look and layout**: changes of more than a line or two are written by `design-implementer`. Every one, however small, is
  reviewed by `design-reviewer` from screenshots at 360, 390, 820 and 1280 px.
- **Pull requests only.** The owner allows a session, in the cloud too, to push branches, open pull requests, review them and
  merge them without asking again, for work the owner asked for. Before a merge: the change is reviewed (the agents above
  where they apply, otherwise a full read of the diff), nothing that must be fixed is open, and "All checks passed" is green on
  the head commit (`gh pr merge N --merge --match-head-commit <sha>`). Afterwards look at the live page.
- **Ask first** before publishing a release, a force push, or deleting what the session did not create.
- **Releases of the Claude Desktop tool**: merging a new version in `mcp/manifest.json` (also in the two package files) with
  `mcp/release-notes/<version>.md` **publishes it**. So when such a pull request is reviewed and green, ask the owner whether to
  publish this version, with what changed and what was not tested, and merge only after the yes. The branch must contain the
  current `main` then; if anything in the bundle changes after the yes, also on `main` or to repair a failed release, ask again.
  Afterwards compare the SHA-256 of the public file with the one in the "Release" run on `main`.
  A change that is not to be released yet keeps the old version number. GitHub cannot see the owner's yes, so this rule is the
  only guard. See `docs/mcp_setup.md`.
- **Before a push**: run the suites the change affects and read their result lines. A new test must fail without the change.
- **Never** open, print or upload files in `generated-bills/`: they can hold real keys. Tests use keys made for the run, and no
  message shows one. Never put links to Claude sessions or artifacts in commits, pull requests or releases.
- **Say what was measured**, and label a guess as a guess. Keep tool output short.

## Tests

```bash
python3 tests/run_all.py                  # every suite, one table, about 2 minutes
python3 tests/run_all.py --only qr,pages
```

A cloud session installs everything when it starts (`scripts/cloud-session.sh`). If `bitcoind` is missing, run
`scripts/cloud-setup.sh`. GitHub runs the same suites on every pull request, and one more on Windows.
`tests/test_ui_playwright_testnet4.py` and `tests/test_segwit_backup_bills_testnet4.py` need a funded testnet4 key and are run by hand.
