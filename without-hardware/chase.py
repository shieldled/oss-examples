# SPDX-License-Identifier: Apache-2.0
"""The code under test: a chase, one lit LED that runs along every output."""
import time


def chase_frame(strips, leds, position, colour):
    """One frame with LED `position` of every output lit in `colour` (R, G, B)."""
    px = bytearray(strips * leds * 4)            # 4 bytes per pixel on the wire
    for strip in range(strips):
        i = (strip * leds + position % leds) * 4  # output after output
        px[i:i + 3] = bytes(colour)
    return bytes(px)


def run_chase(dev, colour, steps, fps=30):
    """Send `steps` chase frames at `fps`; return how many the client sent."""
    info = dev.get_device_info()
    if dev.get_mode()[0] != 1:
        dev.set_mode(1)
    sent = 0
    for step in range(steps):
        if dev.push_frame(step + 1, chase_frame(info.strips, info.leds, step, colour)):
            sent += 1
        time.sleep(1 / fps)
    return sent
