"""One ICMP echo, from an unprivileged socket.

An unprivileged ICMP socket needs no capability where ``net.ipv4.ping_group_range`` covers the
process, as Docker sets it in every container. Linux hands over the ICMP message and fills in the
echo request's identifier and checksum itself; macOS puts the IP header before the message and
sends the request as given, so the checksum is computed here and the header skipped.

Only a reply that does not come in time means the device did not answer. Anything else that goes
wrong (the socket may not be opened, the address cannot be reached from here) says nothing about
the device, and is raised as :class:`PingError`.
"""

from __future__ import annotations

import asyncio
import socket
import struct
import time

PAYLOAD = b"jolt"


class PingError(Exception):
    """The ping could not be sent or received; the message says why."""


def echo_request(payload: bytes = PAYLOAD) -> bytes:
    """An ICMP echo request with a valid checksum."""
    header = struct.pack("!BBHHH", 8, 0, 0, 0, 1)
    data = header + payload + (b"\0" if len(payload) % 2 else b"")
    total = sum(struct.unpack(f"!{len(data) // 2}H", data))
    while total >> 16:
        total = (total & 0xFFFF) + (total >> 16)
    return struct.pack("!BBHHH", 8, 0, ~total & 0xFFFF, 0, 1) + payload


def ping(host: str, timeout: float) -> bool:
    """Whether ``host`` answers one echo request within ``timeout`` seconds. Other ICMP messages,
    and replies from other addresses, are skipped."""
    try:
        sock = socket.socket(socket.AF_INET, socket.SOCK_DGRAM, socket.IPPROTO_ICMP)
    except OSError as error:
        raise PingError(f"cannot open an ICMP socket: {error.strerror or error}") from error
    with sock:
        try:
            sock.settimeout(timeout)
            sock.sendto(echo_request(), (host, 0))
            deadline = time.monotonic() + timeout
            while True:
                sock.settimeout(max(0.01, deadline - time.monotonic()))
                data, address = sock.recvfrom(1024)
                if data and data[0] >> 4 == 4:
                    data = data[(data[0] & 0x0F) * 4 :]
                if data and data[0] == 0 and address[0] == host:
                    return True
        except TimeoutError:
            return False
        except OSError as error:
            raise PingError(f"cannot ping {host}: {error.strerror or error}") from error


async def answers(host: str, timeout: float) -> bool:
    """:func:`ping`, off the event loop."""
    return await asyncio.to_thread(ping, host, timeout)
