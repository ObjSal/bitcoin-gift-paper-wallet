#!/usr/bin/env bash
# Runs when a Claude session starts (.claude/settings.json). Only a cloud session
# is set up; on anybody's own computer this does nothing.
[ "${CLAUDE_CODE_REMOTE:-}" = "true" ] || exit 0
cd "$(dirname "$0")/.." || exit 0
log=/tmp/gift-wallet-setup.log
if scripts/cloud-setup.sh > "$log" 2>&1; then
  echo "The gift wallet's tools are installed. Run the tests with: python3 tests/run_all.py"
else
  echo "Setting up the gift wallet's tools failed; see $log. Its last lines:"; tail -n 5 "$log"
fi
exit 0
