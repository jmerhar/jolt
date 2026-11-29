"""jolt's configuration: a TOML file naming each device to watch and the plug that powers it.

Credentials are never written in the file itself; it names files that hold them (``*_file``), so
the configuration can be shared or committed while the secrets are mounted separately. See
examples/jolt.toml for every setting.
"""

from __future__ import annotations

import ipaddress
import tomllib
from pathlib import Path
from typing import Any

from pydantic import BaseModel, ConfigDict, Field, ValidationError, field_validator, model_validator


class ConfigError(Exception):
    """The configuration cannot be used; the message says why."""


def read_secret(path: Path) -> str:
    """A secret file's contents, without surrounding whitespace."""
    try:
        value = Path(path).read_text(encoding="utf-8").strip()
    except OSError as error:
        raise ConfigError(f"cannot read {path}: {error.strerror or error}") from error
    if not value:
        raise ConfigError(f"{path} is empty")
    return value


class Timings(BaseModel):
    """How jolt watches a device and cycles its plug, in seconds."""

    model_config = ConfigDict(extra="forbid")

    #: How often the device is pinged.
    check_seconds: float = Field(5, gt=0, le=60)
    #: How long one ping waits for its answer.
    ping_timeout_seconds: float = Field(2, gt=0)
    #: How long the device must stay silent before its plug is cycled.
    down_after_seconds: float = Field(90, gt=0)
    #: How long the plug stays off.
    off_seconds: float = Field(10, gt=0)
    #: How long the device may take to answer again after power returns.
    boot_seconds: float = Field(90, gt=0)
    #: How often it is pinged while it boots.
    boot_check_seconds: float = Field(2, gt=0)
    #: Waits before each try after a cycle that did not bring the device back; the last repeats.
    retry_seconds: list[float] = Field(default=[120, 300, 900, 1800, 3600], min_length=1)
    #: How often the plug is asked whether it is on.
    plug_check_seconds: float = Field(60, gt=0)
    #: How long the plug may be unreachable before the heartbeat stops.
    plug_down_after_seconds: float = Field(180, gt=0)

    @field_validator("retry_seconds")
    @classmethod
    def _positive(cls, value: list[float]) -> list[float]:
        if any(seconds <= 0 for seconds in value):
            raise ValueError("every retry wait must be above zero")
        return value

    @model_validator(mode="after")
    def _plug_checked_often_enough(self) -> Timings:
        if self.plug_down_after_seconds < self.plug_check_seconds:
            raise ValueError("plug_down_after_seconds must be at least plug_check_seconds")
        return self


class DeviceConfig(BaseModel):
    """One ``[[devices]]`` table."""

    model_config = ConfigDict(extra="forbid")

    #: The name messages and the log use.
    name: str = Field(min_length=1)
    #: The IPv4 address that is pinged. A name would make the watch depend on DNS, which the
    #: watched device itself may provide.
    host: str
    #: The plug that powers it: ``kind`` and that kind's settings.
    plug: dict[str, Any]
    #: A file holding a push monitor's URL, called while this device is watched and its plug
    #: answers; the monitor alerts when the calls stop.
    heartbeat_url_file: Path | None = None
    #: Only logs the cycles it would make, without switching the plug.
    dry_run: bool | None = None
    #: Timings that differ from ``[defaults]``.
    timings: dict[str, Any] = Field(default_factory=dict)

    @field_validator("host")
    @classmethod
    def _ipv4(cls, value: str) -> str:
        try:
            return str(ipaddress.IPv4Address(value))
        except ValueError as error:
            raise ValueError(f"{value!r} is not an IPv4 address") from error

    @field_validator("plug")
    @classmethod
    def _has_kind(cls, value: dict[str, Any]) -> dict[str, Any]:
        if not isinstance(value.get("kind"), str):
            raise ValueError('needs a kind, such as kind = "tuya"')
        return value


class Config(BaseModel):
    """The whole file."""

    model_config = ConfigDict(extra="forbid")

    #: A file of Apprise URLs, one per line, that each cycle's message goes to.
    notify_urls_file: Path | None = None
    #: Only logs the cycles it would make, for every device that does not say otherwise.
    dry_run: bool = False
    #: Timings for every device, unless a device sets its own.
    defaults: Timings = Field(default_factory=Timings)
    devices: list[DeviceConfig] = Field(min_length=1)

    @model_validator(mode="after")
    def _unique_names(self) -> Config:
        names = [device.name for device in self.devices]
        repeated = sorted({name for name in names if names.count(name) > 1})
        if repeated:
            raise ValueError(f"device names must differ: {', '.join(repeated)}")
        return self

    def timings(self, device: DeviceConfig) -> Timings:
        """A device's timings: the defaults with its own on top."""
        return Timings.model_validate({**self.defaults.model_dump(), **device.timings})

    def dry_run_for(self, device: DeviceConfig) -> bool:
        """Whether a device only logs its cycles."""
        return self.dry_run if device.dry_run is None else device.dry_run


def load(path: Path) -> Config:
    """Read and check the configuration file, including each device's timings and plug settings."""
    from jolt.plugs import ADAPTERS

    try:
        raw = tomllib.loads(Path(path).read_text(encoding="utf-8"))
    except OSError as error:
        raise ConfigError(f"cannot read {path}: {error.strerror or error}") from error
    except tomllib.TOMLDecodeError as error:
        raise ConfigError(f"{path} is not valid TOML: {error}") from error
    try:
        config = Config.model_validate(raw)
    except ValidationError as error:
        raise ConfigError(f"{path}: {_describe(error)}") from error
    for device in config.devices:
        kind = device.plug["kind"]
        if kind not in ADAPTERS:
            known = ", ".join(sorted(ADAPTERS))
            raise ConfigError(
                f"{path}: device {device.name!r}: unknown plug kind {kind!r} (known: {known})"
            )
        try:
            config.timings(device)
            ADAPTERS[kind].params.model_validate(plug_params(device))
        except ValidationError as error:
            raise ConfigError(f"{path}: device {device.name!r}: {_describe(error)}") from error
    return config


def plug_params(device: DeviceConfig) -> dict[str, Any]:
    """A device's plug settings without ``kind``, for its adapter."""
    return {key: value for key, value in device.plug.items() if key != "kind"}


def _describe(error: ValidationError) -> str:
    """Pydantic's errors as one line each, located by their path in the file."""
    lines = []
    for problem in error.errors():
        where = ".".join(str(part) for part in problem["loc"]) or "file"
        lines.append(f"{where}: {problem['msg']}")
    return "; ".join(lines)
