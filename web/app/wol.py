"""Wake-on-LAN: a "magic packet" broadcast on the home network.

The PC's agent is off when the PC is off, so this box sends the packet itself.
It needs host networking (docker `network_mode: host`) to reach the home network.
"""

from __future__ import annotations

import socket

WOL_PORTS = (9, 7)  # 9 is the usual one; 7 for the odd network card that listens there


def magic_packet(mac: str) -> bytes:
    """6 x 0xFF, then the MAC address 16 times."""
    raw = bytes.fromhex(mac.replace(":", ""))
    if len(raw) != 6:
        raise ValueError("MAC must be 6 bytes")
    return b"\xff" * 6 + raw * 16


def send(mac: str, extra_broadcast: str | None = None) -> list[str]:
    """Send the packet a few times to each broadcast address. Returns the addresses it went to."""
    packet = magic_packet(mac)
    targets = ["255.255.255.255"] + ([extra_broadcast] if extra_broadcast else [])
    sent: list[str] = []
    errors: list[str] = []
    with socket.socket(socket.AF_INET, socket.SOCK_DGRAM) as s:
        s.setsockopt(socket.SOL_SOCKET, socket.SO_BROADCAST, 1)
        for addr in targets:
            ok = False
            for port in WOL_PORTS:
                for _ in range(3):  # UDP can drop; repeats are harmless
                    try:
                        s.sendto(packet, (addr, port))
                        ok = True
                    except OSError as e:
                        errors.append(f"{addr}:{port} {e.strerror or e}")
            if ok:
                sent.append(addr)
    if not sent:
        raise OSError("; ".join(dict.fromkeys(errors)) or "nothing sent")
    return sent
