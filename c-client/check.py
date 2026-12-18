# Copyright (c) 2025-2026 BlackShield LDA
# SPDX-License-Identifier: Apache-2.0
"""Run ./stream against an emulated device and check what the device saw.

usage: python check.py <psk-file> <stream> <stream-built-with-pkg-config> <sled_device>

1. An emulated device (pyshieldnet DeviceEmulator) starts on this host's first
   non-loopback address, and an mDNS record for it is published under a private
   service type, so the test never talks to a real device on the network.
2. `stream --discover` must list it.
3. `stream` finds it by instance name and streams; halfway through, the device is
   "restarted" (a new emulator on the same port). The program must notice,
   reconnect, set the brightness again and carry on.
4. On exit the device must have received a black last frame. The emulator has only
   PIXEL mode, so no SET_MODE may have been sent.
5. A short run of the pkg-config build connects by --address and --port.
6. Against sled_device (the "Build a device" program), which starts in a mode of its
   own (2), stream must switch it to PIXEL and put it back in mode 2 on exit.
"""
import signal
import socket
import subprocess
import sys
import threading
import time

from pyshieldnet.device import DeviceEmulator, DeviceHandler, Geometry, local_ipv4
from zeroconf import ServiceInfo, Zeroconf

INSTANCE = "3f9a1c2e-7b40-8d15-a6e2-24ec4a1b2c3d"
DEVICE_ID = bytes.fromhex("24ec4a1b2c3d0000")   # the instance's last 12 hex digits + 0000
SERVICE = "_sledtut._udp"


class Recorder(DeviceHandler):
    """Remembers the modes the client asked for."""

    def __init__(self):
        super().__init__(Geometry(strips=2, leds=60))
        self.modes = []
        self.lock = threading.Lock()

    def set_mode(self, wire_mode):
        with self.lock:
            self.modes.append(wire_mode)
        return super().set_mode(wire_mode)


def fail(msg):
    print(f"FAIL: {msg}", file=sys.stderr)
    sys.exit(1)


def read_psk(path):
    with open(path) as f:
        return bytearray.fromhex(f.read().strip())


def check_end(h, name):
    if h.frame_count == 0:
        fail(f"{name}: no frames arrived")
    if any(h.frames[-1].pixels):
        fail(f"{name}: last frame is not black")
    if h.modes:
        fail(f"{name}: SET_MODE sent to a device already in PIXEL mode: {h.modes}")
    if h.brightness != 64:
        fail(f"{name}: brightness is {h.brightness}, not 64")
    print(f"{name}: {h.frame_count} frames, last one black, modes set {h.modes}, "
          f"brightness {h.brightness}")


def check_modes(psk_file, stream, sled_device, ip):
    """6. A device with a mode of its own: switched to PIXEL, then put back."""
    store = psk_file + ".store"
    subprocess.run([sled_device, "provision", DEVICE_ID.hex(), store], check=True,
                   env={"SHIELDNET_PSK_FILE": psk_file}, stdout=subprocess.DEVNULL)
    dev = subprocess.Popen([sled_device, "run", "-same-host", ip, "0", store],
                           stdout=subprocess.PIPE, stderr=subprocess.DEVNULL, text=True)
    try:
        port = dev.stdout.readline().rsplit(":", 1)[1].strip()
        out = subprocess.run([stream, "--psk-file", psk_file, "--instance", INSTANCE, "--address", ip,
                              "--port", port, "--same-host", "--seconds", "2"],
                             capture_output=True, text=True, timeout=60)
    finally:
        dev.send_signal(signal.SIGINT)
        dev_out = dev.communicate(timeout=10)[0]
    print(out.stdout, end="")
    if out.returncode != 0 or "device mode 2" not in out.stdout \
            or "sent black, device left in mode 2" not in out.stdout:
        fail(f"stream against sled_device: {out.returncode}\n{out.stdout}{out.stderr}")
    frames = [ln for ln in dev_out.splitlines() if ln.startswith("frame ")]
    if not frames or "first #000000, mean #000000" not in frames[-1]:
        fail(f"sled_device: last frame not black: {frames[-1:]}")
    if dev_out.splitlines().count("mode 2") != 1 or dev_out.find("mode 1") > dev_out.find("mode 2"):
        fail(f"sled_device: modes not 1 then 2:\n{dev_out}")
    print(f"sled_device: {len(frames)} frames, last one black, mode 1 then back to 2")


def main(psk_file, stream, stream_pc, sled_device):
    psk = read_psk(psk_file)
    addrs = local_ipv4()
    if not addrs:
        fail("no non-loopback IPv4 address on this host")
    ip = addrs[0]

    first = Recorder()
    emu = DeviceEmulator(first, DEVICE_ID, psk, bind=ip, source_check=False)
    emu.start()
    port = emu.port
    zc = Zeroconf(interfaces=[ip])
    info = ServiceInfo(f"{SERVICE}.local.", f"{INSTANCE}.{SERVICE}.local.",
                       addresses=[socket.inet_aton(ip)], port=port,
                       properties={"type": "LedMatrix", "label": "Stage left", "caps": "pixel,pts"},
                       server="sled-tutorial.local.")
    zc.register_service(info)
    try:
        # 2. discovery
        out = subprocess.run([stream, "--psk-file", psk_file, "--discover", "--service", SERVICE],
                             capture_output=True, text=True, timeout=30)
        print(out.stdout, end="")
        if out.returncode != 0 or INSTANCE not in out.stdout:
            fail(f"--discover did not list the device: {out.stderr}")

        # 3. stream by instance name, with a device restart in the middle
        run = subprocess.Popen([stream, "--psk-file", psk_file, "--instance", INSTANCE,
                                "--service", SERVICE, "--same-host", "--seconds", "20",
                                "--brightness", "64"])
        deadline = time.monotonic() + 15
        while first.frame_count < 60:
            if time.monotonic() > deadline or run.poll() is not None:
                run.kill()
                fail("no frames arrived at the first device")
            time.sleep(0.1)
        emu.stop()
        if first.modes or first.brightness != 64:
            fail(f"first device: modes {first.modes}, brightness {first.brightness}")
        print(f"first device: {first.frame_count} frames, modes set {first.modes}; restarting it")
        second = Recorder()
        emu = DeviceEmulator(second, DEVICE_ID, psk, bind=ip, port=port, source_check=False)
        emu.start()
        if run.wait(timeout=60) != 0:
            fail(f"stream exited with {run.returncode}")
        check_end(second, "second device")
        emu.stop()

        # 5. by address, no discovery
        third = Recorder()
        emu = DeviceEmulator(third, DEVICE_ID, psk, bind=ip, source_check=False)
        emu.start()
        rc = subprocess.run([stream_pc, "--psk-file", psk_file, "--instance", INSTANCE, "--address", ip,
                             "--port", str(emu.port), "--same-host", "--seconds", "3",
                             "--brightness", "64"], timeout=60).returncode
        if rc != 0:
            fail(f"stream --address exited with {rc}")
        check_end(third, "by address")
    finally:
        emu.stop()
        zc.unregister_service(info)
        zc.close()
        psk[:] = bytes(len(psk))
    check_modes(psk_file, stream, sled_device, ip)
    print("OK")


if __name__ == "__main__":
    main(*sys.argv[1:5])
