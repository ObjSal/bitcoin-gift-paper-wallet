"""Run mcp_server.py with mempool.space stubbed so tests never reach the network.

Every address is empty; any other request is an error.
"""

import io
import pathlib
import re
import runpy
import urllib.request

SERVER = pathlib.Path(__file__).resolve().parents[2] / "mcp" / "mcp_server.py"
UTXO_URL = re.compile(r"https://mempool\.space/(testnet4/)?api/address/[a-z0-9]+/utxo")


def fake_urlopen(request, *args, **kwargs):
    if request.get_method() == "GET" and UTXO_URL.fullmatch(request.full_url):
        return io.BytesIO(b"[]")
    raise RuntimeError(
        f"Unexpected network request in test: {request.get_method()} {request.full_url}")


# mcp_server.py binds urlopen at import time, so patch it before running it.
urllib.request.urlopen = fake_urlopen
runpy.run_path(str(SERVER), run_name="__main__")
