"""One ICMP echo, from an unprivileged socket.

An unprivileged ICMP socket needs no capability where ``net.ipv4.ping_group_range`` covers the
process, as Docker sets it in every container. Linux hands over the ICMP message and fills in the
echo request's identifier and checksum itself; macOS puts the IP header before the message and
sends the request as given, so the checksum is computed here and the header skipped.
"""

from __future__ import annotations

import asyncio
import socket
import struct
import time

PAYLOAD = b"jolt"


def echo_request(payload: bytes = PAYLOAD) -> bytes:
    """An ICMP echo request with a valid checksum."""
    header = struct.pack("!BBHHH", 8, 0, 0, 0, 1)
    data = header + payload + (b"\0" if len(payload) % 2 else b"")
    total = sum(struct.unpack(f"!{len(data) // 2}H", data))
    while total >> 16:
        total = (total & 0xFFFF) + (total >> 16)
    return struct.pack("!BBHHH", 8, 0, ~total & 0xFFFF, 0, 1) + payload


def ping(host: str, timeout: float) -> bool:
    """Whether ``host`` answers one echo request within ``timeout`` seconds. Other ICMP messages
    that arrive meanwhile are skipped; a socket that may not be opened counts as no answer."""
    try:
        with socket.socket(socket.AF_INET, socket.SOCK_DGRAM, socket.IPPROTO_ICMP) as sock:
            sock.settimeout(timeout)
            sock.sendto(echo_request(), (host, 0))
            deadline = time.monotonic() + timeout
            while True:
                sock.settimeout(max(0.01, deadline - time.monotonic()))
                data, _ = sock.recvfrom(1024)
                if data and data[0] >> 4 == 4:
                    data = data[(data[0] & 0x0F) * 4 :]
                if data and data[0] == 0:
                    return True
    except OSError:
        return False


async def answers(host: str, timeout: float) -> bool:
    """:func:`ping`, off the event loop."""
    return await asyncio.to_thread(ping, host, timeout)
