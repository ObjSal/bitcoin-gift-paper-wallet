#!/usr/bin/env python3
"""CSPRNG binding tests for Python key generation.

Verifies that public generate_* entry points (SegWit, Taproot, Taproot+backup)
consume exactly 32 bytes from secrets.token_bytes and that the finished private
key (including after WIF round-trip) equals those bytes unchanged. Also checks
rejection sampling and fail-closed behavior when the CSPRNG is missing or throws.

These cover the Python paths used by the local server and the Python MCP server.
"""

from __future__ import annotations

import os
import sys

sys.path.insert(0, os.path.join(os.path.dirname(os.path.abspath(__file__)), "..", "server"))

import bitcoin_crypto as bc  # noqa: E402
from bitcoin_crypto import (  # noqa: E402
    N,
    generate_segwit_address,
    generate_taproot_address,
    wif_to_private_key,
)

# Distinctive full-width samples: nonzero high and low bytes, in [1, N-1].
# Chosen so truncation, masking, or weak-PRNG substitution cannot match by chance.
DISTINCTIVE_1 = bytes.fromhex(
    "a15a5a5a5a5a5a5a5a5a5a5a5a5a5a5a5a5a5a5a5a5a5a5a5a5a5a5a5a5a5ac3"
)
DISTINCTIVE_2 = bytes.fromhex(
    "b25b5b5b5b5b5b5b5b5b5b5b5b5b5b5b5b5b5b5b5b5b5b5b5b5b5b5b5b5b5bd4"
)
ALL_ZEROS = b"\x00" * 32
GE_N = N.to_bytes(32, "big")  # == N, rejected by 0 < k < N

assert len(DISTINCTIVE_1) == 32 and DISTINCTIVE_1[0] and DISTINCTIVE_1[-1]
assert len(DISTINCTIVE_2) == 32 and DISTINCTIVE_2[0] and DISTINCTIVE_2[-1]
assert 0 < int.from_bytes(DISTINCTIVE_1, "big") < N
assert 0 < int.from_bytes(DISTINCTIVE_2, "big") < N
assert int.from_bytes(ALL_ZEROS, "big") == 0
assert int.from_bytes(GE_N, "big") >= N

EXPECTED_CHECKS = 14

passed = 0
failed = 0
errors: list[tuple[str, str]] = []


def ok(name: str) -> None:
    global passed
    passed += 1
    print(f"  PASS: {name}")


def fail(name: str, msg: str) -> None:
    global failed
    failed += 1
    errors.append((name, msg))
    print(f"  FAIL: {name} - {msg}")


def assert_true(cond: bool, name: str, msg: str = "") -> None:
    if cond:
        ok(name)
    else:
        fail(name, msg or "assertion failed")


class QueuedCsprng:
    """Replace secrets.token_bytes with a recorded queue of fixed samples."""

    def __init__(self, samples: list[bytes]):
        self._queue = list(samples)
        self.calls: list[int | None] = []
        self.outputs: list[bytes] = []

    def __call__(self, nbytes: int | None = None) -> bytes:
        self.calls.append(nbytes)
        if not self._queue:
            raise RuntimeError("CSPRNG queue exhausted")
        out = self._queue.pop(0)
        if nbytes is not None and len(out) != nbytes:
            raise RuntimeError(f"queued sample length {len(out)} != requested {nbytes}")
        self.outputs.append(out)
        return out


def patch_token_bytes(replacement):
    """Temporarily replace bitcoin_crypto.secrets.token_bytes; always restore."""
    real = bc.secrets.token_bytes
    bc.secrets.token_bytes = replacement
    return real


def restore_token_bytes(real) -> None:
    bc.secrets.token_bytes = real


def wif_raw(wif: str) -> bytes:
    return wif_to_private_key(wif)["private_key"]


def test_segwit_uses_exact_csprng_bytes() -> None:
    name = "segwit: private key == 32-byte CSPRNG sample (WIF round-trip)"
    mock = QueuedCsprng([DISTINCTIVE_1])
    real = patch_token_bytes(mock)
    try:
        wallet = generate_segwit_address(network="mainnet")
        raw = wif_raw(wallet["private_key_wif"])
        assert_true(mock.calls == [32], f"{name} (request len)", f"calls={mock.calls}")
        assert_true(raw == DISTINCTIVE_1, name, f"got {raw.hex()}")
        assert_true(
            bytes.fromhex(wallet["private_key_hex"]) == DISTINCTIVE_1,
            "segwit: private_key_hex == CSPRNG sample",
            f"got {wallet['private_key_hex']}",
        )
    finally:
        restore_token_bytes(real)


def test_taproot_uses_exact_csprng_bytes() -> None:
    name = "taproot: private key == 32-byte CSPRNG sample (WIF round-trip)"
    mock = QueuedCsprng([DISTINCTIVE_1])
    real = patch_token_bytes(mock)
    try:
        wallet = generate_taproot_address(network="mainnet", backup_key=False)
        raw = wif_raw(wallet["private_key_wif"])
        assert_true(mock.calls == [32], f"{name} (request len)", f"calls={mock.calls}")
        assert_true(raw == DISTINCTIVE_1, name, f"got {raw.hex()}")
    finally:
        restore_token_bytes(real)


def test_taproot_backup_uses_exact_csprng_bytes() -> None:
    name = "taproot+backup: both keys == successive 32-byte CSPRNG samples"
    mock = QueuedCsprng([DISTINCTIVE_1, DISTINCTIVE_2])
    real = patch_token_bytes(mock)
    try:
        wallet = generate_taproot_address(network="mainnet", backup_key=True)
        internal = wif_raw(wallet["private_key_wif"])
        backup = wif_raw(wallet["backup_private_key_wif"])
        assert_true(mock.calls == [32, 32], f"{name} (request lens)", f"calls={mock.calls}")
        assert_true(
            internal == DISTINCTIVE_1 and backup == DISTINCTIVE_2,
            name,
            f"internal={internal.hex()} backup={backup.hex()}",
        )
    finally:
        restore_token_bytes(real)


def test_rejection_sampling_discards_out_of_range() -> None:
    name = "rejection sampling: zeros and >=N discarded; next valid used"
    # Three generate paths each get the same rejection pattern before a valid sample.
    cases = [
        ("segwit", lambda: generate_segwit_address(network="mainnet"), 1),
        ("taproot", lambda: generate_taproot_address(network="mainnet", backup_key=False), 1),
        (
            "taproot+backup",
            lambda: generate_taproot_address(network="mainnet", backup_key=True),
            2,
        ),
    ]
    for label, gen, n_keys in cases:
        queue = [ALL_ZEROS, GE_N, DISTINCTIVE_1]
        if n_keys == 2:
            queue.extend([ALL_ZEROS, GE_N, DISTINCTIVE_2])
        mock = QueuedCsprng(queue)
        real = patch_token_bytes(mock)
        try:
            wallet = gen()
            raw = wif_raw(wallet["private_key_wif"])
            if raw != DISTINCTIVE_1:
                fail(f"{name} ({label} internal)", f"got {raw.hex()}")
                continue
            if n_keys == 2:
                backup = wif_raw(wallet["backup_private_key_wif"])
                if backup != DISTINCTIVE_2:
                    fail(f"{name} ({label} backup)", f"got {backup.hex()}")
                    continue
            # Must have consumed the rejected samples (3 draws per key).
            expected_draws = 3 * n_keys
            if len(mock.calls) != expected_draws or any(c != 32 for c in mock.calls):
                fail(
                    f"{name} ({label} draws)",
                    f"calls={mock.calls} expected {expected_draws}×32",
                )
                continue
            ok(f"{name} ({label})")
        finally:
            restore_token_bytes(real)


def test_fail_closed_when_csprng_throws() -> None:
    name = "fail-closed: CSPRNG throw aborts key generation"

    def boom(nbytes=None):
        raise OSError("CSPRNG unavailable")

    real = patch_token_bytes(boom)
    try:
        for label, gen in [
            ("segwit", lambda: generate_segwit_address(network="mainnet")),
            ("taproot", lambda: generate_taproot_address(network="mainnet", backup_key=False)),
            (
                "taproot+backup",
                lambda: generate_taproot_address(network="mainnet", backup_key=True),
            ),
        ]:
            threw = False
            try:
                gen()
            except OSError:
                threw = True
            except Exception as e:
                fail(f"{name} ({label})", f"wrong exception: {type(e).__name__}: {e}")
                continue
            assert_true(threw, f"{name} ({label})", "produced a key instead of erroring")
    finally:
        restore_token_bytes(real)


def test_fail_closed_when_csprng_missing() -> None:
    name = "fail-closed: missing CSPRNG aborts key generation"
    real = patch_token_bytes(None)  # calling None(32) raises TypeError
    try:
        threw = False
        try:
            generate_segwit_address(network="mainnet")
        except TypeError:
            threw = True
        except Exception as e:
            fail(name, f"wrong exception: {type(e).__name__}: {e}")
            return
        assert_true(threw, name, "produced a key instead of erroring")
    finally:
        restore_token_bytes(real)


def main() -> int:
    print("=== CSPRNG binding (Python generate_*) ===")
    test_segwit_uses_exact_csprng_bytes()
    test_taproot_uses_exact_csprng_bytes()
    test_taproot_backup_uses_exact_csprng_bytes()
    test_rejection_sampling_discards_out_of_range()
    test_fail_closed_when_csprng_throws()
    test_fail_closed_when_csprng_missing()

    total = passed + failed
    print(f"\nResults: {passed}/{total} passed, {failed} failed")
    if errors:
        print("\nFailures:")
        for n, m in errors:
            print(f"  - {n}: {m}")
    if total != EXPECTED_CHECKS:
        print(f"ERROR: expected {EXPECTED_CHECKS} checks, got {total}", file=sys.stderr)
        return 1
    return 0 if failed == 0 else 1


if __name__ == "__main__":
    sys.exit(main())
