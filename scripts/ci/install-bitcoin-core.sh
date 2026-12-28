#!/usr/bin/env bash
# Download Bitcoin Core for CI with SHA256 (+ optional GPG) verification.
set -euo pipefail

VERSION="${BITCOIN_CORE_VERSION:?BITCOIN_CORE_VERSION is required}"
EXPECTED_SHA256="${BITCOIN_CORE_SHA256:?BITCOIN_CORE_SHA256 is required}"
ARCH_TARBALL="bitcoin-${VERSION}-x86_64-linux-gnu.tar.gz"
BASE_URL="https://bitcoincore.org/bin/bitcoin-core-${VERSION}"
WORKDIR="${RUNNER_TEMP:-/tmp}/bitcoin-core-${VERSION}"

mkdir -p "$WORKDIR"
cd "$WORKDIR"

echo "Downloading Bitcoin Core ${VERSION} artifacts..."
curl -fsSL --retry 5 --retry-all-errors -O "${BASE_URL}/SHA256SUMS"
curl -fsSL --retry 5 --retry-all-errors -O "${BASE_URL}/SHA256SUMS.asc"
curl -fsSL --retry 5 --retry-all-errors -O "${BASE_URL}/${ARCH_TARBALL}"

echo "Verifying pinned SHA256 digest..."
ACTUAL_SHA256="$(sha256sum "${ARCH_TARBALL}" | awk '{print $1}')"
if [[ "${ACTUAL_SHA256}" != "${EXPECTED_SHA256}" ]]; then
  echo "ERROR: SHA256 mismatch for ${ARCH_TARBALL}"
  echo "  expected: ${EXPECTED_SHA256}"
  echo "  actual:   ${ACTUAL_SHA256}"
  exit 1
fi

echo "Verifying tarball against upstream SHA256SUMS..."
grep " ${ARCH_TARBALL}\$" SHA256SUMS | sha256sum -c -

echo "Importing Bitcoin Core builder keys (guix.sigs) and verifying SHA256SUMS.asc..."
KEYS_DIR="${WORKDIR}/guix-keys"
mkdir -p "${KEYS_DIR}"
# Shallow sparse checkout of builder public keys only.
git clone --depth 1 --filter=blob:none --sparse \
  https://github.com/bitcoin-core/guix.sigs.git "${KEYS_DIR}/guix.sigs"
git -C "${KEYS_DIR}/guix.sigs" sparse-checkout set builder-keys

gpg --batch --import "${KEYS_DIR}/guix.sigs/builder-keys/"*.gpg

# Multiple maintainers sign SHA256SUMS; require at least one good signature.
set +e
VERIFY_OUT="$(gpg --batch --status-fd 1 --verify SHA256SUMS.asc SHA256SUMS 2>&1)"
VERIFY_RC=$?
set -e
echo "${VERIFY_OUT}"
if ! echo "${VERIFY_OUT}" | grep -q '^\[GNUPG:\] GOODSIG '; then
  echo "ERROR: No GOODSIG found while verifying SHA256SUMS.asc"
  exit 1
fi
# gpg returns non-zero when some signers are untrusted; GOODSIG is the bar we need.
if [[ ${VERIFY_RC} -ne 0 ]]; then
  echo "Note: gpg exit code ${VERIFY_RC} (untrusted keys are expected without a trustdb)."
fi

echo "Extracting bitcoind and bitcoin-cli..."
tar -xzf "${ARCH_TARBALL}"
BIN_DIR="${WORKDIR}/bitcoin-${VERSION}/bin"
test -x "${BIN_DIR}/bitcoind"
test -x "${BIN_DIR}/bitcoin-cli"

echo "${BIN_DIR}" >> "${GITHUB_PATH:-/dev/null}"
export PATH="${BIN_DIR}:${PATH}"

bitcoind -version | head -n 1
bitcoin-cli -version | head -n 1
echo "Bitcoin Core ${VERSION} installed and verified."
