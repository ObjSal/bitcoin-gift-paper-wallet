#!/bin/bash
# Build .mcpb bundle for Claude Desktop distribution.
# Usage: cd mcp && ./build.sh
#
# Output: dist/bitcoin-gift-wallet-v<version>.mcpb

set -euo pipefail

SCRIPT_DIR="$(cd "$(dirname "$0")" && pwd)"
PROJECT_ROOT="$(dirname "$SCRIPT_DIR")"
BUILD_DIR="$SCRIPT_DIR/dist/bundle"
OUTPUT_DIR="$SCRIPT_DIR/dist"

# Read version from manifest.json (single source of truth)
VERSION=$(node -e "console.log(require('$SCRIPT_DIR/manifest.json').version)")
echo "==> Building bitcoin-gift-wallet v${VERSION}..."

# Sync version to package.json
node -e "
const fs = require('fs');
const pkg = JSON.parse(fs.readFileSync('$SCRIPT_DIR/package.json', 'utf8'));
pkg.version = '$VERSION';
fs.writeFileSync('$SCRIPT_DIR/package.json', JSON.stringify(pkg, null, 2) + '\n');
"

echo "==> Cleaning previous build..."
rm -rf "$BUILD_DIR"
mkdir -p "$BUILD_DIR/server" "$BUILD_DIR/js" "$BUILD_DIR/assets/bills"

echo "==> Copying manifest and package files..."
cp "$SCRIPT_DIR/manifest.json" "$BUILD_DIR/"
cp "$SCRIPT_DIR/package.json" "$BUILD_DIR/"
cp "$SCRIPT_DIR/package-lock.json" "$BUILD_DIR/"

echo "==> Copying server entry point..."
cp "$SCRIPT_DIR/mcp_server.js" "$BUILD_DIR/server/index.js"

echo "==> Copying JS modules..."
cp "$PROJECT_ROOT/js/bitcoin_crypto.js" "$BUILD_DIR/js/"
cp "$PROJECT_ROOT/js/qr_generator.js" "$BUILD_DIR/js/"
cp "$PROJECT_ROOT/js/bill_generator.js" "$BUILD_DIR/js/"

echo "==> Copying assets..."
cp "$PROJECT_ROOT"/assets/bills/{genesis,cypherpunk,terminal}.png "$BUILD_DIR/assets/bills/"

echo "==> Installing production dependencies, exactly as in package-lock.json..."
(cd "$BUILD_DIR" && npm ci --omit=dev --ignore-scripts --no-audit --no-fund 2>&1 | tail -3)

echo "==> Adding the picture library for macOS, Windows and Linux..."
node "$SCRIPT_DIR/platform_packages.js" install "$BUILD_DIR"

echo "==> Packing .mcpb bundle..."
MCPB_FILE="bitcoin-gift-wallet-v${VERSION}.mcpb"
(cd "$SCRIPT_DIR/packer" && npm ci --ignore-scripts --no-audit --no-fund 2>&1 | tail -1)
"$SCRIPT_DIR/packer/node_modules/.bin/mcpb" pack "$BUILD_DIR" "$OUTPUT_DIR/$MCPB_FILE"

echo ""
echo "==> Done! Bundle created at:"
echo "    $OUTPUT_DIR/$MCPB_FILE"
echo ""
echo "    Install in Claude Desktop by double-clicking the file."
echo "    Releases are built by .github/workflows/release.yml, not from this file."
