"""The watch on one device, against a fake clock, device and plug."""

from __future__ import annotations

import pytest

from jolt.config import Timings
from jolt.watchdog import Watchdog, duration


class Clock:
    def __init__(self) -> None:
        self.now = 1000.0

    def __call__(self) -> float:
        return self.now

    async def sleep(self, seconds: float) -> None:
        self.now += seconds


class Device:
    """Answers or not; ``boots_in`` makes it answer that long after power returns."""

    def __init__(self, clock: Clock) -> None:
        self.clock = clock
        self.up = True
        self.boots_in: float | None = 30.0
        self.powered_at: float | None = None

    async def probe(self) -> bool:
        booting = self.powered_at is not None and self.boots_in is not None
        if booting and self.clock() - self.powered_at >= self.boots_in:
            self.up, self.powered_at = True, None
        return self.up


class FakePlug:
    def __init__(self, device: Device) -> None:
        self.device = device
        self.on = True
        self.reachable = True
        self.refuse_off = False
        self.refuse_on = 0
        self.switches: list[bool] = []

    async def state(self) -> bool | None:
        return self.on if self.reachable else None

    async def switch(self, on: bool) -> bool:
        if (not on and self.refuse_off) or (on and self.refuse_on):
            self.refuse_on -= on
            return False
        self.switches.append(on)
        if self.on is False and on:
            self.device.powered_at = self.device.clock()
        self.on = on
        return True


class Rig:
    def __init__(self, **timings) -> None:
        self.clock = Clock()
        self.device = Device(self.clock)
        self.plug = FakePlug(self.device)
        self.messages: list[str] = []
        self.beats = 0

        async def notify(body: str) -> None:
            self.messages.append(body)

        def beat() -> None:
            self.beats += 1

        self.dog = Watchdog(
            "Router",
            Timings(**timings),
            self.device.probe,
            self.plug,
            notify,
            beat=beat,
            clock=self.clock,
            sleep=self.clock.sleep,
        )

    async def run_for(self, seconds: float) -> None:
        end = self.clock() + seconds
        while self.clock() < end:
            await self.dog.round()
            await self.clock.sleep(self.dog.timings.check_seconds)


@pytest.fixture
async def rig() -> Rig:
    rig = Rig()
    await rig.dog.start()
    return rig


async def test_a_silent_device_is_cycled_after_90_seconds_and_comes_back(rig):
    await rig.run_for(60)
    rig.device.up = False
    went_down = rig.clock()
    await rig.run_for(75)
    assert rig.plug.switches == []  # under 90 s: left alone, it may come back by itself
    await rig.run_for(30)
    assert rig.plug.switches == [False, True]
    await rig.run_for(15)
    assert rig.device.up and rig.clock() - went_down < 200
    assert rig.messages == [
        "Router stopped answering 1 min 30 s ago; power-cycled it, and it answered 30 s after "
        "power came back."
    ]
    assert rig.dog.cycles == ["ok"]


async def test_a_short_drop_that_recovers_by_itself_is_not_cycled(rig):
    rig.device.up = False
    await rig.run_for(60)
    rig.device.up = True
    await rig.run_for(60)
    rig.device.up = False
    await rig.run_for(60)
    assert rig.plug.switches == [] and rig.messages == []


async def test_every_successful_cycle_is_made_however_often(rig):
    for _ in range(10):
        rig.device.up = False
        await rig.run_for(300)
    assert rig.dog.cycles == ["ok"] * 10 and len(rig.messages) == 10


async def test_failed_cycles_back_off_and_ask_for_a_look_on_the_third(rig):
    rig.device.up, rig.device.boots_in = False, None
    await rig.run_for(3 * 3600)
    failures = [m for m in rig.messages if "not answering" in m]
    assert failures[0].endswith("Next try in 2 min.") and failures[1].endswith("Next try in 5 min.")
    assert failures[2].endswith("Next try in 15 min. It needs a look.")
    # Each try waits 90 s for the device, then 2, 5, 15, 30 min, then hourly: 6 in three hours.
    assert rig.dog.cycles == ["failed"] * 6
    rig.device.up = True
    await rig.run_for(5)
    assert (
        rig.messages[-1]
        == "Router is answering again, after 6 power cycle(s) that did not bring it back."
    )
    assert rig.plug.on


async def test_the_plug_ends_on_even_when_the_wait_is_interrupted(rig):
    rig.device.up = False
    rig.dog.down_since = rig.clock() - 100

    async def interrupted(_seconds):
        raise KeyboardInterrupt

    rig.dog.sleep = interrupted
    with pytest.raises(KeyboardInterrupt):
        await rig.dog.cycle()
    assert rig.plug.switches == [False, True] and rig.plug.on


async def test_a_plug_that_will_not_switch_is_reported(rig):
    rig.device.up, rig.plug.refuse_off = False, True
    await rig.run_for(120)
    assert rig.messages[0].endswith("but its plug could not be switched off. Next try in 2 min.")
    rig.plug.refuse_off, rig.plug.refuse_on = False, 3
    rig.dog.next_cycle_at = 0
    await rig.run_for(5)
    assert "could not be switched back on, so it has no power" in rig.messages[1]
    # The next plug check finds it off and switches it on.
    await rig.run_for(60)
    assert rig.plug.on and "Router's plug was off; switched it on." in rig.messages


async def test_a_plug_found_off_is_switched_on_at_start_and_while_watching():
    rig = Rig()
    rig.plug.on = False
    await rig.dog.start()
    assert rig.plug.on and rig.messages == [
        "Router's plug was off when jolt started; switched it on."
    ]
    rig.plug.on = False
    await rig.run_for(60)
    assert rig.plug.on and rig.messages[-1] == "Router's plug was off; switched it on."


async def test_the_heartbeat_stops_while_the_plug_is_unreachable_but_not_for_the_device(rig):
    rig.device.up = False  # the device being down does not stop the heartbeat
    await rig.run_for(60)
    assert rig.beats == 12
    rig.plug.reachable = False
    await rig.run_for(240)
    beats = rig.beats
    await rig.run_for(60)
    assert rig.beats == beats
    rig.plug.reachable = True
    await rig.run_for(120)
    assert rig.beats > beats


async def test_a_dry_run_logs_once_and_never_switches(caplog):
    rig = Rig()
    rig.dog.dry_run = True
    rig.plug.on = False
    await rig.dog.start()
    rig.device.up = False
    await rig.run_for(600)
    assert rig.plug.switches == [] and rig.messages == [] and not rig.plug.on
    assert (
        caplog.text.count(
            "Router stopped answering 1 min 30 s ago; dry run, so not power-cycling it"
        )
        == 1
    )
    assert await rig.dog.cycle("by hand") is False


async def test_a_cycle_by_hand_reports_why(rig):
    assert await rig.dog.cycle("Power cycle of Router asked for by hand") is True
    assert rig.messages[0].startswith("Power cycle of Router asked for by hand; power-cycled it")
    rig.dog.down_since = None
    assert await rig.dog.cycle() is True
    assert rig.messages[1].startswith("Power cycle of Router asked for; power-cycled it")


async def test_run_starts_and_survives_a_failing_round(rig, monkeypatch, caplog):
    rounds = []

    async def round_():
        rounds.append(1)
        if len(rounds) == 1:
            raise RuntimeError("boom")
        if len(rounds) == 3:
            raise SystemExit

    monkeypatch.setattr(rig.dog, "round", round_)
    with pytest.raises(SystemExit):
        await rig.dog.run()
    assert len(rounds) == 3 and "Router: a round failed" in caplog.text


@pytest.mark.parametrize(
    ("seconds", "text"),
    [(45, "45 s"), (60, "1 min"), (190, "3 min 10 s"), (7200, "2 h"), (7500, "2 h 5 min")],
)
def test_durations(seconds, text):
    assert duration(seconds) == text


async def test_a_device_that_cannot_be_pinged_is_never_cycled_and_the_watch_turns_unhealthy(
    rig, caplog
):
    from jolt.watchdog import ProbeError

    async def blind():
        raise ProbeError("cannot open an ICMP socket: Permission denied")

    caplog.set_level("INFO")
    rig.dog.probe = blind
    beats = rig.beats
    await rig.run_for(600)
    assert rig.plug.switches == [] and rig.messages == [] and rig.beats == beats
    assert caplog.text.count("cannot ping it: cannot open an ICMP socket") == 1
    assert not rig.dog.healthy(300)
    rig.dog.probe = rig.device.probe
    await rig.run_for(5)
    assert rig.dog.healthy(300) and rig.beats == beats + 1 and "can ping it again" in caplog.text


async def test_a_watch_whose_rounds_stop_is_unhealthy(rig):
    await rig.run_for(10)
    assert rig.dog.healthy(300)
    rig.clock.now += 300
    assert not rig.dog.healthy(300)


async def test_a_plug_adapter_that_raises_counts_as_unreachable_and_backs_off(rig, caplog):
    class Broken(Exception):
        pass

    async def explode(*_args):
        raise Broken

    rig.plug.switch = explode
    rig.plug.state = explode
    rig.device.up = False
    await rig.run_for(600)
    failures = [m for m in rig.messages if "could not be switched off" in m]
    # 90 s silence, then retries 2 and 5 min later: not a cycle every round.
    assert len(failures) == 3 and failures[0].endswith("Next try in 2 min.")
    assert "switching the plug off failed: Broken" in caplog.text
    assert "reading the plug failed: Broken" in caplog.text


async def test_switching_back_on_is_retried_before_giving_up(rig):
    rig.plug.refuse_on = 2
    assert await rig.dog.cycle("by hand") is True
    assert rig.plug.on


async def test_a_cycle_by_hand_that_fails_schedules_nothing(rig):
    rig.device.up, rig.device.boots_in = False, None
    assert await rig.dog.cycle("Power cycle of Router asked for by hand") is False
    assert rig.messages[-1].endswith("is not answering 1 min 30 s after power came back.")
    assert rig.dog.failed_cycles == 0 and rig.dog.next_cycle_at == 0
    rig.plug.refuse_on = 3
    assert await rig.dog.cycle("Power cycle of Router asked for by hand") is False
    assert rig.messages[-1].endswith("so it has no power; switch it on in the plug's app.")
    rig.plug.refuse_on, rig.plug.refuse_off = 0, True
    assert await rig.dog.cycle("Power cycle of Router asked for by hand") is False
    assert rig.messages[-1].endswith("but its plug could not be switched off.")
    assert all("Next try" not in m for m in rig.messages)


async def test_an_automatic_cycle_that_leaves_the_plug_off_says_jolt_keeps_trying(rig):
    rig.device.up, rig.plug.refuse_on = False, 3
    rig.dog.down_since = rig.clock() - 100
    await rig.dog.cycle()
    assert "has no power; jolt keeps trying. Next try in 2 min." in rig.messages[-1]


async def test_a_long_boot_keeps_the_watch_healthy_and_beating(rig):
    rig.device.up, rig.device.boots_in = False, 400.0
    rig.dog.timings = rig.dog.timings.model_copy(update={"boot_seconds": 600})
    rig.dog.down_since = rig.clock() - 100
    beats = rig.beats
    assert await rig.dog.cycle() is True
    assert rig.dog.healthy(300) and rig.beats - beats >= 190


async def test_a_ping_that_fails_during_boot_counts_as_no_answer(rig):
    from jolt.watchdog import ProbeError

    async def blind():
        raise ProbeError("network is unreachable")

    rig.dog.probe = blind
    assert await rig.dog.cycle("by hand") is False
    assert rig.plug.on


async def test_cancelling_a_cycle_while_the_plug_is_off_still_switches_it_on(rig):
    import asyncio

    off, switching, answer = asyncio.Event(), asyncio.Event(), asyncio.Event()
    plain = rig.plug.switch

    async def slow_switch(on):
        if on:
            switching.set()
            await answer.wait()  # a real plug takes a moment to answer
        return await plain(on)

    async def sleep(seconds):
        off.set()
        await asyncio.sleep(3600)

    rig.plug.switch, rig.dog.sleep = slow_switch, sleep
    task = asyncio.create_task(rig.dog.cycle("by hand"))
    await off.wait()
    task.cancel()  # stopped while the plug is off
    await switching.wait()
    task.cancel()  # and again while it is being switched back on
    await asyncio.sleep(0)
    answer.set()
    with pytest.raises(asyncio.CancelledError):
        await task
    assert rig.plug.switches == [False, True] and rig.plug.on


async def test_to_the_end_finishes_its_work_through_repeated_cancellation():
    import asyncio

    from jolt.watchdog import to_the_end

    gate, done = asyncio.Event(), []

    async def work():
        await gate.wait()
        done.append(1)
        return 7

    async def caller():
        return await to_the_end(work())

    task = asyncio.create_task(caller())
    await asyncio.sleep(0)
    task.cancel()
    await asyncio.sleep(0)
    task.cancel()
    await asyncio.sleep(0)
    gate.set()
    with pytest.raises(asyncio.CancelledError):
        await task
    assert done == [1]
    assert await to_the_end(asyncio.sleep(0, "x")) == "x"


async def test_a_cycle_by_another_process_pauses_this_watch(rig, tmp_path):
    from jolt.watchdog import CycleLock

    wall = [5000.0]
    rig.dog.lock = CycleLock(tmp_path / "lock", wall=lambda: wall[0])
    other = CycleLock(tmp_path / "lock", wall=lambda: wall[0])
    other.take(160)
    assert other.held_by_another() is False  # its own lock
    rig.device.up, rig.plug.on = False, False
    await rig.run_for(300)
    # Neither cycled nor switched on while the other holds the lock.
    assert rig.plug.switches == [] and rig.dog.healthy(300)
    wall[0] += 161  # a holder that died: the lock expires
    rig.device.up = True
    await rig.run_for(60)
    assert rig.plug.on
    other.release()
    assert not (tmp_path / "lock").exists()


async def test_a_cycle_takes_and_releases_the_lock(rig, tmp_path):
    from jolt.watchdog import CycleLock

    rig.dog.lock = lock = CycleLock(tmp_path / "lock")
    seen = []
    plain = rig.clock.sleep

    async def sleep(seconds):
        seen.append((tmp_path / "lock").exists())
        await plain(seconds)

    rig.dog.sleep = sleep
    assert await rig.dog.cycle("by hand") is True
    assert seen and all(seen) and not (tmp_path / "lock").exists()
    lock.release()  # not held: nothing to do


def test_a_lock_that_cannot_be_read_or_written_is_not_held(tmp_path):
    from jolt.watchdog import CycleLock

    (tmp_path / "garbled").write_text("soon")
    assert not CycleLock(tmp_path / "garbled").held_by_another()
    assert not CycleLock(tmp_path / "none").held_by_another()
    unwritable = CycleLock(tmp_path / "missing" / "lock")
    unwritable.take(10)
    unwritable.release()
    assert not unwritable.held_by_another()


async def test_run_retries_a_failing_start(rig, caplog):
    starts = []

    async def start():
        starts.append(1)
        if len(starts) == 1:
            raise RuntimeError("plug library blew up")

    async def round_():
        raise SystemExit

    rig.dog.start, rig.dog.round = start, round_
    with pytest.raises(SystemExit):
        await rig.dog.run()
    assert len(starts) == 2 and "Router: starting failed" in caplog.text


async def test_to_the_end_keeps_a_result_that_lands_with_the_cancellation():
    import asyncio

    from jolt.watchdog import to_the_end

    gate = asyncio.Event()

    async def work():
        await gate.wait()
        return 7

    task = asyncio.create_task(to_the_end(work()))
    await asyncio.sleep(0)
    gate.set()
    await asyncio.sleep(0)  # the work finishes; the caller has not resumed yet
    task.cancel()
    with pytest.raises(asyncio.CancelledError):
        await task
