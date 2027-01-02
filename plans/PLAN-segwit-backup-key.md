# Plan: a SegWit bill with a separate backup key (experimental)

**Why.** The owner wants a backup that hides the public key until the coins are spent, and that shows afterwards which key spent them.
Taproot bills with a backup key already show which key was used, but their public key is visible from the start. The simple backup in
[PLAN-segwit-backup.md](PLAN-segwit-backup.md) hides the public key, but uses the same key as the bill. This is the third kind: both.

## What it proves, and what not

| Spent with | Means |
|---|---|
| the backup key | the giver, or somebody with the backup file; the bill also suffices to compute this key |
| the bill's key | the recipient, or a giver who kept a copy |

It is a strong hint, not proof. The page must say so. It is no protection from the giver, and a stolen backup file is as bad as a
stolen bill.

## The design

1. **The bill's key** `b` is a random key, as today. It is printed unchanged as a WIF.
2. **The backup key** is computed from it: `k = HMAC-SHA256(key = b, message = "bitcoin-gift-paper-wallet/segwit-backup/v1")`, read as a
   number. If it is 0, not below the order of the curve, or equal to `b`, the page makes a new bill key. Nobody can get from `k` to `b`.
   - `b` enters the HMAC as its 32 bytes, big-endian, never as WIF text. The message is those ASCII bytes with no terminator. `k` is
     the 32 output bytes read big-endian.
   - A sweep or recover page that meets a `b` whose `k` is out of range refuses it. It never tries another derivation.
3. **The address** is P2WSH of `<B> CHECKSIG IFDUP NOTIF <K> CHECKSIG ENDIF`, where `B` and `K` are the compressed public keys. This is
   the standard form `wsh(or_d(pk(B),pk(K)))`, so Bitcoin Core can spend it without this site.
   The witness is `[signature of B, script]` for the bill's key and `[signature of K, empty item, script]` for the backup key. Signatures
   are SIGHASH_ALL with low S.
4. **The sweep link** has the new type `segwit_backup` and otherwise the same form. It is shorter than today's `taproot_tweaked`, so the QR
   code need not be denser than on a Taproot bill.
5. **The backup file** holds a plain warning, the address, the network, the type, the backup key as a WIF, the bill's public key, the
   script, and the descriptor with the backup key and its checksum, ready to import into Bitcoin Core. It does not hold the bill's private key. Names of the file and its fields differ from both other backups.

**Why compute the backup key, instead of a second random one?** The sweep page needs `K` to rebuild the script. With a random key the
bill would have to carry it, and a bill with a damaged QR code would need two things typed. Computed, the bill's key alone always opens
the bill. The price: whoever holds the bill can also spend as "backup", which makes the evidence weaker. It gains them nothing.

**Old wallets.** An ordinary wallet that imports the key from the bill looks at its usual addresses and shows 0. The coins are not lost,
but the recipient may think so. So the bill has to mark its type in print, and the sweep page has to help (below).

## Tried before writing any code

`key-crypto-reviewer`, 2027-01-01, on a private regtest node with Bitcoin Core 28.1 and keys made for the run: the script gives the address that
`deriveaddresses` gives; the coins were spent with the backup key alone and with the bill's key alone; the two spends can be told apart
by their witness, two items or three. Not tried: other wallets than Bitcoin Core.

## Kept for ever

Bills can hold real coins since 2027-01-02, so none of this can ever change:

- the link type `segwit_backup`, and what the link holds: `wif`, `network`, `type`
- the derivation of the backup key: the text `bitcoin-gift-paper-wallet/segwit-backup/v1`, the HMAC, and what is refused (point 2)
- the script with the order of its two keys, and so the address and the descriptor (point 3)
- the backup file: the names of its fields, and their form. The recover page compares all but the warning character by character. A field
  may be added, because the page ignores those it does not know.
- the words `SegWit (backup key)` are on bills already printed, so the sweep page offers a choice with this name for ever. New bills
  show two keys instead
- the address `collect.byteapps.com` on bills must keep opening the sweep page

`segwit_backup` belongs to the types that never change, like `segwit`, `taproot` and `taproot_tweaked`. Fixed test vectors for all
networks protect the format, and Bitcoin Core confirms them for each network.

## Work

1. **Keys and script**: `js/bitcoin_crypto.js`, and a second time in `server/bitcoin_crypto.py`, for tests only. Generate, derive both
   ways (from the bill's key; from the backup file), sign for either key. The fee is computed from
   the worst-case size of each branch, 78 vB for an input against 68 for a normal SegWit bill, and one weight unit more for the backup key.
2. **Sweep page**: the new type, in the link and as a choice. If a typed key finds no coins at its normal SegWit address, the page
   offers to look at this kind too. It asks the same service as today, only when the user
   presses, and says what it asks: the service learns that the two addresses belong together. An unknown type in a link is refused with a
   message (today the page ignores it and takes the default), and `segwit_backup` can never reach the Taproot branch.
3. **Recover page**: accepts the backup file's contents. It builds the script itself, from the bill's
   public key in the file and the public key of the backup WIF, and stops if the script or the address in the file differs.
4. **Generator**: a checkbox under SegWit, marked experimental, off by default, for the test networks first and for mainnet since step 5.
   Such a bill offers this backup file and not the "Download Backup" copy of the bill's key, which would blur who spent the coins. The page still shows the
   bill's key, as it does for every bill. It does not show the backup key: that one is used through the file, and both keys side by side
   would end up in the same place, which would blur who spent the coins.
5. **Bill**: two overlapping keys, and "collect.byteapps.com", which opens the sweep page. The sweep page shows the same keys at
   its choice. Bills made before this, and those of the Claude Desktop tool up to 1.5.4, say `SegWit (backup key)` instead, so the
   choice keeps that name. Its picture is reviewed.
6. **Which key was used**: after the sweep, a line in the README tells how to read it from the transaction. No new page.
7. **Claude Desktop tool**: since version 1.5.3 it makes, sweeps and takes back such bills. Older versions find no coins on them.

## Order

Each step is its own pull request. Steps that touch keys are written by `key-crypto-implementer` and reviewed by `key-crypto-reviewer`;
the look by the two design agents.

1. Keys, script, test vectors. Nothing on the site uses them yet.
2. Sweep and recover, for all networks. They must be live before any such bill exists.
3. Generator and bill, test networks only.
4. **Trying it with test coins**: one bill swept, one taken back, one with the QR code covered and the key typed.
   On 2027-01-02 the owner asked Claude to do this instead, with every combination, and to make tests of it.
5. Real bitcoin: DONE 2027-01-02, after the owner said yes. From now on the format is fixed.
   Before it came the question of "Generate Another" if the backup key was never downloaded: without that file and without the bill,
   nobody can take the coins back.

## Checks

- Addresses and scripts agree between JavaScript, Python and Bitcoin Core (`deriveaddresses` with the descriptor).
- On regtest, with one and with several coins: swept with the bill's key from the link, swept with the key typed, taken back with nothing but the
  backup file, and taken back by Bitcoin Core without this site.
- A wrong key, a changed script and a changed address in the file are refused before anything is signed.
- Both spends pass `testmempoolaccept` on a node with default policy. A backup spend with a failing signature in place of the empty item is
  rejected.
- The fee rate that is paid is the one that was chosen, for both keys.
- The transaction shows which key was used, and the test reads it there.
- Old links of all three types, links without a type, and the three present kinds of bill give byte for byte the same results as before.
- No request carries a key. Every new test fails without the change.

**Done when** step 4 is done, `python3 tests/run_all.py` and "All checks passed" are green, and the live pages have been looked at.

## Decided

2027-01-01, the owner: the design is approved, and step 1 may begin. Real bitcoin (step 5) needs a separate yes.

2027-01-02, the owner: yes to real bitcoin on these bills (step 5), once the warning for a key that was never downloaded is there.

2027-01-02: step 4 is done. With real testnet4 coins, the bill's key took the coins by QR code, typed (two ways), and the backup key with the
file; each transaction names the key that was used. The suite `segwit-bills` tries the combinations on regtest, also from a blurred picture and
a PDF print. Not tried: real paper, a real phone camera, browsers other than Chromium.

2027-01-02: step 5 is done. Mainnet bills were made on the real page and moved in all four ways, with their coins on a regtest node, where the
scripts are the same. No real bitcoin was moved.
