# Bills whose private key QR code does not work

Two old bugs gave some bills a private key QR code that does not open the address. Both are fixed. **Bills that
were already made stay as they are**, so check yours before you give one away, and keep the picture, the printout and any
`.json` file until the coins have been moved.

The address on these bills is right: coins sent to it arrive. Only the way to spend them is affected.

## Check a bill

Scan the private key QR code with an app that only shows the text and works offline. Whoever sees this text can take the coins.

| The code contains | Meaning |
|---|---|
| A link to `sweep.html` with `wif=` in it | Problem 1 does not apply. For a Taproot bill with a backup key, see problem 2. |
| 52 letters and digits, large and small | The key itself. Problem 1 does not apply. |
| 52 letters and digits, **capitals only** | Problem 1. |
| Nothing can be read | A large code from the old Python code. Use the printed key, as in problem 1. |

## Problem 1: the key is in capitals

**Cause.** The QR generators put a text into capitals when that made a smaller code. This is fine for a `bc1…` address, but
a private key (WIF) is case-sensitive, so the code holds a text that is no key at all.

**Affected.** Bills with the bare key in the code, which the old Python code made: the Python version of the MCP server,
and the local Python server when it was asked for a bill. That code has since been removed. Not the published website or
the Claude Desktop bundle: they put a link into the code, and links were never changed.

**Get the coins.** The key printed as text on the bill is right.

1. Open the [sweep page](https://byteapps.com/bitcoin-gift-paper-wallet/sweep.html).
2. Type the printed key exactly, large and small letters included. A key never contains `0` (zero), `O` (capital o),
   `I` (capital i) or `l` (small L). A wrong character is noticed, because the key has a checksum.
3. Choose the address type: **SegWit** for `bc1q…`, **Taproot** for `bc1p…` without a backup key, **Taproot (tweaked)** for
   `bc1p…` with one.
4. Check that the page shows the same address as the bill, then send the coins to a wallet of your own.

A scan of the capitals does not help, and the lost information cannot simply be guessed: each letter can be large or small.

**Fixed in** [#11](https://github.com/ByteApps/bitcoin-gift-paper-wallet/pull/11), 2026-12-31. The generators now never
change the text, and `tests/test_qr_codes.py` reads the key back from finished bills.

## Problem 2: a Taproot bill with a backup key holds the wrong key

**Cause.** The address of such a bill belongs to the *tweaked* key. Early versions of the MCP servers put the untweaked key on the
bill. The link opens, but the page shows another, empty address. The key printed as text is the same wrong one.

**Affected.** Only Taproot bills **with a backup key**, made with the MCP server, in Python or JavaScript, before commit `14c3e76`
(2026-03-14), which is before the first released bundle (v1.4.1). Not the website.

**Get the coins**, with one of these:

- **The `.json` file** saved beside the picture has the right key as `tweaked_private_key_hex`. It is in hexadecimal and has to be
  converted to WIF. In a copy of this repository:

  ```bash
  python3 - <<'PY'
  import getpass, sys
  sys.path.insert(0, "server")
  from bitcoin_crypto import private_key_to_wif
  key = bytes.fromhex(getpass.getpass("tweaked_private_key_hex (not shown): ").strip())
  print(private_key_to_wif(key, network="mainnet"))
  PY
  ```

  Enter the result on the sweep page as **Taproot (tweaked)**. Do not use `private_key_wif` from the same file: it is the wrong key.
- **The backup key**: use the [recover page](https://byteapps.com/bitcoin-gift-paper-wallet/recover.html) with
  `backup_private_key_wif` and `internal_pubkey_hex`.

The picture alone is not enough for such a bill.

## If a key was shown to anyone

Move the coins to a new address. That includes a key in a screenshot, a chat, an e-mail or a cloud folder: deleting it
afterwards does not prove that no copy is left.
