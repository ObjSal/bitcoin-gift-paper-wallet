"""Reads QR codes with jsQR, which shares no code with our generators.

jsQR 1.4.0 (Apache-2.0, tests/vendor/jsQR-LICENSE) is used by the tests only;
no page loads it. It runs in Node, which every CI job that needs it has.
tests/vendor/jsQR.js is dist/jsQR.js of the npm package, whose tarball is
sha512-dxLob7q65Xg2DvstYkRpkYtmKm2sPJ9oFhrhmudT1dZvNFFTlroai3AWSpLey/w5vMcLBXRgOJsbXpdN9HzU/A==
"""

import base64
import json
import pathlib
import subprocess

from PIL import Image

ROOT = pathlib.Path(__file__).resolve().parents[1]
JSQR = ROOT / "tests" / "vendor" / "jsQR.js"


def _layouts():
    """(default design, {design: {name: (x1, y1, x2, y2)}}, the whole table), from js/bill_generator.js"""
    run = subprocess.run(
        ["node", "-p", "const b = require(process.argv[1]); JSON.stringify([b.DEFAULT_DESIGN, b.LAYOUTS])",
         str(ROOT / "js" / "bill_generator.js")],
        capture_output=True, text=True, encoding="utf-8", check=True, timeout=60)
    default, layouts = json.loads(run.stdout)
    return default, {design: {name: tuple(box[k] for k in ("x1", "y1", "x2", "y2"))
                              for name, box in layout.items() if "y1" in box}
                     for design, layout in layouts.items()}, layouts


# The boxes for codes and texts on a bill of each design, and for the codes on the default one
DEFAULT_DESIGN, BOXES, LAYOUTS = _layouts()
ADDRESS_QR_BOX = BOXES[DEFAULT_DESIGN]["addressQr"]
PRIVKEY_QR_BOX = BOXES[DEFAULT_DESIGN]["privkeyQr"]

_NODE = """
const jsQR = require(process.argv[1]);
const images = JSON.parse(require('fs').readFileSync(0, 'utf8'));
console.log(JSON.stringify(images.map(({ width, height, rgba }) => {
    const found = jsQR(new Uint8ClampedArray(Buffer.from(rgba, 'base64')), width, height);
    return found ? found.data : null;
})));
"""


def read_qr_codes(images):
    """Return the text of each PIL image, or None where no code can be read."""
    data = [{"width": i.width, "height": i.height,
             "rgba": base64.b64encode(i.convert("RGBA").tobytes()).decode()} for i in images]
    run = subprocess.run(["node", "-e", _NODE, str(JSQR)], input=json.dumps(data),
                         capture_output=True, text=True, encoding="utf-8", check=True, timeout=300)
    return json.loads(run.stdout)


def read_qr_code(image):
    """Read one code, also enlarged: a small picture of a large code is hard to read."""
    sizes = [image.resize((image.width * n, image.height * n), Image.NEAREST) for n in (1, 2, 3)]
    return next((text for text in read_qr_codes(sizes) if text is not None), None)
