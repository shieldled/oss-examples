#!/bin/sh
# Copyright (c) 2025-2026 BlackShield LDA
# SPDX-License-Identifier: Apache-2.0
#
# The "Write a client in C" tutorial, end to end, with the tutorial's own commands:
# libsodium 1.0.20 built into ~/.local (or copied from SODIUM_PREFIX if that holds
# 1.0.19 or newer), libshieldnet v1.1.0 and libshieldnet-client v1.0.2 cloned from
# GitHub and installed into ~/.local, stream built with CMake and with pkg-config,
# then run against an emulated device (check.py, emulate.py) and against the "Build
# a device" program, which has a mode of its own to restore.
# HOME is $BUILD/home, so your real ~/.local is neither used nor changed.
# Everything goes into $BUILD (default: build/test), which is wiped first.
set -eu
HERE=$(cd "$(dirname "$0")" && pwd)
BUILD=${BUILD:-$HERE/build/test}
SODIUM_PREFIX=${SODIUM_PREFIX:-}
INSTANCE=3f9a1c2e-7b40-8d15-a6e2-24ec4a1b2c3d

rm -rf "$BUILD"
mkdir -p "$BUILD/home/src" "$BUILD/work"
export HOME="$BUILD/home"
unset PKG_CONFIG_PATH LD_LIBRARY_PATH CMAKE_PREFIX_PATH

echo "== libsodium"
if [ -n "$SODIUM_PREFIX" ] &&
   PKG_CONFIG_PATH="$SODIUM_PREFIX/lib/pkgconfig" pkg-config --atleast-version=1.0.19 libsodium; then
    echo "copying libsodium from $SODIUM_PREFIX into ~/.local"
    mkdir -p ~/.local
    cp -a "$SODIUM_PREFIX/." ~/.local/
    sed -i "s|^prefix=.*|prefix=$HOME/.local|" ~/.local/lib/pkgconfig/libsodium.pc
else
    (
        cd ~/src
        curl -sSLfO https://download.libsodium.org/libsodium/releases/libsodium-1.0.20.tar.gz
        echo "ebb65ef6ca439333c2bb41a0c1990587288da07f6c7fd07cb3a18cc18d30ce19  libsodium-1.0.20.tar.gz" | sha256sum -c -
        tar -xzf libsodium-1.0.20.tar.gz
        cd libsodium-1.0.20
        ./configure --prefix="$HOME/.local" >/dev/null
        make -j"$(nproc)" >/dev/null 2>&1 && make install >/dev/null 2>&1
    )
fi
PKG_CONFIG_PATH=$HOME/.local/lib/pkgconfig pkg-config --modversion libsodium

echo "== libshieldnet-client"
(
    cd ~/src
    git clone --branch v1.1.0 https://github.com/shieldled/libshieldnet.git 2>/dev/null
    git clone --branch v1.0.2 https://github.com/shieldled/libshieldnet-client.git 2>/dev/null
    cd libshieldnet-client
    cmake -S . -B build/release -DCMAKE_BUILD_TYPE=Release -DCMAKE_INSTALL_LIBDIR=lib | grep -i sodium
    cmake --build build/release -j >/dev/null
    cmake --install build/release --prefix ~/.local >/dev/null
)
ls ~/.local/lib/libshieldnet-client.so.1.0.2 ~/.local/lib/cmake/shieldnet-client/shieldnet-client-config.cmake

echo "== stream, with CMake"
cp "$HERE/stream.c" "$HERE/CMakeLists.txt" "$BUILD/work/"
(
    cd "$BUILD/work"
    cmake -S . -B build -DCMAKE_PREFIX_PATH=$HOME/.local >/dev/null
    cmake --build build >/dev/null
)

echo "== stream, with pkg-config"
(
    cd "$BUILD/work"
    export PKG_CONFIG_PATH=$HOME/.local/lib/pkgconfig
    cc -std=c11 -Wall -Wextra stream.c $(pkg-config --cflags --libs shieldnet-client) -Wl,-rpath,$HOME/.local/lib -o stream
    if ./stream 2>&1 | head -1 | grep -q '^usage:'; then :; else echo "FAIL: ./stream does not run"; exit 1; fi
)

echo "== sled_device, from the Build a device tutorial"
PKG_CONFIG_PATH=$HOME/.local/lib/pkgconfig cmake -S "$HERE/../device" -B "$BUILD/device" \
    -DSHIELDNET_DIR="$HOME/src/libshieldnet" >/dev/null
cmake --build "$BUILD/device" -j >/dev/null

echo "== pyshieldnet"
[ -x "$HERE/.venv/bin/python" ] || python3 -m venv "$HERE/.venv"
"$HERE/.venv/bin/pip" install --quiet --disable-pip-version-check pyshieldnet==1.1.0 zeroconf==0.154.0

echo "== run"
cd "$BUILD/work"
(umask 077; od -An -tx1 -N32 /dev/urandom | tr -d ' \n' > psk.hex)
"$HERE/.venv/bin/python" "$HERE/check.py" "$BUILD/work/psk.hex" "$BUILD/work/build/stream" \
    "$BUILD/work/stream" "$BUILD/device/sled_device"

echo "== emulate.py, as the tutorial runs it"
"$HERE/.venv/bin/python" "$HERE/emulate.py" psk.hex > emulate.log 2>&1 &
EMU=$!
for _ in 1 2 3 4 5 6 7 8 9 10; do grep -q ' port ' emulate.log && break; sleep 0.5; done
ADDR=$(sed -n 's/.* listening on \([0-9.]*\) port \([0-9]*\)$/\1/p' emulate.log)
PORT=$(sed -n 's/.* listening on \([0-9.]*\) port \([0-9]*\)$/\2/p' emulate.log)
build/stream --psk-file psk.hex --address "$ADDR" --port "$PORT" \
    --instance $INSTANCE --same-host --seconds 10
if build/stream --psk-file psk.hex --address "$ADDR" --port "$PORT" --instance $INSTANCE \
        --seconds 3 2> nosamehost.log; then
    echo "FAIL: connected to this host without --same-host"; kill "$EMU"; exit 1
fi
cat nosamehost.log
grep -q "cannot connect to .*: bad argument" nosamehost.log
kill -INT "$EMU"
wait "$EMU"
cat emulate.log
grep -Eq '^received [0-9]+ frames, last one black, mode 1, brightness 128$' emulate.log
echo "OK: emulate.py"
