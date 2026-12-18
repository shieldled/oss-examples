# SPDX-License-Identifier: Apache-2.0
"""Run an emulated ShieldLED device until Ctrl+C.

usage: python emulator.py PSK_FILE [--address A] [--port 7700] [--strips 4] [--leds 60]
                          [--rgbw] [--same-host]
"""
import argparse
import threading

from pyshieldnet.client import device_id_from_instance
from pyshieldnet.device import DeviceEmulator, DeviceHandler, Geometry, local_ipv4

from pskfile import read_psk

INSTANCE = "3f9a1c2e-7b40-8d15-a6e2-24ec4a1b2c3d"


class Counter(DeviceHandler):
    """Prints a line every 100 frames."""

    def publish_pixel_frame(self, frame):
        if self.frame_count % 100 == 99:
            print(f"{self.frame_count + 1} frames received", flush=True)
        return super().publish_pixel_frame(frame)


def main():
    p = argparse.ArgumentParser(description="Run an emulated ShieldLED device.")
    p.add_argument("psk_file")
    p.add_argument("--address", help="the address to listen on (default: the first one)")
    p.add_argument("--port", type=int, default=7700)
    p.add_argument("--strips", type=int, default=4)
    p.add_argument("--leds", type=int, default=60)
    p.add_argument("--rgbw", action="store_true")
    p.add_argument("--same-host", action="store_true",
                   help="admit controllers on this machine (development only)")
    args = p.parse_args()

    address = args.address or local_ipv4()[0]
    geometry = Geometry(strips=args.strips, leds=args.leds, bpp=4 if args.rgbw else 3,
                        max_payload=16448)
    psk = read_psk(args.psk_file)
    try:
        emu = DeviceEmulator(Counter(geometry), device_id_from_instance(INSTANCE), psk,
                             bind=address, port=args.port, source_check=not args.same_host)
    finally:
        psk[:] = bytes(32)
    with emu:
        print(f"listening on {address}:{emu.port}, instance {INSTANCE}", flush=True)
        try:
            threading.Event().wait()
        except KeyboardInterrupt:
            pass


if __name__ == "__main__":
    main()
