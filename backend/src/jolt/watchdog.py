"""The watch on one device: ping it, and power-cycle its plug when it stays silent.

Every ``check_seconds`` the device is pinged. When no ping has been answered for
``down_after_seconds``, the plug is switched off for ``off_seconds`` and on again, and the device
gets ``boot_seconds`` to answer. A cycle that brings it back resets everything, however often that
happens. One that does not is tried again after each of ``retry_seconds`` in turn, then at the
last of them, and the third such failure in a row asks for a look.

The plug is switched back on whatever happens during a cycle, at start, and whenever it is found
off outside a cycle. Each cycle, and each plug found off, is announced. In a dry run the cycles it
would make are only logged, and the plug is never switched.
"""

from __future__ import annotations

import asyncio
import logging
import time
from collections.abc import Awaitable, Callable
from dataclasses import dataclass, field

from jolt.config import Timings
from jolt.plugs import Plug

logger = logging.getLogger(__name__)

#: Attempts to switch a plug back on, and the seconds between them.
SWITCH_ON_ATTEMPTS = 3
SWITCH_ON_PAUSE = 2.0


def duration(seconds: float) -> str:
    """A short human duration: 45 s, 3 min 10 s, 2 h 5 min."""
    seconds = round(seconds)
    if seconds < 60:
        return f"{seconds} s"
    if seconds < 3600:
        minutes, rest = divmod(seconds, 60)
        return f"{minutes} min" + (f" {rest} s" if rest else "")
    hours, rest = divmod(seconds // 60, 60)
    return f"{hours} h" + (f" {rest} min" if rest else "")


@dataclass
class Watchdog:
    """The decisions for one device; every effect is injected, so tests drive it with fakes."""

    name: str
    timings: Timings
    #: Whether the device answers a ping.
    probe: Callable[[], Awaitable[bool]]
    plug: Plug
    #: Sends a message about this device.
    notify: Callable[[str], Awaitable[None]]
    #: Called each round while the watch runs and the plug answers.
    beat: Callable[[], None] = lambda: None
    dry_run: bool = False
    clock: Callable[[], float] = time.monotonic
    sleep: Callable[[float], Awaitable[None]] = asyncio.sleep
    #: When the last round finished, for the health check.
    alive_at: float = 0.0
    down_since: float | None = None
    failed_cycles: int = 0
    next_cycle_at: float = 0.0
    plug_ok_at: float | None = None
    plug_checked_at: float = float("-inf")
    started_at: float = 0.0
    would_have_cycled: bool = False
    #: Each cycle's outcome, "ok" or "failed", oldest first.
    cycles: list[str] = field(default_factory=list)

    async def start(self) -> None:
        """Make sure the plug is on before watching."""
        self.started_at = self.alive_at = self.clock()
        if not self.dry_run and await self.plug.state() is False:
            await self._switch_on(f"{self.name}'s plug was off when jolt started; switched it on.")

    async def round(self) -> None:
        """One ping, and the plug check when it is due."""
        now = self.clock()
        if await self.probe():
            if self.failed_cycles:
                await self.notify(
                    f"{self.name} is answering again, after {self.failed_cycles} power cycle(s) "
                    "that did not bring it back."
                )
            self.down_since, self.failed_cycles, self.next_cycle_at = None, 0, 0.0
            self.would_have_cycled = False
        else:
            self.down_since = self.down_since if self.down_since is not None else now
            due = (
                now - self.down_since >= self.timings.down_after_seconds
                and now >= self.next_cycle_at
            )
            if due:
                await self.cycle()
        await self._check_plug()
        if self.plug_unreachable_for() < self.timings.plug_down_after_seconds:
            self.beat()
        self.alive_at = self.clock()

    async def cycle(self, reason: str | None = None) -> bool:
        """Power-cycle the device and wait for it to answer; whether it did."""
        start = self.clock()
        if self.down_since is not None:
            down = f"{self.name} stopped answering {duration(start - self.down_since)} ago"
        else:
            down = reason or f"Power cycle of {self.name} asked for"
        if self.dry_run:
            if not self.would_have_cycled:
                logger.warning("%s; dry run, so not power-cycling it", down)
                self.would_have_cycled = True
            return False
        logger.warning("%s; power-cycling it", down)
        try:
            if not await self.plug.switch(False):
                return await self._failed(f"{down}, but its plug could not be switched off.")
            await self.sleep(self.timings.off_seconds)
        finally:
            on = await self._switch_on(None)
        if not on:
            await self.notify(
                f"{down}. Its plug could not be switched back on, so it has no power; jolt keeps "
                "trying."
            )
            return await self._failed(None)
        powered = self.clock()
        while self.clock() - powered < self.timings.boot_seconds:
            await self.sleep(self.timings.boot_check_seconds)
            if await self.probe():
                after = duration(self.clock() - powered)
                await self.notify(
                    f"{down}; power-cycled it, and it answered {after} after power came back."
                )
                self.cycles.append("ok")
                self.down_since, self.failed_cycles, self.next_cycle_at = None, 0, 0.0
                return True
        return await self._failed(
            f"{down}; power-cycled it, but it is not answering "
            f"{duration(self.timings.boot_seconds)} after power came back."
        )

    async def _failed(self, message: str | None) -> bool:
        retry = self.timings.retry_seconds
        wait = retry[min(self.failed_cycles, len(retry) - 1)]
        self.failed_cycles += 1
        self.next_cycle_at = self.clock() + wait
        self.cycles.append("failed")
        if message:
            note = " It needs a look." if self.failed_cycles == 3 else ""
            await self.notify(f"{message} Next try in {duration(wait)}.{note}")
        return False

    async def _switch_on(self, message: str | None) -> bool:
        for attempt in range(SWITCH_ON_ATTEMPTS):
            if await self.plug.switch(True):
                if message:
                    await self.notify(message)
                return True
            if attempt < SWITCH_ON_ATTEMPTS - 1:
                await self.sleep(SWITCH_ON_PAUSE)
        return False

    async def _check_plug(self) -> None:
        now = self.clock()
        if now - self.plug_checked_at < self.timings.plug_check_seconds:
            return
        self.plug_checked_at = now
        state = await self.plug.state()
        if state is None:
            return
        self.plug_ok_at = now
        if state is False and not self.dry_run:
            await self._switch_on(f"{self.name}'s plug was off; switched it on.")

    def plug_unreachable_for(self) -> float:
        """How long the plug has not answered, counted from the start when it never has."""
        since = self.plug_ok_at if self.plug_ok_at is not None else self.started_at
        return self.clock() - since

    async def run(self) -> None:
        """Watch for ever. A round that fails unexpectedly is logged, and the watch carries on."""
        await self.start()
        while True:
            began = self.clock()
            try:
                await self.round()
            except Exception:
                logger.exception("%s: a round failed", self.name)
            await self.sleep(max(0.0, self.timings.check_seconds - (self.clock() - began)))
