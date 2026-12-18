# SPDX-License-Identifier: Apache-2.0
"""Test the chase against an emulated device: run with `pytest`."""
import secrets
import time
from contextlib import contextmanager

import pytest
from pyshieldnet.client import Context
from pyshieldnet.device import DeviceEmulator, DeviceHandler, Geometry, local_ipv4
from pyshieldnet.errors import EDevice

from chase import chase_frame, run_chase

GREEN = (0, 255, 0)


def wait_for(condition, timeout=2.0):
    """Frames arrive on the emulator's own thread: poll until `condition()` holds."""
    deadline = time.monotonic() + timeout
    while not condition():
        if time.monotonic() > deadline:
            raise AssertionError("timed out")
        time.sleep(0.01)


@contextmanager
def connect(handler):
    """Start an emulator for `handler` and connect to it."""
    address = local_ipv4()[0]
    device_id = secrets.token_bytes(8)
    psk = bytearray(secrets.token_bytes(32))     # a throwaway key for each test
    emu = DeviceEmulator(handler, device_id, psk, bind=address, source_check=False)
    with emu, Context() as ctx:
        with ctx.connect(address, emu.port, device_id, psk, same_host=True) as dev:
            psk[:] = bytes(32)
            yield dev


@pytest.fixture
def handler():
    return DeviceHandler(Geometry(strips=2, leds=8, bpp=3))


@pytest.fixture
def dev(handler):
    with connect(handler) as dev:
        yield dev


def test_device_describes_its_geometry(dev):
    info = dev.get_device_info()
    assert (info.strips, info.leds, info.bpp) == (2, 8, 3)
    assert info.has_pixel


def test_frames_reach_the_device(dev, handler):
    sent = run_chase(dev, GREEN, steps=10)
    wait_for(lambda: handler.frame_count == sent)
    numbers = [f.frame_number for f in handler.frames]
    assert numbers == sorted(numbers) and len(numbers) == sent


def test_each_output_lights_the_same_led(dev, handler):
    assert dev.push_frame(1, chase_frame(2, 8, 3, GREEN))
    wait_for(lambda: handler.frame_count == 1)
    px = handler.frames[-1].pixels
    assert len(px) == 2 * 8 * 4                  # 4 bytes per pixel, even for RGB
    lit = [i // 4 for i in range(0, len(px), 4) if px[i:i + 4] != bytes(4)]
    assert lit == [3, 8 + 3]                     # LED 3 of output 0, LED 3 of output 1
    assert px[12:16] == bytes([0, 255, 0, 0])    # R, G, B, W


def test_brightness_and_output(dev, handler):
    dev.set_brightness(64)
    dev.power_off()
    assert handler.brightness == 64
    assert handler.output_enabled is False
    status = dev.get_status()
    assert (status.brightness, status.output_enabled) == (64, False)


class NoModes(DeviceHandler):
    """A device that refuses every SET_MODE."""

    def set_mode(self, wire_mode):
        return 1


def test_a_refused_mode_raises():
    with connect(NoModes()) as dev:
        with pytest.raises(EDevice):
            dev.set_mode(1)
