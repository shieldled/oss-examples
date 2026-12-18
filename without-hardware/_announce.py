# SPDX-License-Identifier: Apache-2.0
"""For test.sh only: announce the emulator over mDNS the way the reference board does.

usage: python _announce.py ADDRESS   (needs `pip install zeroconf`)
"""
import socket
import sys
import threading

from zeroconf import ServiceInfo, Zeroconf

INSTANCE = "3f9a1c2e-7b40-8d15-a6e2-24ec4a1b2c3d"
info = ServiceInfo("_sled_s3._udp.local.", f"{INSTANCE}._sled_s3._udp.local.",
                   addresses=[socket.inet_aton(sys.argv[1])], port=7700,
                   properties={"type": "LedMatrix", "label": "Stage left", "caps": "pixel"},
                   server="shieldled-24ec4a1b2c3d.local.")
zc = Zeroconf(interfaces=[sys.argv[1]])
zc.register_service(info, strict=False)       # "sled_s3" has an underscore
print("announced", flush=True)
threading.Event().wait()
