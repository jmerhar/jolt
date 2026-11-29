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
        ("key", "k"),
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


async def test_the_alive_file_is_touched_only_while_every_watch_is_running(
    config, tmp_path, monkeypatch
):
    async with httpx2.AsyncClient() as client:
        built = app.build(config, client, sender=Sender(), alive_file=tmp_path / "alive")
    now = [1000.0]
    built.clock = lambda: now[0]
    for dog in built.watchdogs:
        dog.alive_at = 990.0
    assert built.all_alive()
    built.watchdogs[1].alive_at = 1000.0 - app.STUCK_AFTER
    assert not built.all_alive()

    sleeps = []

    async def sleep(seconds):
        sleeps.append(seconds)
        raise SystemExit

    monkeypatch.setattr(app.asyncio, "sleep", sleep)
    with pytest.raises(SystemExit):
        await built.keep_alive()
    assert not (tmp_path / "alive").exists() and sleeps == [app.ALIVE_EVERY]
    built.watchdogs[1].alive_at = 999.0
    with pytest.raises(SystemExit):
        await built.keep_alive()
    assert (tmp_path / "alive").exists()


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
