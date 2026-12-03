"""The Tuya adapter, with tinytuya's device replaced by a stand-in."""

from __future__ import annotations

import pytest
import tinytuya
from pydantic import ValidationError

from jolt.config import ConfigError
from jolt.plugs import ADAPTERS, tuya


class FakeDevice:
    def __init__(self, *args, **kwargs):
        self.args, self.kwargs = args, kwargs
        self.answers = {"status": {"dps": {"1": True}}, "on": {}, "off": {}}
        self.settings = {}

    def set_socketTimeout(self, seconds):
        self.settings["timeout"] = seconds

    def set_socketRetryLimit(self, attempts):
        self.settings["retries"] = attempts

    def set_socketRetryDelay(self, seconds):
        self.settings["delay"] = seconds

    def status(self):
        return self.answers["status"]

    def turn_on(self):
        return self.answers["on"]

    def turn_off(self):
        return self.answers["off"]


async def test_reads_and_switches_data_point_1(monkeypatch, tmp_path):
    monkeypatch.setattr(tinytuya, "OutletDevice", FakeDevice)
    (tmp_path / "key").write_text("0123456789abcdef\n")
    adapter = ADAPTERS["tuya"]
    params = adapter.params.model_validate(
        {
            "device_id": "dev",
            "address": "192.0.2.20",
            "local_key_file": str(tmp_path / "key"),
            "version": 3.5,
        }
    )
    plug = adapter.build(params)
    device = plug._device
    assert device.args == ("dev", "192.0.2.20", "0123456789abcdef") and device.kwargs == {
        "version": 3.5
    }
    assert device.settings == {
        "timeout": tuya.SOCKET_TIMEOUT,
        "retries": tuya.SOCKET_RETRIES,
        "delay": tuya.SOCKET_RETRY_DELAY,
    }
    assert await plug.state() is True and await plug.switch(True) and await plug.switch(False)
    device.answers["status"] = {"dps": {"1": False}}
    assert await plug.state() is False


async def test_an_unreachable_or_refusing_plug(monkeypatch, tmp_path, caplog):
    monkeypatch.setattr(tinytuya, "OutletDevice", FakeDevice)
    (tmp_path / "key").write_text("0123456789abcdef")
    plug = tuya.build(tuya.TuyaParams(device_id="d", address="a", local_key_file=tmp_path / "key"))
    plug._device.answers = {
        "status": {"Error": "Network Error"},
        "on": {"Error": "x"},
        "off": {"Error": "x"},
    }
    assert await plug.state() is None
    assert not await plug.switch(True) and not await plug.switch(False)
    plug._device.answers["status"] = "garbled"
    assert await plug.state() is None
    assert "tuya plug status" in caplog.text


def test_a_local_key_of_the_wrong_length_is_refused(tmp_path):
    (tmp_path / "key").write_text("short")
    params = tuya.TuyaParams(device_id="d", address="a", local_key_file=tmp_path / "key")
    with pytest.raises(ConfigError, match="a Tuya local key has 16 characters"):
        tuya.build(params)


def test_only_real_protocol_versions_are_accepted(tmp_path):
    with pytest.raises(ValidationError):
        tuya.TuyaParams(device_id="d", address="a", local_key_file=tmp_path / "k", version=9.9)
