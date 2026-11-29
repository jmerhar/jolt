"""The watch on one device: ping it, and power-cycle its plug when it stays silent.

Every ``check_seconds`` the device is pinged. When no ping has been answered for
``down_after_seconds``, the plug is switched off for ``off_seconds`` and on again, and the device
gets ``boot_seconds`` to answer. A cycle that brings it back resets everything, however often that
happens. One that does not is tried again after each of ``retry_seconds`` in turn, then at the
last of them, and the third such failure in a row asks for a look.

A ping that cannot be sent at all (jolt may not open its socket, or its own network is down) says
nothing about the device, so it never counts towards a cycle; the watch reports itself unhealthy
instead. The plug is switched back on whatever happens during a cycle, including cancellation, at
start, and whenever it is found off outside a cycle. An adapter that raises is treated as a plug
that cannot be reached. Each cycle, and each plug found off, is announced. In a dry run the cycles
it would make are only logged, and the plug is never switched.
"""

from __future__ import annotations

import asyncio
import contextlib
import logging
import time
from collections.abc import Awaitable, Callable
from dataclasses import dataclass, field
from pathlib import Path

from jolt.config import Timings
from jolt.plugs import Plug

logger = logging.getLogger(__name__)

#: Attempts to switch a plug back on, and the seconds between them.
SWITCH_ON_ATTEMPTS = 3
SWITCH_ON_PAUSE = 2.0
#: Seconds a lock on a cycle outlasts its expected length, for a holder that died.
LOCK_SLACK = 60.0


class ProbeError(Exception):
    """The device could not be pinged at all; the message says why."""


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


async def to_the_end[T](awaitable: Awaitable[T]) -> T:
    """Await to completion even if the caller is cancelled meanwhile, then pass the cancellation
    on. Switching a plug back on must not be cut short by a shutdown."""
    task = asyncio.ensure_future(awaitable)
    cancelled = False
    while True:
        try:
            result = await asyncio.shield(task)
            break
        except asyncio.CancelledError:
            cancelled = True
            if task.done():
                result = task.result()
                break
    if cancelled:
        raise asyncio.CancelledError
    return result


class CycleLock:
    """A file saying a device is being power-cycled, until when.

    ``jolt cycle`` run beside ``jolt run`` (``docker compose exec`` into the same container)
    shares the file, so the running watch neither cycles the device nor switches its plug on
    meanwhile.
    """

    def __init__(self, path: Path, wall: Callable[[], float] = time.time) -> None:
        self.path = path
        self._wall = wall
        self._mine = False

    def take(self, seconds: float) -> None:
        with contextlib.suppress(OSError):
            self.path.write_text(f"{self._wall() + seconds}\n", encoding="utf-8")
            self._mine = True

    def release(self) -> None:
        if self._mine:
            with contextlib.suppress(OSError):
                self.path.unlink()
            self._mine = False

    def held_by_another(self) -> bool:
        """Whether someone else is cycling the device now."""
        if self._mine:
            return False
        try:
            until = float(self.path.read_text(encoding="utf-8"))
        except OSError, ValueError:
            return False
        return until > self._wall()


@dataclass
class Watchdog:
    """The decisions for one device; every effect is injected, so tests drive it with fakes."""

    name: str
    timings: Timings
    #: Whether the device answers a ping; raises :class:`ProbeError` when it cannot be pinged.
    probe: Callable[[], Awaitable[bool]]
    plug: Plug
    #: Sends a message about this device.
    notify: Callable[[str], Awaitable[None]]
    #: Called while the watch runs, the device can be pinged and the plug answers.
    beat: Callable[[], None] = lambda: None
    dry_run: bool = False
    lock: CycleLock | None = None
    clock: Callable[[], float] = time.monotonic
    sleep: Callable[[float], Awaitable[None]] = asyncio.sleep
    #: When the watch last showed it is working, for the health check.
    alive_at: float = 0.0
    #: Since when the device cannot be pinged at all, if it cannot.
    blind_since: float | None = None
    down_since: float | None = None
    failed_cycles: int = 0
    next_cycle_at: float = 0.0
    plug_ok_at: float | None = None
    plug_checked_at: float = float("-inf")
    started_at: float = 0.0
    would_have_cycled: bool = False
    #: Each cycle's outcome, "ok" or "failed", oldest first.
    cycles: list[str] = field(default_factory=list)

    # ------------------------------------------------------------------ the plug, safely

    async def _state(self) -> bool | None:
        try:
            state = await self.plug.state()
        except Exception as error:
            logger.warning(
                "%s: reading the plug failed: %s", self.name, str(error) or type(error).__name__
            )
            return None
        if state is not None:
            self.plug_ok_at = self.clock()
        return state

    async def _switch(self, on: bool) -> bool:
        try:
            return await self.plug.switch(on)
        except Exception as error:
            word = "on" if on else "off"
            logger.warning(
                "%s: switching the plug %s failed: %s",
                self.name,
                word,
                str(error) or type(error).__name__,
            )
            return False

    async def _switch_on(self, message: str | None) -> bool:
        for attempt in range(SWITCH_ON_ATTEMPTS):
            if await self._switch(True):
                if message:
                    await self.notify(message)
                return True
            if attempt < SWITCH_ON_ATTEMPTS - 1:
                await self.sleep(SWITCH_ON_PAUSE)
        return False

    # ------------------------------------------------------------------ the watch

    async def start(self) -> None:
        """Make sure the plug is on before watching."""
        self.started_at = self.alive_at = self.clock()
        if not self.dry_run and await self._state() is False:
            await self._switch_on(f"{self.name}'s plug was off when jolt started; switched it on.")

    def healthy(self, stuck_after: float) -> bool:
        """Whether the watch is working: rounds finish, and the device can be pinged."""
        now = self.clock()
        blind = self.blind_since is not None and now - self.blind_since >= stuck_after
        return now - self.alive_at < stuck_after and not blind

    async def round(self) -> None:
        """One ping, and the plug check when it is due."""
        now = self.clock()
        if self.lock is not None and self.lock.held_by_another():
            self.alive_at = self.clock()
            return
        try:
            answered = await self.probe()
        except ProbeError as error:
            if self.blind_since is None:
                logger.error(
                    "%s: cannot ping it: %s; this does not count as silence", self.name, error
                )
                self.blind_since = now
            answered = None
        else:
            if self.blind_since is not None:
                logger.info("%s: can ping it again", self.name)
                self.blind_since = None
        if answered:
            if self.failed_cycles:
                await self.notify(
                    f"{self.name} is answering again, after {self.failed_cycles} power cycle(s) "
                    "that did not bring it back."
                )
            self.down_since, self.failed_cycles, self.next_cycle_at = None, 0, 0.0
            self.would_have_cycled = False
        elif answered is False:
            self.down_since = self.down_since if self.down_since is not None else now
            silent = now - self.down_since >= self.timings.down_after_seconds
            if silent and now >= self.next_cycle_at:
                await self.cycle()
        await self._check_plug()
        self._beat_if_well(answered is not None)
        self.alive_at = self.clock()

    def _beat_if_well(self, pinged: bool) -> None:
        if pinged and self.plug_unreachable_for() < self.timings.plug_down_after_seconds:
            self.beat()

    async def cycle(self, reason: str | None = None) -> bool:
        """Power-cycle the device and wait for it to answer; whether it did. With a ``reason``
        it was asked for by hand, and a failure schedules no retry."""
        by_hand = reason is not None
        start = self.clock()
        if not by_hand and self.down_since is not None:
            down = f"{self.name} stopped answering {duration(start - self.down_since)} ago"
        else:
            down = reason or f"Power cycle of {self.name} asked for"
        if self.dry_run:
            if not self.would_have_cycled or by_hand:
                logger.warning("%s; dry run, so not power-cycling it", down)
                self.would_have_cycled = True
            return False
        logger.warning("%s; power-cycling it", down)
        t = self.timings
        if self.lock is not None:
            self.lock.take(t.off_seconds + t.boot_seconds + LOCK_SLACK)
        try:
            return await self._cycle(down, by_hand)
        finally:
            if self.lock is not None:
                self.lock.release()

    async def _cycle(self, down: str, by_hand: bool) -> bool:
        try:
            if not await self._switch(False):
                return await self._failed(
                    f"{down}, but its plug could not be switched off.", by_hand
                )
            await self.sleep(self.timings.off_seconds)
        finally:
            on = await to_the_end(self._switch_on(None))
        if not on:
            then = "jolt keeps trying" if not by_hand else "switch it on in the plug's app"
            return await self._failed(
                f"{down}. Its plug could not be switched back on, so it has no power; {then}.",
                by_hand,
            )
        powered = self.clock()
        while self.clock() - powered < self.timings.boot_seconds:
            await self.sleep(self.timings.boot_check_seconds)
            # A cycle can take minutes; it is still the watch working.
            self.alive_at = self.clock()
            await self._check_plug()
            self._beat_if_well(True)
            try:
                answered = await self.probe()
            except ProbeError:
                answered = False
            if answered:
                after = duration(self.clock() - powered)
                await self.notify(
                    f"{down}; power-cycled it, and it answered {after} after power came back."
                )
                self.cycles.append("ok")
                self.down_since, self.failed_cycles, self.next_cycle_at = None, 0, 0.0
                return True
        return await self._failed(
            f"{down}; power-cycled it, but it is not answering "
            f"{duration(self.timings.boot_seconds)} after power came back.",
            by_hand,
        )

    async def _failed(self, message: str, by_hand: bool) -> bool:
        self.cycles.append("failed")
        if by_hand:
            await self.notify(message)
            return False
        retry = self.timings.retry_seconds
        wait = retry[min(self.failed_cycles, len(retry) - 1)]
        self.failed_cycles += 1
        self.next_cycle_at = self.clock() + wait
        note = " It needs a look." if self.failed_cycles == 3 else ""
        await self.notify(f"{message} Next try in {duration(wait)}.{note}")
        return False

    async def _check_plug(self) -> None:
        now = self.clock()
        if now - self.plug_checked_at < self.timings.plug_check_seconds:
            return
        self.plug_checked_at = now
        if await self._state() is False and not self.dry_run:
            await self._switch_on(f"{self.name}'s plug was off; switched it on.")

    def plug_unreachable_for(self) -> float:
        """How long the plug has not answered, counted from the start when it never has."""
        since = self.plug_ok_at if self.plug_ok_at is not None else self.started_at
        return self.clock() - since

    async def run(self) -> None:
        """Watch for ever. Anything unexpected is logged, and the watch carries on."""
        while True:
            try:
                await self.start()
                break
            except Exception:
                logger.exception("%s: starting failed", self.name)
                await self.sleep(self.timings.check_seconds)
        while True:
            began = self.clock()
            try:
                await self.round()
            except Exception:
                logger.exception("%s: a round failed", self.name)
            await self.sleep(max(0.0, self.timings.check_seconds - (self.clock() - began)))
