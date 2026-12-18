# Copyright (c) 2025-2026 BlackShield LDA
# SPDX-License-Identifier: Apache-2.0
"""List the ShieldNet devices on this network segment, of every family."""
from pyshieldnet.client import Context

with Context() as ctx:
    for f in ctx.discover(3000):        # every _sled_<family>._udp
        print(f"{f.label}  {f.addr}:{f.port}  {f.service}  {f.instance}  caps={f.caps}")
