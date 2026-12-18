# Copyright (c) 2025-2026 BlackShield LDA
# SPDX-License-Identifier: Apache-2.0
"""Drive sled_device as the tutorial does and check what it reported.

usage: python check.py <sled_device> <store> <psk-file> <python-client/client.py>

1. Starts `sled_device run -same-host <address> 7700 <store>` on this host's first
   non-loopback address and announces it with advertise.py.
2. discover.py must list it.
3. pyshieldnet connects, checks DEVICE_INFO and the device's own mode (2), sees a
   frame dropped outside PIXEL mode, switches to PIXEL, pushes eight frames of known
   colours and reads STATUS back.
4. The Python tutorial's client streams to it for 3 seconds and must put it back in
   mode 2.
5. The device is stopped, and the lines it printed are checked.
"""
import os
import re
import signal
import subprocess
import sys
import threading
import time

from pyshieldnet.client import Context, device_id_from_instance
from pyshieldnet.device import local_ipv4

HERE = os.path.dirname(os.path.abspath(__file__))
PORT = 7700
COLOURS = [bytes([255, 0, 0]), bytes([0, 255, 0]), bytes([0, 0, 255]), bytes([255, 128, 0]),
           bytes([0, 255, 255]), bytes([255, 0, 255]), bytes([255, 255, 255]), bytes([0, 0, 0])]
PIXELS = 60


def fail(msg):
    print(f"FAIL: {msg}", file=sys.stderr)
    sys.exit(1)


def drive(ip, instance, psk_file):
    """3. The device seen from a client, call by call."""
    psk = bytearray.fromhex(open(psk_file).read().strip())
    with Context() as ctx:
        dev = ctx.connect(ip, PORT, device_id_from_instance(instance), psk, same_host=True)
        psk[:] = bytes(len(psk))
        info = dev.get_device_info()
        if (info.strips, info.leds, info.bpp, info.has_pixel, info.has_pts) != (2, 30, 3, True, False):
            fail(f"unexpected DEVICE_INFO {info}")
        if not dev.has_capability("x-pattern"):
            fail("x-pattern not advertised")
        if dev.get_mode() != (2, True):
            fail(f"the device should start in its own mode 2: {dev.get_mode()}")
        dev.push_frame(0, bytes(4 * PIXELS))           # outside PIXEL mode: dropped
        dev.ping()
        st = dev.get_status()
        if (st.frame_count, st.pixel_frames_dropped) != (0, 1):
            fail(f"a frame outside PIXEL mode was not dropped: {st}")
        dev.set_mode(1)
        dev.set_brightness(255)
        for n, c in enumerate(COLOURS, start=1):
            while dev.frame_busy():
                time.sleep(0.002)
            if not dev.push_frame(n, (c + b"\0") * PIXELS):
                fail("frame slot busy right after frame_busy() said free")
        while dev.frame_busy():
            time.sleep(0.002)
        dev.ping()
        st = dev.get_status()
        if (st.frame_count, st.mode, st.brightness) != (len(COLOURS), 1, 255):
            fail(f"unexpected STATUS {st}")
        dev.set_mode(2)
        dev.close()
    print(f"pyshieldnet: DEVICE_INFO, mode 2, a dropped frame, {len(COLOURS)} frames, STATUS: ok")


def main(device, store, psk_file, client):
    ip = local_ipv4()[0]
    lines = []
    dev_proc = subprocess.Popen([device, "run", "-same-host", ip, str(PORT), store],
                                stdout=subprocess.PIPE, text=True)
    reader = threading.Thread(target=lambda: lines.extend(dev_proc.stdout), daemon=True)
    adv = None
    try:
        # 1. The first two lines: where it listens and what to announce.
        first = [dev_proc.stdout.readline() for _ in range(2)]
        print("".join(first), end="")
        m = re.match(r"advertise: (\S+)\.(_sled_l1\._udp) port (\d+) txt type=LedMatrix caps=(\S+)",
                     first[1])
        if first[0] != f"listening on {ip}:{PORT}\n" or m is None or int(m.group(3)) != PORT:
            fail(f"unexpected start-up output: {first}")
        instance, caps = m.group(1), m.group(4)
        reader.start()
        adv = subprocess.Popen([sys.executable, os.path.join(HERE, "advertise.py"), ip, str(PORT),
                                instance, caps])

        # 2. discovery
        out = subprocess.run([sys.executable, os.path.join(HERE, "discover.py")],
                             capture_output=True, text=True, timeout=30)
        print(out.stdout, end="")
        want = f"Stage left  {ip}:{PORT}  _sled_l1._udp  {instance}  caps=pixel,x-pattern"
        if want not in out.stdout.splitlines():
            fail(f"discover.py did not list the device:\n{out.stdout}{out.stderr}")

        drive(ip, instance, psk_file)

        # 4. the Python tutorial's client
        out = subprocess.run([sys.executable, client, "--psk-file", psk_file, "--address", ip,
                              "--port", str(PORT), "--instance", instance, "--same-host",
                              "--seconds", "3"], capture_output=True, text=True, timeout=60)
        print(out.stdout, end="")
        if out.returncode != 0 or "device mode 2" not in out.stdout \
                or "sent black, device left in mode 2" not in out.stdout:
            fail(f"client.py: {out.returncode}\n{out.stderr}")
    finally:
        if adv is not None:
            adv.terminate()
            adv.wait(timeout=10)
        dev_proc.send_signal(signal.SIGINT)
        dev_proc.wait(timeout=10)
        reader.join(timeout=5)

    # 5. what the device printed
    out = "".join(lines)
    frames = re.findall(r"^frame (\d+): (\d+) px, first #([0-9a-f]{6}), mean #([0-9a-f]{6})", out, re.M)
    want = [(str(n), str(PIXELS), c.hex(), c.hex()) for n, c in enumerate(COLOURS, start=1)]
    if frames[:len(want)] != want:
        fail(f"device reported frames {frames[:len(want)]}, want {want}")
    if len(frames) < len(want) + 60 or frames[-1][2:] != ("000000", "000000"):
        fail(f"the client's frames are missing or the last is not black: {frames[-3:]}")
    for needed in ("session started", "mode 1", "brightness 255", "brightness 128", "mode 2",
                   "session ended", "stopping"):
        if not re.search(rf"^{needed}$", out, re.M):
            fail(f"device did not print '{needed}'")
    if dev_proc.returncode != 0:
        fail(f"sled_device exited with {dev_proc.returncode}")
    print(f"sled_device printed {len(frames)} frames, the last one black; it stopped cleanly")
    print("OK")


if __name__ == "__main__":
    main(*sys.argv[1:5])
