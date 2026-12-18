#!/usr/bin/env python3
"""Run a client against an emulated device, restart the device midway, then check the result.

usage: emulator.py PSK_FILE BRIGHTNESS -- CLIENT_COMMAND...

In CLIENT_COMMAND, {address}, {port} and {instance} are replaced by the emulator's.
Exits non-zero when the client did not stream, reconnect and clean up as it should.
"""
import subprocess
import sys
import threading
import time

from pyshieldnet.client import device_id_from_instance
from pyshieldnet.device import DeviceEmulator, DeviceHandler, Geometry, local_ipv4

INSTANCE = "3f9a1c2e-7b40-8d15-a6e2-24ec4a1b2c3d"   # a placeholder UUID
GEOMETRY = dict(strips=4, leds=64, bpp=4)
FPS = 30


class Recorder(DeviceHandler):
    """Remembers when each frame arrived, as well as what the base handler keeps."""

    def __init__(self):
        super().__init__(Geometry(**GEOMETRY))
        self.times = []

    def publish_pixel_frame(self, frame):
        self.times.append(time.monotonic())
        return super().publish_pixel_frame(frame)


def read_psk(path):
    with open(path, "rb") as f:
        text = bytearray(f.read())
    psk = bytearray(bytes.fromhex(text.decode()))
    text[:] = bytes(len(text))
    return psk


def wait_for(cond, timeout):
    end = time.monotonic() + timeout
    while not cond():
        if time.monotonic() > end:
            return False
        time.sleep(0.05)
    return True


def main():
    psk_file, brightness = sys.argv[1], int(sys.argv[2])
    command = sys.argv[sys.argv.index("--") + 1:]
    psk = read_psk(psk_file)
    device_id = device_id_from_instance(INSTANCE)
    addr = local_ipv4()[0]
    failures = []

    def check(ok, what):
        print(f"{'ok  ' if ok else 'FAIL'} {what}", flush=True)
        if not ok:
            failures.append(what)

    first = Recorder()
    emu = DeviceEmulator(first, device_id, psk, bind=addr, source_check=False)
    emu.start()
    port = emu.port
    print(f"emulated device at {addr}:{port}, instance {INSTANCE}", flush=True)
    args = [a.format(address=addr, port=port, instance=INSTANCE) for a in command]
    client = subprocess.Popen(args, stdout=subprocess.PIPE, stderr=subprocess.STDOUT, text=True)
    output = []

    def echo():
        for line in client.stdout:
            output.append(line)
            print(f"  client: {line}", end="", flush=True)
    reader = threading.Thread(target=echo)
    reader.start()

    try:
        check(wait_for(lambda: len(first.times) >= 3 * FPS, 15), "the device receives frames")
        t = first.times
        window = [x for x in t if t[FPS] <= x < t[FPS] + 2.0]
        check(0.8 * 2 * FPS <= len(window) <= 1.1 * 2 * FPS,
              f"a steady {FPS} fps ({len(window)} frames in 2 s)")
        check(first.mode == 1, "the device is in PIXEL mode")
        check(first.brightness == brightness, f"the brightness is {brightness}")
        px = first.frames[-1].pixels
        check(len(px) == GEOMETRY["strips"] * GEOMETRY["leds"] * 4 and any(px),
              "frames are whole and not black")

        print("restarting the emulated device: the session is lost", flush=True)
        emu.stop()
        second = Recorder()
        emu = DeviceEmulator(second, device_id, psk, bind=addr, port=port, source_check=False)
        emu.start()

        check(wait_for(lambda: client.poll() is not None, 90), "the client exits")
        reader.join(5)
        text = "".join(output)
        check(client.returncode == 0, f"the client exits with 0 ({client.returncode})")
        check("reconnected" in text, "the client reconnects")
        check(len(second.times) > FPS, f"the new session streams ({len(second.times)} frames)")
        check(second.brightness == brightness, "the brightness is set again after reconnecting")
        check(bool(second.frames) and not any(second.frames[-1].pixels), "the last frame is black")
        check(second.mode == 1, "the device is left in the mode it was in (1)")
    finally:
        if client.poll() is None:
            client.kill()
        emu.stop()
        psk[:] = bytes(32)

    if failures:
        sys.exit(f"{len(failures)} check(s) failed")
    print("all checks passed")


if __name__ == "__main__":
    main()
