# The bill pictures

Scripts that draw `assets/bills/`: the three pictures and their thumbnails. Not part of the site, and nothing here is loaded by a page.

```bash
cd art && npm ci && npm run build
```

- `figure.js`, `figure.py`: the person in the middle, modelled as a solid, lit, and then drawn in three styles.
  `FIGURE=` picks one of `turned` (the default), `turned-coin`, `cut` and `keyhole`.
- `genesis.js`, `cypherpunk.js`, `terminal.js`: everything else on each bill. `lib.js` checks that the block data printed on
  the bills is that of bitcoin's first block.
- `build.js` writes the pictures. Where the address, the key and the codes go is in `LAYOUTS` of `js/bill_generator.js`:
  after a change here, run `python3 tests/run_all.py --only qr`.

Needs Playwright, and for Python numpy, scipy and opencv-python-headless. The fonts are from `@fontsource` (SIL Open Font License).
