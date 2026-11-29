"""The ``jolt`` command.

    jolt run               watch every configured device (the container's default)
    jolt status            ping every device and read its plug, once
    jolt cycle NAME        power-cycle one device now, and report whether it came back
    jolt healthcheck       exit 0 while every watch is running (the container's health check)

The configuration is read from ``JOLT_CONFIG`` (``/config/jolt.toml``), or ``--config``.
"""

from __future__ import annotations

import argparse
import asyncio
import logging
import os
import sys
from importlib.metadata import version
from pathlib import Path

import httpx2

from jolt import app
from jolt.config import ConfigError, load

logger = logging.getLogger("jolt")

DEFAULT_CONFIG = Path("/config/jolt.toml")
DEFAULT_ALIVE_FILE = Path("/tmp/jolt-alive")


def _parser() -> argparse.ArgumentParser:
    parser = argparse.ArgumentParser(prog="jolt", description=__doc__.split("\n\n")[0])
    parser.add_argument(
        "--config", type=Path, default=Path(os.environ.get("JOLT_CONFIG", DEFAULT_CONFIG))
    )
    parser.add_argument("--version", action="version", version=f"jolt {version('jolt')}")
    commands = parser.add_subparsers(dest="command")
    commands.add_parser("run", help="watch every configured device")
    commands.add_parser("status", help="ping every device and read its plug, once")
    cycle = commands.add_parser("cycle", help="power-cycle one device now")
    cycle.add_argument("name")
    commands.add_parser("healthcheck", help="exit 0 while every watch is running")
    return parser


def alive_file() -> Path:
    return Path(os.environ.get("JOLT_ALIVE_FILE", DEFAULT_ALIVE_FILE))


async def _run(config_path: Path) -> int:
    config = load(config_path)
    async with httpx2.AsyncClient() as client:
        application = app.build(config, client, alive_file=alive_file())
        for dog in application.watchdogs:
            mode = (
                "dry run: logs cycles, never switches the plug"
                if dog.dry_run
                else "power-cycles when silent"
            )
            logger.info(
                "watching %s, %s after %s",
                dog.name,
                mode,
                f"{dog.timings.down_after_seconds:g} s without an answer",
            )
        await application.run()
    return 0


async def _status(config_path: Path) -> int:
    config = load(config_path)
    async with httpx2.AsyncClient() as client:
        application = app.build(config, client)
        for dog in application.watchdogs:
            answering = "answering" if await dog.probe() else "not answering"
            plug = {True: "on", False: "off", None: "unreachable"}[await dog.plug.state()]
            print(f"{dog.name}: {answering}; plug {plug}{' (dry run)' if dog.dry_run else ''}")
    return 0


async def _cycle(config_path: Path, name: str) -> int:
    config = load(config_path)
    async with httpx2.AsyncClient() as client:
        application = app.build(config, client)
        dog = next((d for d in application.watchdogs if d.name == name), None)
        if dog is None:
            names = ", ".join(d.name for d in application.watchdogs)
            print(f"no device named {name!r}; configured: {names}", file=sys.stderr)
            return 2
        return 0 if await dog.cycle(f"Power cycle of {name} asked for by hand") else 1


def main(argv: list[str] | None = None) -> int:
    """Run a command; the exit status says whether it worked."""
    logging.basicConfig(
        level=os.environ.get("LOG_LEVEL", "INFO").upper(),
        format="%(asctime)s %(levelname)s %(message)s",
    )
    args = _parser().parse_args(argv)
    command = args.command or "run"
    if command == "healthcheck":
        return 0 if app.alive(alive_file()) else 1
    try:
        if command == "status":
            return asyncio.run(_status(args.config))
        if command == "cycle":
            return asyncio.run(_cycle(args.config, args.name))
        return asyncio.run(_run(args.config))
    except ConfigError as error:
        print(f"jolt: {error}", file=sys.stderr)
        return 2
    except KeyboardInterrupt:
        return 0
