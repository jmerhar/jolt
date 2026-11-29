"""Builds the watch on every configured device and runs them side by side.

Each device gets its own :class:`~jolt.watchdog.Watchdog`, its plug from its adapter, and its own
heartbeat when it names a push monitor. Messages go to the Apprise URLs in ``notify_urls_file``,
titled with the device's name. While every watch is running, a file (``ALIVE_FILE``) is touched
every few seconds; the container's health check reads its age.
"""

from __future__ import annotations

import asyncio
import contextlib
import logging
import time
from collections.abc import Awaitable, Callable
from dataclasses import dataclass, field
from pathlib import Path

import httpx2
from jigkit.heartbeat import Heartbeat
from jigkit.notify import AppriseSender, Sender

from jolt.config import Config, DeviceConfig, Timings, plug_params, read_secret
from jolt.ping import PingError, answers
from jolt.plugs import ADAPTERS, Plug
from jolt.watchdog import CycleLock, ProbeError, Watchdog

logger = logging.getLogger(__name__)

#: Seconds between heartbeat calls at most.
HEARTBEAT_SECONDS = 60.0
#: Seconds between touches of the alive file, and how long a watch may go without showing it is
#: working, or without being able to ping its device, before it counts as unhealthy. A power
#: cycle shows it is working while the device boots, so only switching the plug holds it longer
#: than a round.
ALIVE_EVERY = 15.0
STUCK_AFTER = 300.0


def _no_beat() -> None:
    """The heartbeat of a device that names no push monitor."""


def notify_urls(config: Config) -> list[str]:
    """The Apprise URLs messages go to, one per line of ``notify_urls_file``; none without it."""
    if config.notify_urls_file is None:
        return []
    lines = read_secret(config.notify_urls_file).splitlines()
    return [line.strip() for line in lines if line.strip() and not line.strip().startswith("#")]


def build_plug(device: DeviceConfig) -> Plug:
    """A device's plug, from its adapter."""
    adapter = ADAPTERS[device.plug["kind"]]
    return adapter.build(adapter.params.model_validate(plug_params(device)))


def messenger(name: str, urls: list[str], sender: Sender) -> Callable[[str], Awaitable[None]]:
    """Sends a device's messages, titled with its name, and logs each."""

    async def send(body: str) -> None:
        logger.info("%s: %s", name, body)
        if not urls:
            return
        try:
            delivered = await sender.send(urls, f"jolt: {name}", body)
        except Exception as error:
            logger.warning(
                "%s: the message was not delivered: %s", name, str(error) or type(error).__name__
            )
            return
        if not delivered:
            logger.warning("%s: the message was not delivered", name)

    return send


@dataclass
class App:
    """Every device's watch, and what keeps them company: heartbeats and the alive file."""

    watchdogs: list[Watchdog]
    heartbeats: list[Heartbeat] = field(default_factory=list)
    alive_file: Path | None = None

    def all_alive(self) -> bool:
        """Whether every watch is working."""
        return all(dog.healthy(STUCK_AFTER) for dog in self.watchdogs)

    async def keep_alive(self) -> None:
        """Touch the alive file while every watch is working. A file that cannot be written is
        logged once; the watches carry on, and the health check reports it."""
        failing = False
        while True:
            if self.alive_file is not None and self.all_alive():
                try:
                    self.alive_file.touch()
                    failing = False
                except OSError as error:
                    if not failing:
                        logger.error(
                            "cannot write %s: %s", self.alive_file, error.strerror or error
                        )
                    failing = True
            await asyncio.sleep(ALIVE_EVERY)

    async def run(self) -> None:
        """Run every watch, heartbeat and the alive file until cancelled."""
        async with asyncio.TaskGroup() as group:
            for dog in self.watchdogs:
                group.create_task(dog.run())
            for heartbeat in self.heartbeats:
                group.create_task(heartbeat.run())
            group.create_task(self.keep_alive())


def build(
    config: Config,
    client: httpx2.AsyncClient,
    *,
    sender: Sender | None = None,
    alive_file: Path | None = None,
    lock_dir: Path | None = None,
) -> App:
    """The app the configuration describes, with each device's plug built and secrets read."""
    sender = sender or AppriseSender()
    urls = notify_urls(config)
    watchdogs, heartbeats = [], []
    for device in config.devices:
        timings = config.timings(device)
        beat: Callable[[], None] = _no_beat
        if device.heartbeat_url_file is not None:
            heartbeat = Heartbeat(
                client, read_secret(device.heartbeat_url_file), interval_seconds=HEARTBEAT_SECONDS
            )
            heartbeats.append(heartbeat)
            beat = heartbeat.beat
        host = device.host

        async def probe(host: str = host, timeout: float = timings.ping_timeout_seconds) -> bool:
            try:
                return await answers(host, timeout)
            except PingError as error:
                raise ProbeError(str(error)) from error

        watchdogs.append(
            Watchdog(
                device.name,
                timings,
                probe,
                build_plug(device),
                messenger(device.name, urls, sender),
                beat=beat,
                dry_run=config.dry_run_for(device),
                lock=CycleLock(lock_dir / lock_name(device.name)) if lock_dir is not None else None,
            )
        )
    return App(watchdogs, heartbeats, alive_file)


def _value(value: object) -> str:
    """A setting as the log shows it: numbers without a needless ``.0``, lists by their items."""
    if isinstance(value, list):
        return "[" + ", ".join(_value(item) for item in value) + "]"
    if isinstance(value, float):
        return f"{value:g}"
    return str(value)


def describe(config: Config, device: DeviceConfig) -> str:
    """One line saying what jolt does for a device: the address it pings, the plug it switches
    (every setting but the files holding secrets) and the timings that differ from jolt's
    defaults, so the log shows which plug each device was given."""
    kind = device.plug["kind"]
    params = ADAPTERS[kind].params.model_validate(plug_params(device)).model_dump()
    plug = " ".join(
        f"{key}={_value(value)}" for key, value in params.items() if not key.endswith("_file")
    )
    timings = config.timings(device)
    own = [
        f"{key}={_value(value)}"
        for key, value in timings.model_dump().items()
        if value != getattr(Timings(), key)
    ]
    after = f"after {_value(timings.down_after_seconds)} s without an answer"
    if config.dry_run_for(device):
        action = f"dry run: would power-cycle it through its {kind} plug ({plug}) {after}"
    else:
        action = f"power-cycles it through its {kind} plug ({plug}) {after}"
    line = f"watching {device.name} at {device.host}; {action}"
    return line + (f"; timings: {', '.join(own)}" if own else "")


def lock_name(device: str) -> str:
    """The cycle lock's file name for a device: its name with anything but letters, digits, dots
    and dashes turned into dashes."""
    return "jolt-cycling-" + "".join(c if c.isalnum() or c in ".-" else "-" for c in device)


def alive(path: Path, max_age: float = 4 * ALIVE_EVERY) -> bool:
    """Whether the alive file was touched recently, for the container's health check."""
    with contextlib.suppress(OSError):
        return time.time() - path.stat().st_mtime < max_age
    return False
