"""Assembling the watches from the configuration, and running them side by side."""

from __future__ import annotations

import os
import textwrap
import time

import httpx2
import pytest
import tinytuya

from jolt import app
from jolt.config import load

from .test_tuya import FakeDevice


class Sender:
    def __init__(self, accept=True):
        self.accept = accept
        self.sent: list[tuple[list[str], str, str]] = []

    async def send(self, urls, title, body):
        self.sent.append((urls, title, body))
        return self.accept


@pytest.fixture
def config(tmp_path, monkeypatch):
    monkeypatch.setattr(tinytuya, "OutletDevice", FakeDevice)
    for name, value in (
        ("key", "0123456789abcdef"),
        ("urls", "# alerts\nntfy://ntfy.example/topic\n\n tgram://bot/chat \n"),
        ("beat", "https://monitor.example/api/push/x"),
    ):
        (tmp_path / name).write_text(value)
    path = tmp_path / "jolt.toml"
    path.write_text(
        textwrap.dedent(
            f"""
            notify_urls_file = "{tmp_path / "urls"}"
            dry_run = true

            [[devices]]
            name = "Router"
            host = "192.0.2.10"
            heartbeat_url_file = "{tmp_path / "beat"}"
            dry_run = false
            [devices.plug]
            kind = "tuya"
            device_id = "a"
            address = "192.0.2.20"
            local_key_file = "{tmp_path / "key"}"

            [[devices]]
            name = "Modem"
            host = "192.0.2.11"
            [devices.plug]
            kind = "tuya"
            device_id = "b"
            address = "192.0.2.21"
            local_key_file = "{tmp_path / "key"}"
            [devices.timings]
            ping_timeout_seconds = 4
            """
        )
    )
    return load(path)


async def test_each_device_gets_its_watch_plug_and_heartbeat(config, monkeypatch):
    pinged = []

    async def answers(host, timeout):
        pinged.append((host, timeout))
        return True

    monkeypatch.setattr(app, "answers", answers)
    async with httpx2.AsyncClient() as client:
        built = app.build(config, client, sender=Sender())
    router, modem = built.watchdogs
    assert (router.name, router.dry_run, modem.name, modem.dry_run) == (
        "Router",
        False,
        "Modem",
        True,
    )
    assert len(built.heartbeats) == 1 and built.heartbeats[0].host == "monitor.example"
    assert router.beat == built.heartbeats[0].beat and modem.beat is app._no_beat
    modem.beat()
    assert await router.probe() and await modem.probe()
    assert pinged == [("192.0.2.10", 2), ("192.0.2.11", 4)]
    assert router.plug._device.args[0] == "a" and modem.plug._device.args[0] == "b"


async def test_messages_are_titled_with_the_device_and_logged(config, caplog):
    caplog.set_level("INFO")
    sender = Sender()
    async with httpx2.AsyncClient() as client:
        router = app.build(config, client, sender=sender).watchdogs[0]
    await router.notify("hello")
    assert sender.sent == [
        (["ntfy://ntfy.example/topic", "tgram://bot/chat"], "jolt: Router", "hello")
    ]
    assert "Router: hello" in caplog.text
    sender.accept = False
    await router.notify("again")
    assert "Router: the message was not delivered" in caplog.text


async def test_without_notify_urls_messages_are_only_logged(config, caplog):
    caplog.set_level("INFO")
    config.notify_urls_file = None
    sender = Sender()
    async with httpx2.AsyncClient() as client:
        router = app.build(config, client, sender=sender).watchdogs[0]
    await router.notify("hello")
    assert sender.sent == [] and "Router: hello" in caplog.text


async def test_the_alive_file_is_touched_only_while_every_watch_is_working(
    config, tmp_path, monkeypatch, caplog
):
    async with httpx2.AsyncClient() as client:
        built = app.build(config, client, sender=Sender(), alive_file=tmp_path / "alive")
    for dog in built.watchdogs:
        dog.clock = lambda: 1000.0
        dog.alive_at = 990.0
    assert built.all_alive()
    built.watchdogs[1].alive_at = 1000.0 - app.STUCK_AFTER
    assert not built.all_alive()
    built.watchdogs[1].alive_at = 999.0
    # A watch that cannot ping its device is not working either, once that has lasted.
    built.watchdogs[0].blind_since = 1000.0 - app.STUCK_AFTER
    assert not built.all_alive()
    built.watchdogs[0].blind_since = 999.0
    assert built.all_alive()
    built.watchdogs[1].alive_at = 1000.0 - app.STUCK_AFTER

    rounds = []

    async def sleep(seconds):
        rounds.append(seconds)
        if len(rounds) == 1:
            built.watchdogs[1].alive_at = 999.0
        elif len(rounds) == 2:
            built.alive_file = tmp_path / "missing" / "alive"
        elif len(rounds) == 4:
            raise SystemExit

    monkeypatch.setattr(app.asyncio, "sleep", sleep)
    with pytest.raises(SystemExit):
        await built.keep_alive()
    # Not touched while a watch was stuck, then touched; an unwritable file is logged once.
    assert (tmp_path / "alive").exists() and rounds == [app.ALIVE_EVERY] * 4
    assert caplog.text.count("cannot write") == 1


async def test_a_failing_notification_service_is_logged_not_raised(config, caplog):
    class Broken:
        async def send(self, urls, title, body):
            raise RuntimeError("apprise blew up")

    async with httpx2.AsyncClient() as client:
        router = app.build(config, client, sender=Broken()).watchdogs[0]
    await router.notify("hello")
    assert "Router: the message was not delivered: apprise blew up" in caplog.text


async def test_a_ping_that_cannot_be_sent_is_reported_as_such(config, monkeypatch):
    from jolt.ping import PingError
    from jolt.watchdog import ProbeError

    async def answers(host, timeout):
        raise PingError("cannot open an ICMP socket: Permission denied")

    monkeypatch.setattr(app, "answers", answers)
    async with httpx2.AsyncClient() as client:
        router = app.build(config, client, sender=Sender()).watchdogs[0]
    with pytest.raises(ProbeError, match="Permission denied"):
        await router.probe()


async def test_each_device_gets_a_cycle_lock_beside_the_alive_file(config, tmp_path):
    async with httpx2.AsyncClient() as client:
        built = app.build(config, client, sender=Sender(), lock_dir=tmp_path)
    assert [d.lock.path for d in built.watchdogs] == [
        tmp_path / "jolt-cycling-Router",
        tmp_path / "jolt-cycling-Modem",
    ]
    assert app.lock_name("Solar gateway/2") == "jolt-cycling-Solar-gateway-2"


def test_alive_reads_the_file_s_age(tmp_path):
    path = tmp_path / "alive"
    assert app.alive(path) is False
    path.touch()
    assert app.alive(path) is True
    old = time.time() - 4 * app.ALIVE_EVERY - 1
    os.utime(path, (old, old))
    assert app.alive(path) is False


async def test_run_runs_every_watch_heartbeat_and_the_alive_file_together():
    started = []

    class Stub:
        def __init__(self, name, fail=False):
            self.name, self.fail = name, fail

        async def run(self):
            started.append(self.name)
            if self.fail:
                raise RuntimeError(self.name)

    built = app.App([Stub("watch", fail=True)], [Stub("beat")])
    with pytest.raises(ExceptionGroup):
        await built.run()
    assert sorted(started) == ["beat", "watch"]


def test_each_device_is_described_with_the_plug_it_switches(config):
    router, modem = config.devices
    assert app.describe(config, router) == (
        "watching Router at 192.0.2.10; power-cycles it through its tuya plug "
        "(device_id=a address=192.0.2.20 version=3.3) after 90 s without an answer"
    )
    # Its own timings and the file's are listed; secrets' files never are.
    config.defaults.retry_seconds = [60.0, 120.5]
    line = app.describe(config, modem)
    assert line == (
        "watching Modem at 192.0.2.11; dry run: would power-cycle it through its tuya plug "
        "(device_id=b address=192.0.2.21 version=3.3) after 90 s without an answer; "
        "timings: ping_timeout_seconds=4, retry_seconds=[60, 120.5]"
    )
    assert "key" not in line
