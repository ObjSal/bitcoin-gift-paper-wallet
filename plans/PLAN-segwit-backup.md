# Plan: a backup for SegWit bills

**Why.** A Taproot address is a public key, so a loaded Taproot bill shows it from the first day, with or without a backup key. A SegWit
address shows only a hash until the coins are spent. That is better for a bill that may lie in a drawer for many years, if a quantum
computer can one day compute a private key from a public one. The public key appears when the coins are spent, and stays public for
anything sent to the same address afterwards: a bill is loaded once and emptied once.

But only Taproot bills have a backup today, so a giver has to choose.

**Goal.** The giver of a SegWit bill can get the coins back when the bill is lost. Until then the blockchain shows only a hash.

## What a backup can and cannot do

- The giver makes the bill and sees its key. They can always keep a copy, whatever we build. No design protects the recipient from
  the giver; only moving the coins does.
- "The bill's key *or* the backup key" gives both keys the same power. A stolen backup is as bad as a stolen bill.

So a separate backup key protects nothing that a copy of the bill's key does not. It only shows afterwards, on the blockchain, which
of the two was used.

## Choices

| | A. A copy of the bill's key | B. A second key (P2WSH) | C. Wait for BIP 360 |
|---|---|---|---|
| Address | `bc1q…`, as today | a longer `bc1q…` (62 characters, not 42) | `bc1z…` |
| Public key hidden until spent | yes | yes | yes, from long exposure |
| Back with | the sweep page, or a wallet that can import or sweep a private key | the recover page only | - |
| New signing code | none | a script, its signature hash and witness, a second time in Python | all of it |
| New type in sweep links | none | one, and it must work for ever | one |
| Typing the key from the bill | works as today | needs more than the key: the script must be rebuilt (see below) | - |
| Shows who took the coins | no | yes | possible |
| Possible now | yes | yes | no: a draft that needs a change to Bitcoin (read 2027-01-01) |

In B the sweep page has to know the whole script, which contains the backup's public key or its hash. Either the bill carries that
as well, and a bill whose QR code is damaged needs both typed. Or the backup key is computed from the bill's key: then the bill
alone is enough, but the backup is no longer independent, which leaves little more than A.

**Recommended: A.** It reaches the goal with no new cryptography, no new kind of bill and no new promise for ever. B is worth its
risk only if it must be visible who took the coins.

## Work for A

1. **Generator.** SegWit bills get a button "Download Backup" beside "Download Bill". No checkbox: nothing about the wallet changes.
   The file holds the address, the network, the type `segwit` and the key (WIF), and one sentence: whoever has this file can take the coins.
   It holds no sweep link: opening one would leave the key in the browser's history.
   Its name and fields differ from the Taproot backup file, so that nobody enters one where the other belongs.
2. **Getting the coins back.** The recover page says at the top: "For a SegWit bill, use the sweep page with the key from your backup file."
   The sweep page does not change.
3. **Words.** The button must say plainly that the giver keeps a copy of the key and can take the coins until the recipient moves them,
   and that the Downloads folder is often copied to a cloud service.
   The README gets the same.
4. **Claude Desktop tool.** No change: it already saves a `.json` with the key for every bill.

Taproot bills stay as they are, with and without a backup key.

**Not in this plan:** reading the file in the page, encrypting it with a password, and paper backups.

## Order and checks

1. The button and the file: `key-crypto-implementer`. Tests click the real button, read the file, and check that
   - its key is the one on the bill and opens its address (three networks),
   - on regtest the coins come back with nothing but the file,
   - a second download does not replace the first,
   - nothing with the key is sent anywhere.
2. Look and words: `design-implementer`, then `design-reviewer` at 360, 390, 820 and 1280 px.
3. `key-crypto-reviewer` reviews the whole change. The question to ask: can anyone mistake the file for something harmless, or for
   the Taproot backup?

**Done when** `python3 tests/run_all.py` and "All checks passed" are green, sweep links and the bill picture are unchanged, and the
live page has been looked at.

## Decided

2027-01-01, the owner: build A. B as an experiment as well, because it shows which key spent the coins: see
[PLAN-segwit-backup-key.md](PLAN-segwit-backup-key.md), which also solves the problem of typing the key.
