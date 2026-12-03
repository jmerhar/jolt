"""Tuya plugs, switched over the local network with tinytuya.

Tuya's plugs (sold under many brands, controlled with the Smart Life or Tuya app) take commands
on the local network once their device id and local key are known. Data point 1 is the relay.
The local key changes whenever the plug is paired again.
"""

from __future__ import annotations

import asyncio
import logging
from pathlib import Path
from typing import Any, Literal

from pydantic import BaseModel, ConfigDict, Field

from jolt.config import ConfigError, read_secret

logger = logging.getLogger(__name__)

#: The length of every Tuya local key.
LOCAL_KEY_LENGTH = 16
#: Seconds tinytuya waits for the plug, the attempts it makes, and the pause between them. With
#: these, a call to a plug that does not answer returns within about 10 s, so a stop waits no
#: longer than that for one still running in its worker thread.
SOCKET_TIMEOUT = 5
SOCKET_RETRIES = 2
SOCKET_RETRY_DELAY = 0.5


class TuyaParams(BaseModel):
    """A Tuya plug's ``[devices.plug]`` settings."""

    model_config = ConfigDict(extra="forbid")

    #: The plug's device id, as the Tuya cloud project or ``tinytuya wizard`` lists it.
    device_id: str = Field(min_length=1)
    #: Its address on the local network; give it a fixed one (a DHCP reservation).
    address: str = Field(min_length=1)
    #: A file holding its local key.
    local_key_file: Path
    #: The protocol version it speaks.
    version: Literal[3.1, 3.2, 3.3, 3.4, 3.5] = 3.3


class TuyaPlug:
    """A Tuya plug's relay, data point 1."""

    def __init__(self, device: Any) -> None:
        self._device = device

    async def state(self) -> bool | None:
        answer = await asyncio.to_thread(self._device.status)
        dps = answer.get("dps") if isinstance(answer, dict) else None
        if not dps or "1" not in dps:
            logger.warning("tuya plug status: %s", answer)
            return None
        return bool(dps["1"])

    async def switch(self, on: bool) -> bool:
        command = self._device.turn_on if on else self._device.turn_off
        answer = await asyncio.to_thread(command)
        if isinstance(answer, dict) and "Error" in answer:
            logger.warning("tuya plug %s: %s", "on" if on else "off", answer)
            return False
        return True


def build(params: TuyaParams) -> TuyaPlug:
    """A Tuya plug from its settings, with its local key read now."""
    import tinytuya

    key = read_secret(params.local_key_file)
    if len(key) != LOCAL_KEY_LENGTH:
        raise ConfigError(
            f"{params.local_key_file}: a Tuya local key has {LOCAL_KEY_LENGTH} characters"
        )
    device = tinytuya.OutletDevice(params.device_id, params.address, key, version=params.version)
    device.set_socketTimeout(SOCKET_TIMEOUT)
    device.set_socketRetryLimit(SOCKET_RETRIES)
    device.set_socketRetryDelay(SOCKET_RETRY_DELAY)
    return TuyaPlug(device)
