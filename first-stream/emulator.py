# Copyright (c) 2025-2026 BlackShield LDA
# SPDX-License-Identifier: Apache-2.0
"""A pretend ShieldLED device: 4 outputs of 30 LEDs, drawn in your terminal.

usage: python emulator.py
"""
import sys
import threading

from pyshieldnet.client import device_id_from_instance
from pyshieldnet.device import DeviceEmulator, DeviceHandler, Geometry, local_ipv4

from pskfile import read_psk

INSTANCE = "3f9a1c2e-7b40-8d15-a6e2-24ec4a1b2c3d"   # the device's name on the network
OUTPUTS, LEDS = 4, 30


class Leds(DeviceHandler):
    """Draws every frame it receives as four rows of coloured dots."""

    drawn = False

    def publish_pixel_frame(self, frame):
        px = frame.pixels
        rows = []
        for out in range(OUTPUTS):
            dots = ""
            for led in range(LEDS):
                i = 4 * (out * LEDS + led)
                r, g, b = px[i:i + 3] if i + 3 <= len(px) else (0, 0, 0)
                dots += f"\x1b[38;2;{r};{g};{b}m●\x1b[0m "
            rows.append(f"  out {out}  {dots}")
        if sys.stdout.isatty():
            up = f"\x1b[{OUTPUTS + 1}A" if self.drawn else ""
            print(up + "\n".join(rows) + f"\n  frame {frame.frame_number}\x1b[K", flush=True)
            self.drawn = True
        else:                                    # not a terminal: one line per frame
            print(f"frame {frame.frame_number}: first LED {tuple(px[:3])}", flush=True)
        return super().publish_pixel_frame(frame)


def main():
    address = local_ipv4()[0]
    psk = read_psk("psk.hex")
    emu = DeviceEmulator(Leds(Geometry(strips=OUTPUTS, leds=LEDS, bpp=3, max_payload=16448)),
                         device_id_from_instance(INSTANCE), psk,
                         bind=address, port=7700, source_check=False)
    psk[:] = bytes(32)                           # the device keeps only a key derived from it
    with emu:
        print(f"A pretend device is listening on {address}, port 7700. Ctrl+C stops it.\n",
              flush=True)
        try:
            threading.Event().wait()
        except KeyboardInterrupt:
            pass


if __name__ == "__main__":
    main()
