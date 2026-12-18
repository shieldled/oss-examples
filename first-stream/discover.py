# SPDX-License-Identifier: Apache-2.0
"""List the ShieldLED devices that answer mDNS on this network segment.

usage: python discover.py [SECONDS]
"""
import sys

from pyshieldnet.client import Context


def main():
    seconds = float(sys.argv[1]) if len(sys.argv) > 1 else 3
    with Context() as ctx:
        found = ctx.discover(int(seconds * 1000))
    if not found:
        print("no devices found")
    for f in found:
        print(f"{f.label or '-'}  {f.addr}:{f.port}  instance {f.instance}  ({f.service})")


if __name__ == "__main__":
    main()
