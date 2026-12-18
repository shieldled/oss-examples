#!/usr/bin/env bash
# Copyright (c) 2025-2026 BlackShield LDA
# SPDX-License-Identifier: Apache-2.0
#
# Runs the "Your first stream" tutorial as written: the pretend device, light.py and
# rainbow.py on this machine; then, with Docker, the device in one container and
# discover.py plus light.py (SAME_HOST = False, as the page says) in another.
set -euo pipefail
cd "$(dirname "$0")"
INSTANCE=3f9a1c2e-7b40-8d15-a6e2-24ec4a1b2c3d

[ -x .venv/bin/python ] || python3 -m venv .venv
.venv/bin/pip install -q pyshieldnet
. .venv/bin/activate

work=$(mktemp -d)
emu= net=
cleanup() {
    [ -n "$emu" ] && kill "$emu" 2>/dev/null
    if [ -n "$net" ]; then
        docker rm -f "$net-dev" >/dev/null 2>&1 || true
        docker network rm "$net" >/dev/null 2>&1 || true
    fi
    rm -rf "$work"
}
trap cleanup EXIT

# The tutorial's folder, as the reader builds it.
cp pskfile.py emulator.py light.py rainbow.py discover.py "$work/"
cd "$work"
install -m 600 /dev/null psk.hex
openssl rand -hex 32 > psk.hex

echo "== the pretend device, light.py and rainbow.py on this machine"
python emulator.py > emulator.log 2>&1 &
emu=$!
for _ in $(seq 50); do grep -q listening emulator.log && break; sleep 0.1; done
address=$(sed -n 's/^A pretend device is listening on \([0-9.]*\), port 7700\..*/\1/p' emulator.log)
[ -n "$address" ] || { cat emulator.log; exit 1; }
python light.py "$address" | tee light.log
grep -qx "Connected: 4 outputs of 30 LEDs" light.log
grep -qx "frame 1: first LED (255, 0, 0)" emulator.log
python rainbow.py "$address" | tee rainbow.log
grep -qx "Sent 300 frames. The device showed 302." rainbow.log
kill "$emu"; wait "$emu" 2>/dev/null || true; emu=
grep -qx "frame 301: first LED (0, 0, 0)" emulator.log      # the last frame is black

if ! docker info >/dev/null 2>&1; then
    echo "== Docker not available: skipped the two-machine run"
    echo PASS; exit 0
fi

echo "== the device in one container; discover.py and light.py in another"
sed -i 's/^SAME_HOST = True /SAME_HOST = False/' light.py
grep -q "^SAME_HOST = False" light.py
cp "$OLDPWD/../without-hardware/_announce.py" .
net="sn-first-stream-$$"
docker network create "$net" >/dev/null
docker run -d --name "$net-dev" --network "$net" -v "$work":/t -w /t python:3.12-slim sh -c '
        pip install -q --root-user-action=ignore pyshieldnet zeroconf 2>/dev/null
        python _announce.py "$(hostname -i)" &
        exec python emulator.py' >/dev/null
for _ in $(seq 120); do docker logs "$net-dev" 2>&1 | grep -q announced && break; sleep 0.5; done
dev_addr=$(docker inspect -f '{{range .NetworkSettings.Networks}}{{.IPAddress}}{{end}}' "$net-dev")
docker run --rm --network "$net" -v "$work":/t -w /t python:3.12-slim sh -c "
        pip install -q --root-user-action=ignore pyshieldnet 2>/dev/null
        python discover.py 3 && python light.py $dev_addr" | tee remote.log
grep -qx "Stage left  $dev_addr:7700  instance $INSTANCE  (_sled_s3._udp)" remote.log
grep -qx "Connected: 4 outputs of 30 LEDs" remote.log
echo PASS
