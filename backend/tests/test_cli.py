"""The jolt command."""

from __future__ import annotations

import pytest

from jolt import app, cli

from .test_app import config  # noqa: F401 - the fixture


class Dog:
    def __init__(self, name, answering=True, plug=True, dry_run=False, cycles=True):
        self.name, self.dry_run = name, dry_run
        self._answering, self._cycles = answering, cycles
        self.timings = type("T", (), {"down_after_seconds": 90.0})()
        self.cycled_for: list[str] = []
        state = plug

        class Plug:
            async def state(self):
                return state

        self.plug = Plug()

    async def probe(self):
        return self._answering

    async def cycle(self, reason=None):
        self.cycled_for.append(reason)
        return self._cycles


class Built:
    def __init__(self, dogs):
        self.watchdogs = dogs
        self.ran = False

    async def run(self):
        self.ran = True


@pytest.fixture
def stub(config, monkeypatch, tmp_path):  # noqa: F811 - the fixture
    config_path = tmp_path / "jolt.toml"
    built = Built(
        [Dog("Router"), Dog("Modem", answering=False, plug=None, dry_run=True, cycles=False)]
    )
    monkeypatch.setattr(cli, "load", lambda path: config)
    monkeypatch.setattr(cli.app, "build", lambda *args, **kwargs: built)
    return config_path, built


def test_status_pings_every_device_and_reads_its_plug(stub, capsys):
    path, _ = stub
    assert cli.main(["--config", str(path), "status"]) == 0
    assert capsys.readouterr().out.splitlines() == [
        "Router: answering; plug on",
        "Modem: not answering; plug unreachable (dry run)",
    ]


def test_cycle_by_name_reports_whether_it_came_back(stub, capsys):
    path, built = stub
    assert cli.main(["--config", str(path), "cycle", "Router"]) == 0
    assert built.watchdogs[0].cycled_for == ["Power cycle of Router asked for by hand"]
    assert cli.main(["--config", str(path), "cycle", "Modem"]) == 1
    assert cli.main(["--config", str(path), "cycle", "Fridge"]) == 2
    assert "no device named 'Fridge'; configured: Router, Modem" in capsys.readouterr().err


def test_run_is_the_default_and_logs_each_watch(stub, caplog):
    caplog.set_level("INFO")
    path, built = stub
    assert cli.main(["--config", str(path)]) == 0
    assert built.ran
    assert "watching Router, power-cycles when silent after 90 s without an answer" in caplog.text
    assert "watching Modem, dry run: logs cycles, never switches the plug" in caplog.text


def test_a_configuration_error_is_reported(tmp_path, capsys):
    assert cli.main(["--config", str(tmp_path / "nowhere.toml"), "status"]) == 2
    assert capsys.readouterr().err.startswith("jolt: cannot read")


def test_an_interrupt_ends_quietly(stub, monkeypatch):
    path, built = stub

    async def interrupted():
        raise KeyboardInterrupt

    monkeypatch.setattr(built, "run", interrupted)
    assert cli.main(["--config", str(path), "run"]) == 0


def test_healthcheck_reads_the_alive_file(tmp_path, monkeypatch):
    monkeypatch.setenv("JOLT_ALIVE_FILE", str(tmp_path / "alive"))
    assert cli.main(["healthcheck"]) == 1
    (tmp_path / "alive").touch()
    assert cli.main(["healthcheck"]) == 0
    assert app.alive(tmp_path / "alive")


def test_version(capsys):
    with pytest.raises(SystemExit):
        cli.main(["--version"])
    assert capsys.readouterr().out.startswith("jolt ")


def test_a_dry_run_device_is_not_cycled_by_hand(stub, capsys):
    path, built = stub
    assert cli.main(["--config", str(path), "cycle", "Modem"]) == 1
    assert "Modem is in a dry run, so its plug was not switched" in capsys.readouterr().err
    assert built.watchdogs[1].cycled_for == []
    built.watchdogs[1].dry_run = False
    assert cli.main(["--config", str(path), "cycle", "Modem"]) == 1
    assert built.watchdogs[1].cycled_for == ["Power cycle of Modem asked for by hand"]


def test_status_says_when_a_device_cannot_be_pinged_or_the_plug_fails(stub, capsys):
    from jolt.watchdog import ProbeError

    path, built = stub

    async def blind():
        raise ProbeError("cannot open an ICMP socket: Permission denied")

    async def broken():
        raise OSError("socket closed")

    built.watchdogs[0].probe = blind
    built.watchdogs[0].plug.state = broken
    assert cli.main(["--config", str(path), "status"]) == 0
    assert capsys.readouterr().out.splitlines()[0] == (
        "Router: cannot ping it (cannot open an ICMP socket: Permission denied); plug unreachable"
    )


def test_an_unknown_log_level_falls_back_to_info(stub, monkeypatch, caplog):
    path, _ = stub
    monkeypatch.setenv("LOG_LEVEL", "chatty")
    assert cli.main(["--config", str(path), "status"]) == 0
    assert "unknown LOG_LEVEL 'CHATTY'; using INFO" in caplog.text


def test_the_http_client_never_logs_request_urls(stub, monkeypatch):
    import logging

    path, _ = stub
    monkeypatch.setenv("LOG_LEVEL", "DEBUG")
    root = logging.getLogger()
    monkeypatch.setattr(root, "level", logging.DEBUG)
    cli.main(["--config", str(path), "status"])
    for name in ("httpx2", "httpx", "httpcore"):
        assert not logging.getLogger(name).isEnabledFor(logging.INFO)


async def test_a_stop_signal_cancels_the_work_and_lets_it_finish():
    import asyncio
    import os
    import signal

    finished = []

    async def work():
        try:
            await asyncio.sleep(3600)
        finally:
            finished.append("plug switched back on")
        return 5

    async def stop_soon():
        await asyncio.sleep(0.01)
        os.kill(os.getpid(), signal.SIGTERM)

    asyncio.get_running_loop().call_soon(lambda: asyncio.ensure_future(stop_soon()))
    assert await cli.until_stopped(work(), stopped=9) == 9
    assert finished == ["plug switched back on"]

    async def quick():
        return 3

    assert await cli.until_stopped(quick(), stopped=9) == 3
    # The handlers are removed again afterwards.
    loop = asyncio.get_running_loop()
    assert not loop.remove_signal_handler(signal.SIGTERM)
