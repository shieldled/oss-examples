#!/usr/bin/env bash
# SPDX-License-Identifier: Apache-2.0
# Runs the "Work without hardware" tutorial end to end: the pytest suite, sled-stream
# with --emulate and with --same-host, and (with Docker available) an emulator in one
# container streamed to from another, as from another machine.
# STREAMER_REPO overrides where sled-stream is cloned from.
set -euo pipefail
cd "$(dirname "$0")"
STREAMER_REPO=${STREAMER_REPO:-https://github.com/shieldled/sled-stream.git}

[ -x .venv/bin/python ] || python3 -m venv .venv
.venv/bin/pip install -q pyshieldnet pytest
. .venv/bin/activate

work=$(mktemp -d)
emu=
net=
cleanup() {
    [ -n "$emu" ] && kill "$emu" 2>/dev/null
    if [ -n "$net" ]; then
        docker rm -f "$net-dev" >/dev/null 2>&1 || true
        docker network rm "$net" >/dev/null 2>&1 || true
    fi
    rm -rf "$work"
}
trap cleanup EXIT

echo "== pytest"
pytest -q test_chase.py

echo "== sled-stream --emulate"
git clone -q "$STREAMER_REPO" "$work/sled-stream"
pip install -q "$work/sled-stream"
sled-stream run strip.toml test:testsrc --emulate --strips 4 --leds 60 --duration 3 \
    | tee "$work/emulate.log"
grep -q "^streaming test:testsrc -> 4 x 60 LEDs (60 mapped, RGB), canvas 60 x 1, 30 fps$" \
    "$work/emulate.log"
grep -q "[0-9]* skipped (device busy), 0 reconnects; the emulated device received" "$work/emulate.log"

echo "== emulator.py --same-host and sled-stream --same-host"
install -m 600 /dev/null "$work/psk.hex"
openssl rand -hex 32 > "$work/psk.hex"
python emulator.py "$work/psk.hex" --same-host > "$work/emulator.log" 2>&1 &
emu=$!
for _ in $(seq 50); do grep -q listening "$work/emulator.log" && break; sleep 0.1; done
address=$(sed -n 's/^listening on \([0-9.]*\):7700, instance .*/\1/p' "$work/emulator.log")
[ -n "$address" ] || { cat "$work/emulator.log"; exit 1; }
sed "s/192\.168\.1\.50/$address/" strip.toml > "$work/strip.toml"
sled-stream run "$work/strip.toml" test:testsrc --same-host --duration 5 | tee "$work/run.log"
grep -q "^sent [0-9]* frames, [0-9]* skipped (device busy), 0 reconnects$" "$work/run.log"
kill "$emu"; wait "$emu" 2>/dev/null || true; emu=
cat "$work/emulator.log"
grep -q "^100 frames received$" "$work/emulator.log"

if ! docker info >/dev/null 2>&1; then
    echo "== Docker not available: skipped the two-machine run"
    echo "PASS"
    exit 0
fi

echo "== emulator.py in one container, sled-stream in another"
image=sn-portal-without-hardware:1
docker build -q -t "$image" - >/dev/null <<'EOF'
FROM python:3.12-slim
RUN apt-get update && apt-get install -y --no-install-recommends ffmpeg \
    && rm -rf /var/lib/apt/lists/*
RUN pip install -q --root-user-action=ignore pyshieldnet numpy
EOF
net="sn-without-hardware-$$"
docker network create "$net" >/dev/null
docker run -d --name "$net-dev" --network "$net" -v "$PWD":/ex:ro -v "$work":/work:ro \
    -w /ex "$image" sh -c 'exec python emulator.py /work/psk.hex --address $(hostname -i)' \
    >/dev/null
for _ in $(seq 50); do docker logs "$net-dev" 2>&1 | grep -q listening && break; sleep 0.2; done
docker logs "$net-dev"
dev_addr=$(docker inspect -f '{{range .NetworkSettings.Networks}}{{.IPAddress}}{{end}}' "$net-dev")
sed "s/192\.168\.1\.50/$dev_addr/" strip.toml > "$work/strip-remote.toml"
docker run --rm --network "$net" -v "$work":/work -w /work "$image" sh -c '
        pip install -q --root-user-action=ignore ./sled-stream 2>/dev/null
        sled-stream run strip-remote.toml test:testsrc --duration 3' | tee "$work/remote.log"
grep -q "^sent [0-9]* frames, [0-9]* skipped (device busy), 0 reconnects$" "$work/remote.log"
echo "PASS"
