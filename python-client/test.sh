#!/bin/sh
# Runs the Python client tutorial against an emulated device; exits non-zero on failure.
set -eu
cd "$(dirname "$0")"

if [ ! -x .venv/bin/python ]; then
    python3 -m venv .venv
    .venv/bin/pip install --quiet pyshieldnet==1.1.0
fi

tmp=$(mktemp -d)
trap 'rm -rf "$tmp"' EXIT
umask 077
head -c32 /dev/urandom | xxd -p -c64 > "$tmp/psk.hex"   # a throwaway key

.venv/bin/python client.py --help > /dev/null
.venv/bin/python emulator.py "$tmp/psk.hex" 100 -- \
    .venv/bin/python -u client.py --psk-file "$tmp/psk.hex" \
    --address {address} --port {port} --instance {instance} --same-host \
    --brightness 100 --seconds 25
