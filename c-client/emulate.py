# Copyright (c) 2025-2026 BlackShield LDA
# SPDX-License-Identifier: Apache-2.0
"""An emulated ShieldLED device on this machine, to try the C client without hardware.

usage: python emulate.py <psk-file>

Listens on this host's first non-loopback IPv4 address, as the device whose instance
name is 3f9a1c2e-7b40-8d15-a6e2-24ec4a1b2c3d, and prints what a client does to it.
Stop it with Ctrl-C. Clients on this host connect with SNC_CONNECT_SAME_HOST
(stream --same-host); the emulator admits them because source_check is off.
"""
import signal
import sys
import threading

from pyshieldnet.device import DeviceEmulator, DeviceHandler, Geometry, local_ipv4

INSTANCE = "3f9a1c2e-7b40-8d15-a6e2-24ec4a1b2c3d"
DEVICE_ID = bytes.fromhex(INSTANCE[-12:] + "0000")   # what snc_device_id_from_instance gives


class Printer(DeviceHandler):
    """Runs on the emulator's own thread: keep each method quick."""

    def publish_pixel_frame(self, frame):
        if self.frame_count % 100 == 0:
            print(f"frame {frame.frame_number}: first pixel {frame.pixels[:4].hex()}", flush=True)
        return super().publish_pixel_frame(frame)

    def set_brightness(self, value):
        print(f"brightness {value}", flush=True)
        super().set_brightness(value)


def main(psk_file):
    with open(psk_file) as f:
        psk = bytearray.fromhex(f.read().strip())
    ip = local_ipv4()[0]
    handler = Printer(Geometry(strips=2, leds=60))
    emu = DeviceEmulator(handler, DEVICE_ID, psk, bind=ip, source_check=False)
    psk[:] = bytes(len(psk))                           # the emulator keeps k_dev only
    emu.start()
    print(f"device {INSTANCE} listening on {ip} port {emu.port}", flush=True)
    stop = threading.Event()
    signal.signal(signal.SIGINT, lambda *_: stop.set())
    signal.signal(signal.SIGTERM, lambda *_: stop.set())
    stop.wait()
    emu.stop()
    last = handler.frames[-1].pixels if handler.frames else b""
    print(f"received {handler.frame_count} frames, last one "
          f"{'black' if last and not any(last) else 'not black'}, mode {handler.mode}, "
          f"brightness {handler.brightness}", flush=True)


if __name__ == "__main__":
    if len(sys.argv) != 2:
        sys.exit(__doc__.strip().splitlines()[2])
    main(sys.argv[1])
