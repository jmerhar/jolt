"""Pinging, with a stand-in socket, so the tests need no network privileges of the machine."""

from __future__ import annotations

import pytest

from jolt import ping


class FakeSocket:
    """An unprivileged ICMP socket handing out canned packets, then timing out; ``refused`` makes
    opening it fail, as where ``net.ipv4.ping_group_range`` leaves the process out."""

    answers: list[bytes] = []
    source = "192.0.2.10"
    refused = False
    sent: list[tuple[bytes, tuple]] = []

    def __init__(self, *args):
        if FakeSocket.refused:
            raise PermissionError(13, "Permission denied")

    def __enter__(self):
        return self

    def __exit__(self, *args):
        return False

    def settimeout(self, t):
        pass

    def sendto(self, data, address):
        FakeSocket.sent.append((data, address))

    def recvfrom(self, size):
        if not FakeSocket.answers:
            raise TimeoutError("timed out")
        return FakeSocket.answers.pop(0), (FakeSocket.source, 0)


@pytest.fixture
def icmp(monkeypatch):
    FakeSocket.answers, FakeSocket.refused, FakeSocket.sent = [], False, []
    FakeSocket.source = "192.0.2.10"
    monkeypatch.setattr(ping.socket, "socket", FakeSocket)
    return FakeSocket


def test_echo_requests_carry_a_valid_checksum():
    # The last makes the 16-bit sum overflow, so its carry is folded back in.
    for payload in (b"jolt", b"odd", b"\xff" * 8):
        data = ping.echo_request(payload)
        padded = data + (b"\0" if len(data) % 2 else b"")
        total = sum(int.from_bytes(padded[i : i + 2], "big") for i in range(0, len(padded), 2))
        while total >> 16:
            total = (total & 0xFFFF) + (total >> 16)
        assert total == 0xFFFF and data.endswith(payload)


def test_an_echo_reply_is_an_answer(icmp):
    icmp.answers = [b"\x00\x00reply"]  # Linux hands over the ICMP message alone
    assert ping.ping("192.0.2.10", 1) is True
    assert icmp.sent == [(ping.echo_request(), ("192.0.2.10", 0))]


def test_other_messages_and_an_ip_header_are_skipped(icmp):
    # An unreachable, then an echo reply behind a 20-byte IPv4 header, as macOS gives it.
    icmp.answers = [b"\x03unreachable", b"\x45" + bytes(19) + b"\x00reply"]
    assert ping.ping("192.0.2.10", 1) is True


def test_no_answer_is_false(icmp):
    icmp.answers = [b"\x03unreachable"]
    assert ping.ping("192.0.2.10", 0.1) is False


def test_a_socket_that_may_not_be_opened_is_an_error_not_silence(icmp):
    icmp.refused = True
    with pytest.raises(ping.PingError, match="cannot open an ICMP socket: Permission denied"):
        ping.ping("192.0.2.10", 1)


def test_an_unreachable_network_is_an_error_not_silence(icmp, monkeypatch):
    def refuse(self, data, address):
        raise OSError(101, "Network is unreachable")

    monkeypatch.setattr(FakeSocket, "sendto", refuse)
    with pytest.raises(ping.PingError, match="cannot ping 192.0.2.10: Network is unreachable"):
        ping.ping("192.0.2.10", 1)


def test_a_reply_from_another_address_is_not_the_device_s(icmp):
    icmp.answers = [b"\x00\x00reply"]
    icmp.source = "192.0.2.99"
    assert ping.ping("192.0.2.10", 0.1) is False


async def test_answers_pings_off_the_event_loop(monkeypatch):
    calls = []
    monkeypatch.setattr(ping, "ping", lambda host, timeout: calls.append((host, timeout)) or True)
    assert await ping.answers("192.0.2.10", 1.5) is True and calls == [("192.0.2.10", 1.5)]
