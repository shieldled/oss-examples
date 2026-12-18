#!/bin/sh
# Copyright (c) 2025-2026 BlackShield LDA
# SPDX-License-Identifier: Apache-2.0
#
# The "Build a device" tutorial, end to end, with the tutorial's own commands:
# libsodium 1.0.20 built into ~/.local (or copied from SODIUM_PREFIX if that holds
# 1.0.19 or newer), libshieldnet v1.1.0 cloned from GitHub, sled_device built and
# provisioned with a throwaway key, then announced and driven by pyshieldnet and by
# the Python tutorial's client (check.py).
# HOME is $BUILD/home, so your real ~/.local is neither used nor changed.
# Everything goes into $BUILD (default: build/test), which is wiped first.
set -eu
HERE=$(cd "$(dirname "$0")" && pwd)
BUILD=${BUILD:-$HERE/build/test}
SODIUM_PREFIX=${SODIUM_PREFIX:-}

rm -rf "$BUILD"
mkdir -p "$BUILD/home/src" "$BUILD/work"
export HOME="$BUILD/home"
unset PKG_CONFIG_PATH LD_LIBRARY_PATH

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

echo "== libshieldnet v1.1.0"
(cd ~/src && git clone --branch v1.1.0 https://github.com/shieldled/libshieldnet.git 2>/dev/null)

echo "== sled_device"
cp "$HERE/sled_device.c" "$HERE/CMakeLists.txt" "$BUILD/work/"
cd "$BUILD/work"
PKG_CONFIG_PATH=$HOME/.local/lib/pkgconfig cmake -S . -B build -DSHIELDNET_DIR=$HOME/src/libshieldnet | grep -i sodium
cmake --build build >/dev/null

echo "== pyshieldnet"
[ -x "$HERE/.venv/bin/python" ] || python3 -m venv "$HERE/.venv"
"$HERE/.venv/bin/pip" install --quiet --disable-pip-version-check pyshieldnet==1.1.0 zeroconf==0.154.0

echo "== provision"
(umask 077; od -An -tx1 -N32 /dev/urandom | tr -d ' \n' > psk.hex)
SHIELDNET_PSK_FILE=psk.hex build/sled_device provision 24ec4a1b2c3d0000 device.store
ls -l device.store | cut -c1-10
if build/sled_device provision 24ec4a1b2c3d0000 x.store 2>/dev/null; then
    echo "FAIL: provisioned without a PSK file"; exit 1
fi

echo "== run"
"$HERE/.venv/bin/python" "$HERE/check.py" build/sled_device device.store psk.hex \
    "$HERE/../python-client/client.py"
