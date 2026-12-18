# Copyright (c) 2025-2026 BlackShield LDA
# SPDX-License-Identifier: Apache-2.0
"""Turn every LED of a ShieldNet device red.

usage: python light.py ADDRESS
"""
import sys
import time

from pyshieldnet.client import Context, device_id_from_instance

from pskfile import read_psk

# The device: its IP address, and its name on the network
ADDRESS = sys.argv[1]
INSTANCE = "3f9a1c2e-7b40-8d15-a6e2-24ec4a1b2c3d"
SAME_HOST = True      # True while the device runs on this computer

psk = read_psk("psk.hex")             # the key you share with it
with Context() as ctx:
    dev = ctx.connect(ADDRESS, 7700, device_id_from_instance(INSTANCE), psk,
                      same_host=SAME_HOST)
    psk[:] = bytes(32)                # connected: forget the key
    with dev:
        info = dev.get_device_info()
        print(f"Connected: {info.strips} outputs of {info.leds} LEDs")

        dev.set_mode(1)               # PIXEL mode: frames drive the LEDs
        red = bytes([255, 0, 0, 0])   # one LED: red, green, blue, white
        dev.push_frame(1, red * (info.strips * info.leds))
        time.sleep(0.5)               # give the frame time to arrive
