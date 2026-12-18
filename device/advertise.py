# Copyright (c) 2025-2026 BlackShield LDA
# SPDX-License-Identifier: Apache-2.0
"""Announce a ShieldNet device over mDNS (DNS-SD), as application section 8 describes.

usage: python advertise.py <ipv4> <port> <instance> <caps> [<label> [<service>]]

Publishes <instance>.<service>.local (default service _sled_l1._udp) with SRV port
<port>, an A record for <ipv4> and the TXT keys type=LedMatrix, label and caps, until
Ctrl-C. Needs the zeroconf package (pip install zeroconf).
"""
import signal
import socket
import sys

from zeroconf import ServiceInfo, Zeroconf


def main(argv):
    if not 5 <= len(argv) <= 7:
        sys.exit(__doc__.strip().splitlines()[2])
    ip, port, instance, caps = argv[1], int(argv[2]), argv[3], argv[4]
    label = argv[5] if len(argv) > 5 else "Stage left"
    service = argv[6] if len(argv) > 6 else "_sled_l1._udp"
    info = ServiceInfo(
        f"{service}.local.",
        f"{instance}.{service}.local.",
        addresses=[socket.inet_aton(ip)],
        port=port,
        properties={"type": "LedMatrix", "label": label, "caps": caps},
        server=f"{instance}.local.",   # the host name: one label, as section 8 asks
    )
    zc = Zeroconf(interfaces=[ip])
    zc.register_service(info, strict=False)   # strict mode refuses the '_' in sled_l1
    print(f"announcing {instance}.{service} at {ip}:{port}", flush=True)
    signal.signal(signal.SIGTERM, lambda *_: sys.exit(0))
    try:
        signal.pause()
    except (KeyboardInterrupt, SystemExit):
        pass
    finally:
        zc.unregister_service(info)
        zc.close()


if __name__ == "__main__":
    main(sys.argv)
