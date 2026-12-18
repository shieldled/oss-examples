# Copyright (c) 2025-2026 BlackShield LDA
# SPDX-License-Identifier: Apache-2.0
"""Run a moving rainbow along every output of a ShieldNet device for ten seconds.

usage: python rainbow.py ADDRESS
"""
import colorsys
import sys
import time

from pyshieldnet.client import Context, device_id_from_instance

from pskfile import read_psk

ADDRESS = sys.argv[1]
INSTANCE = "3f9a1c2e-7b40-8d15-a6e2-24ec4a1b2c3d"
SAME_HOST = True
FPS = 30              # frames per second


def rainbow(outputs, leds, shift):
    """One frame: a rainbow along each output, shifted by `shift` (0 to 1)."""
    frame = bytearray()
    for _ in range(outputs):
        for led in range(leds):
            r, g, b = colorsys.hsv_to_rgb((led / leds + shift) % 1, 1, 1)
            frame += bytes([int(r * 255), int(g * 255), int(b * 255), 0])
    return bytes(frame)


psk = read_psk("psk.hex")
with Context() as ctx:
    dev = ctx.connect(ADDRESS, 7700, device_id_from_instance(INSTANCE), psk,
                      same_host=SAME_HOST)
    psk[:] = bytes(32)
    with dev:
        info = dev.get_device_info()
        dev.set_mode(1)

        start = time.monotonic()
        for n in range(1, 10 * FPS + 1):
            # Shift the rainbow a little each frame: one turn in 4 s
            frame = rainbow(info.strips, info.leds, n / (4 * FPS))
            dev.push_frame(n, frame)  # skipped if the device is busy
            # Wait for the next tick
            time.sleep(max(0, start + n / FPS - time.monotonic()))

        off = bytes(info.strips * info.leds * 4)    # all zeros: black
        dev.push_frame(n + 1, off)
        time.sleep(0.5)
        shown = dev.get_status().frame_count
        print(f"Sent {n} frames. The device showed {shown}.")
