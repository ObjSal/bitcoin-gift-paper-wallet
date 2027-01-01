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
import sys

import qrcode
from qrcode import constants, util

sys.path.insert(0, str(pathlib.Path(__file__).resolve().parents[1]))
from test_qr_codes import DIGESTS, LEVELS, all_sizes, digest, mask_of, python_matrix  # noqa: E402

codes = {}
for name, version, level, text in all_sizes():
    mask = mask_of(python_matrix(text, LEVELS[level]))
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
