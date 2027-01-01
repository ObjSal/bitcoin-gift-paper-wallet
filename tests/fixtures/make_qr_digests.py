#!/usr/bin/env python3
"""Makes qr_digests.json with the "qrcode" package, an encoder independent of ours.

    pip install qrcode==8.2 && python3 tests/fixtures/make_qr_digests.py

Only the mask is taken from our code: the standard lets an encoder choose it, and
ours scores masks more simply. Needed again only when all_sizes() in
test_qr_codes.py or our choice of mask changes.
"""

import importlib.metadata
import json
import pathlib
import subprocess
import sys

import qrcode
from qrcode import constants, util

sys.path.insert(0, str(pathlib.Path(__file__).resolve().parents[1]))
from test_qr_codes import DIGESTS, LEVELS, ROOT, all_sizes, digest, mask_of  # noqa: E402

OURS = """
const { generateQR } = require(process.argv[1]);
const list = JSON.parse(require('fs').readFileSync(0, 'utf8'));
console.log(JSON.stringify(list.map(([text, level]) => generateQR(text, level))));
"""
run = subprocess.run(["node", "-e", OURS, str(ROOT / "js" / "qr_generator.js")],
                     input=json.dumps([[text, LEVELS[level]] for _, _, level, text in all_sizes()]),
                     capture_output=True, text=True, check=True)

codes = {}
for (name, version, level, text), ours in zip(all_sizes(), json.loads(run.stdout)):
    mask = mask_of(ours)
    mode = util.MODE_ALPHA_NUM if name.endswith("alphanumeric") else util.MODE_8BIT_BYTE
    code = qrcode.QRCode(version=version, mask_pattern=mask,
                         error_correction=getattr(constants, f"ERROR_CORRECT_{level}"))
    code.add_data(util.QRData(text, mode=mode))
    code.make(fit=False)
    assert len(code.modules) == version * 4 + 17, name
    codes[name] = {"mask": mask, "sha256": digest(code.modules)}

made_with = f"qrcode {importlib.metadata.version('qrcode')}"
DIGESTS.write_text(json.dumps({"made_with": made_with, "codes": codes}, indent=1) + "\n")
print(f"{len(codes)} codes, masks {sorted({c['mask'] for c in codes.values()})}, {made_with}")
