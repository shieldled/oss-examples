#!/usr/bin/env python3
"""A ShieldNet client: find a device, stream a moving rainbow to it, put it back on exit."""
import argparse
import os
import signal
import stat
import sys
import time

from pyshieldnet.client import Context, device_id_from_instance
from pyshieldnet.errors import EAdmission, EIO, ESessionDead, SncError

PIXEL = 1           # the PIXEL mode: pixel frames drive the LEDs
DEFAULT_PORT = 7700  # the reference board's ShieldNet port


def parse_args():
    p = argparse.ArgumentParser(description=__doc__)
    p.add_argument("--psk-file", required=True, help="file holding the PSK, 64 hex digits")
    p.add_argument("--discover", action="store_true", help="list the devices found and exit")
    p.add_argument("--instance", help="the device's instance name (a UUID)")
    p.add_argument("--address", help="connect to this address instead of discovering")
    p.add_argument("--port", type=int, default=DEFAULT_PORT)
    p.add_argument("--same-host", action="store_true",
                   help="the device runs on this machine (an emulator)")
    p.add_argument("--fps", type=float, default=30.0)
    p.add_argument("--brightness", type=int, default=128, help="0 to 255")
    p.add_argument("--seconds", type=float, help="stop after this long (default: Ctrl-C)")
    args = p.parse_args()
    if not 0 <= args.brightness <= 255:
        p.error("--brightness must be 0 to 255")
    return args


# --8<-- [start:discover]
def printable(s):
    """s with anything but printable ASCII as '?': names come unauthenticated from the network."""
    return "".join(c if " " <= c <= "~" else "?" for c in str(s))


def discover(ctx):
    """Browse mDNS for 3 seconds; a device heard on two interfaces is listed once."""
    seen = {}
    for f in ctx.discover(3000):
        seen.setdefault((f.instance, f.addr, f.port), f)
    return list(seen.values())


def find_device(ctx, args):
    """Return (address, port, instance) of the device to drive."""
    if args.address:
        if not args.instance:
            sys.exit("--address needs --instance: the device ID comes from it")
        return args.address, args.port, args.instance
    found = discover(ctx)
    if args.instance:
        found = [f for f in found if f.instance.lower() == args.instance.lower()]
    if len(found) != 1:
        for f in found:
            print(f"  {printable(f.label or '?')}  {f.addr}:{f.port}  {printable(f.instance)}")
        sys.exit(f"{len(found)} devices found; pick one with --instance, "
                 "or use --address and --instance")
    f = found[0]
    print(f"found {printable(f.label or '?')} at {f.addr}:{f.port}")
    return f.addr, f.port, f.instance
# --8<-- [end:discover]


# --8<-- [start:psk]
def load_psk(path):
    """Read a 32-byte key written as 64 hex digits (spaces and line breaks allowed).

    The key goes into a bytearray, which the caller wipes; it is never printed.
    """
    fd = os.open(path, os.O_RDONLY)
    raw = bytearray(256)
    n = 0
    try:
        if stat.S_IMODE(os.fstat(fd).st_mode) & 0o077:
            print(f"warning: other users can read {path}; chmod 600 it", file=sys.stderr)
        with memoryview(raw) as view:
            while n < len(raw) and (k := os.readv(fd, [view[n:]])):
                n += k
    finally:
        os.close(fd)
    digits = bytearray(c for c in raw[:n] if c not in b" \t\r\n")
    psk = bytearray(32)
    try:
        if len(digits) != 64:
            raise ValueError
        for i in range(32):
            psk[i] = nibble(digits[2 * i]) << 4 | nibble(digits[2 * i + 1])
    except ValueError:
        wipe(psk)
        sys.exit(f"{path}: expected 64 hex digits")
    finally:
        wipe(raw)
        wipe(digits)
    return psk


def nibble(c):
    if 48 <= c <= 57:           # 0-9
        return c - 48
    c |= 0x20                   # lower case
    if 97 <= c <= 102:          # a-f
        return c - 87
    raise ValueError


def wipe(buf):
    buf[:] = bytes(len(buf))
# --8<-- [end:psk]


# --8<-- [start:info]
def read_info(dev):
    """Check that the device takes pixel frames and that a whole frame fits in one."""
    info = dev.get_device_info()          # cached from the handshake: no round trip
    if not info.has_pixel:
        sys.exit("the device does not take pixel frames")
    frame_len = info.strips * info.leds * 4   # always 4 bytes per LED: R, G, B, W
    max_len = dev.frame_max_len()
    print(f"{info.strips} outputs x {info.leds} LEDs, "
          f"{'RGBW' if info.bpp == 4 else 'RGB'}, frames up to {max_len} bytes")
    if frame_len > max_len:
        sys.exit(f"a whole frame is {frame_len} bytes; the device takes at most {max_len}")
    return info
# --8<-- [end:info]


# --8<-- [start:animation]
class Rainbow:
    """A colour wheel along each output, turning once every `period` seconds."""

    def __init__(self, outputs, leds, period=4.0):
        self.outputs, self.leds, self.period = outputs, leds, period
        wheel = bytearray()
        for i in range(leds):
            seg, x = divmod(i * 768 // leds, 256)
            r, g, b = [(255 - x, x, 0), (0, 255 - x, x), (x, 0, 255 - x)][seg]
            wheel += bytes((r, g, b, 0))      # W stays 0: colour only
        self.wheel = bytes(wheel)

    def frame(self, t):
        """The frame for `t` seconds after the start."""
        shift = int(t / self.period * self.leds) % self.leds * 4
        one = self.wheel[shift:] + self.wheel[:shift]
        return one * self.outputs

    def black(self):
        return bytes(self.outputs * self.leds * 4)
# --8<-- [end:animation]


# --8<-- [start:session]
class Session:
    """The device, the mode it was in before us, and what to set again after a reconnect."""

    def __init__(self, dev, brightness):
        self.dev = dev
        self.brightness = brightness
        self.prev_mode = None
        self.info = None
        self.anim = None

    def setup(self):
        """Read DEVICE_INFO, switch to PIXEL mode and set the brightness."""
        self.info = read_info(self.dev)
        self.anim = Rainbow(self.info.strips, self.info.leds)
        mode, output_on = self.dev.get_mode()
        if self.prev_mode is None:          # only the first time: after a
            self.prev_mode = mode           # reconnect the mode is ours
            print(f"device mode {mode}")
        if not output_on:
            print("warning: the device's output is off; nothing will show")
        if mode != PIXEL:
            self.dev.set_mode(PIXEL)
        self.dev.set_brightness(self.brightness)
# --8<-- [end:session]

    # --8<-- [start:reconnect]
    def reconnect(self, give_up_after=30.0):
        """Take control again after the session ended, then set everything up again."""
        end = time.monotonic() + give_up_after
        while True:
            try:
                self.dev.reconnect()
                self.setup()
                print("reconnected")
                return
            except (EAdmission, EIO, ESessionDead):
                if time.monotonic() > end:
                    raise
                time.sleep(1.0)
    # --8<-- [end:reconnect]

    # --8<-- [start:finish]
    def finish(self, frame_no):
        """Blank the LEDs and give the device back in the mode we found it in."""
        try:
            for _ in range(50):                 # the slot may hold a frame still
                if self.dev.push_frame(frame_no, self.anim.black()):
                    break
                time.sleep(0.01)
            for _ in range(50):                 # wait until it has left the slot
                if not self.dev.frame_busy():
                    break
                time.sleep(0.01)
            self.dev.ping()                     # answered: the black frame arrived
            if self.prev_mode is not None and self.prev_mode != PIXEL:
                self.dev.set_mode(self.prev_mode)
            print(f"sent black, device left in mode {self.prev_mode}")
        except SncError as e:
            print(f"warning: while stopping: {e}", file=sys.stderr)
    # --8<-- [end:finish]


# --8<-- [start:stream]
def stream(s, fps, seconds):
    """Push one frame per tick; when the device is busy, drop that frame."""
    period = 1.0 / fps
    start = next_tick = last_report = time.monotonic()
    frame_no = sent = busy = 0
    try:
        while seconds is None or time.monotonic() - start < seconds:
            now = time.monotonic()
            if now < next_tick:
                time.sleep(next_tick - now)
            next_tick += period
            if time.monotonic() > next_tick:    # fell behind: skip, never catch up
                next_tick = time.monotonic() + period
            try:
                px = s.anim.frame(time.monotonic() - start)
                if s.dev.push_frame(frame_no, px):
                    frame_no += 1
                    sent += 1
                else:
                    busy += 1                   # the newest frame comes next tick
            except ESessionDead:
                print("session lost; reconnecting")
                s.reconnect()
            if time.monotonic() - last_report >= 5.0:
                print(f"{sent} frames sent, {busy} dropped (device busy)")
                last_report = time.monotonic()
    finally:
        s.finish(frame_no)
        print(f"{sent} frames sent, {busy} dropped (device busy)")
# --8<-- [end:stream]


# --8<-- [start:main]
def main():
    args = parse_args()
    signal.signal(signal.SIGTERM, lambda *_: sys.exit(0))   # stop cleanly on kill
    with Context() as ctx:
        if args.discover:
            for f in discover(ctx):
                print(f"{printable(f.label or '?')}  {f.addr}:{f.port}  {printable(f.instance)}")
            return
        addr, port, instance = find_device(ctx, args)
        device_id = device_id_from_instance(instance)
        psk = load_psk(args.psk_file)
        try:
            dev = ctx.connect(addr, port, device_id, psk, same_host=args.same_host)
        except SncError as e:
            sys.exit(f"cannot connect to {addr}:{port}: {e}")
        finally:
            wipe(psk)                           # connect() no longer needs it
        with dev:
            s = Session(dev, args.brightness)
            s.setup()
            try:
                stream(s, args.fps, args.seconds)
            except KeyboardInterrupt:
                pass                            # finish() has already run


if __name__ == "__main__":
    main()
# --8<-- [end:main]
