# Copyright (c) 2025-2026 BlackShield LDA
# SPDX-License-Identifier: Apache-2.0
"""List the ShieldNet devices on this network segment, of every family."""
from pyshieldnet.client import Context


def printable(s):
    """s with anything but printable ASCII as '?': names come unauthenticated from the network."""
    return "".join(c if " " <= c <= "~" else "?" for c in str(s))


with Context() as ctx:
    for f in ctx.discover(3000):        # every _sled_<family>._udp
        print(f"{printable(f.label)}  {f.addr}:{f.port}  {printable(f.service)}  {printable(f.instance)}  "
              f"caps={printable(f.caps)}")
