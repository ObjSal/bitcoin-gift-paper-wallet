#!/usr/bin/env bash
# Install what tests/run_all.py needs on a fresh Ubuntu 24.04 x86_64 machine, such as
# a Claude cloud session. Safe to run again; finished parts are skipped.
#
# Hosts it needs: pypi.org, files.pythonhosted.org, registry.npmjs.org, github.com, the
# Ubuntu archive, bitcoincore.org, cdn.playwright.dev, playwright.download.prss.microsoft.com.
# It never reads or stores a key.
set -euo pipefail

cd "$(dirname "$0")/.."
[ "$(uname -sm)" = "Linux x86_64" ] || { echo "for Linux x86_64 only; see README, Testing" >&2; exit 2; }
sudo=""; [ "$(id -u)" = 0 ] || sudo="sudo"

# The version and its checksum stand in ci.yml only.
from_ci() { sed -n "s/^  $1: *\"\(.*\)\"/\1/p" .github/workflows/ci.yml; }
BITCOIN_CORE_VERSION="$(from_ci BITCOIN_CORE_VERSION)"
BITCOIN_CORE_SHA256="$(from_ci BITCOIN_CORE_SHA256)"
export BITCOIN_CORE_VERSION BITCOIN_CORE_SHA256

bitcoin_core() {
  if bitcoind -version 2>/dev/null | head -1 | grep -qF "v$BITCOIN_CORE_VERSION"; then return; fi
  local dir; dir="$(mktemp -d)"
  RUNNER_TEMP="$dir" bash scripts/ci/install-bitcoin-core.sh
  $sudo install "$dir/bitcoin-core-$BITCOIN_CORE_VERSION/bitcoin-$BITCOIN_CORE_VERSION/bin/"{bitcoind,bitcoin-cli} /usr/local/bin/
  rm -rf "$dir"
}

bitcoin_core & core=$!
(cd mcp && npm ci) & packages=$!
# Ubuntu's own Python refuses packages outside a venv without this.
PIP_BREAK_SYSTEM_PACKAGES=1 python3 -m pip install -q -r requirements.txt "mcp>=1.30,<2"
python3 -m playwright install --with-deps chromium
wait "$packages"
wait "$core"

bitcoind -version | head -1
python3 tests/run_all.py --list
