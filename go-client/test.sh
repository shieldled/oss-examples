#!/bin/sh
# Builds the Go client tutorial and runs it against an emulated device (pyshieldnet's
# DeviceEmulator); exits non-zero on failure.
set -eu
cd "$(dirname "$0")"

if [ ! -x .venv/bin/python ]; then
    python3 -m venv .venv
    .venv/bin/pip install --quiet pyshieldnet==1.1.0
fi

tmp=$(mktemp -d)
trap 'rm -rf "$tmp"' EXIT
go build -o "$tmp/go-client" .
umask 077
head -c32 /dev/urandom | xxd -p -c64 > "$tmp/psk.hex"   # a throwaway key

.venv/bin/python emulator.py "$tmp/psk.hex" 100 -- \
    "$tmp/go-client" --psk-file "$tmp/psk.hex" \
    --address {address} --port {port} --instance {instance} --same-host \
    --brightness 100 --seconds 25
