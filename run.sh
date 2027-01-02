#!/usr/bin/env bash
set -e

cd "$(dirname "$0")"

# Check Python
if ! command -v python3 &>/dev/null; then
    echo "ERROR: python3 is not installed"
    exit 1
fi

# Check a picture of a bill
if [ ! -f "assets/bills/genesis.png" ]; then
    echo "ERROR: assets/bills/genesis.png not found in $(pwd)"
    echo "Make sure to run this from the bitcoin-gift-paper-wallet directory."
    exit 1
fi

# Parse arguments
PORT="8080"
REGTEST=""
BIND_ARGS=()
ARGS=("$@")
i=0
while [ $i -lt ${#ARGS[@]} ]; do
    arg="${ARGS[$i]}"
    if [ "$arg" = "--regtest" ]; then
        REGTEST="--regtest"
    elif [ "$arg" = "--bind" ]; then
        i=$((i + 1))
        BIND_ARGS=(--bind "${ARGS[$i]}")
    elif [[ "$arg" == --bind=* ]]; then
        BIND_ARGS=(--bind "${arg#--bind=}")
    elif [[ "$arg" =~ ^[0-9]+$ ]]; then
        PORT="$arg"
    else
        echo "Unknown argument: $arg"
        echo "Usage: ./run.sh [port] [--regtest] [--bind ADDR]"
        exit 1
    fi
    i=$((i + 1))
done

# If regtest, check Bitcoin Core is installed
if [ -n "$REGTEST" ]; then
    for bin in bitcoind bitcoin-cli; do
        if ! command -v "$bin" &>/dev/null; then
            echo "ERROR: $bin not found in PATH"
            echo "Install Bitcoin Core: brew install bitcoin (macOS)"
            exit 1
        fi
    done
    echo "Starting Bitcoin Gift Wallet (REGTEST) on http://localhost:$PORT"
else
    echo "Starting Bitcoin Gift Wallet on http://localhost:$PORT"
fi

python3 server/server.py "$PORT" $REGTEST "${BIND_ARGS[@]}"
