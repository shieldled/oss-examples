# SPDX-License-Identifier: Apache-2.0
"""Read a ShieldNet PSK file: 64 hex digits, whitespace ignored."""
import os
import stat
import sys

_HEX = b"0123456789abcdef"


def read_psk(path):
    """Return the 32-byte PSK in a bytearray, so the caller can wipe it."""
    if stat.S_IMODE(os.stat(path).st_mode) & 0o077:
        print(f"warning: others can read {path}; run: chmod 600 {path}", file=sys.stderr)
    raw = bytearray(256)
    with open(path, "rb", buffering=0) as f:
        n = f.readinto(raw)
    digits = raw[:n].translate(None, b" \t\r\n").lower()
    try:
        if len(digits) != 64:
            raise ValueError(f"{path} must hold 64 hex digits")
        psk = bytearray(32)
        for i in range(32):
            psk[i] = _HEX.index(digits[2 * i]) << 4 | _HEX.index(digits[2 * i + 1])
        return psk
    finally:
        raw[:] = bytes(len(raw))
        digits[:] = bytes(len(digits))
