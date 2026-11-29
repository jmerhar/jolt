"""Reading and checking the configuration file."""

from __future__ import annotations

import textwrap
from pathlib import Path

import pytest

from jolt.config import ConfigError, load, read_secret

EXAMPLE = Path(__file__).resolve().parents[2] / "examples" / "jolt.toml"


def write(tmp_path: Path, text: str) -> Path:
    path = tmp_path / "jolt.toml"
    path.write_text(textwrap.dedent(text))
    return path


DEVICE = """
    [[devices]]
    name = "Router"
    host = "192.0.2.10"

    [devices.plug]
    kind = "tuya"
    device_id = "abc"
    address = "192.0.2.20"
    local_key_file = "/run/secrets/key"
"""


def test_the_shipped_example_is_valid():
    config = load(EXAMPLE)
    assert len(config.devices) >= 2


def test_timings_come_from_the_defaults_with_a_device_s_own_on_top(tmp_path):
    config = load(
        write(
            tmp_path,
            """
            dry_run = true
            [defaults]
            down_after_seconds = 60
            """
            + DEVICE.replace('host = "192.0.2.10"', 'host = "192.0.2.10"\ndry_run = false')
            + """
            [devices.timings]
            off_seconds = 20
            """,
        )
    )
    timings = config.timings(config.devices[0])
    assert (timings.down_after_seconds, timings.off_seconds, timings.check_seconds) == (60, 20, 5)
    assert config.dry_run_for(config.devices[0]) is False


def test_a_device_without_its_own_dry_run_follows_the_file(tmp_path):
    config = load(write(tmp_path, "dry_run = true\n" + DEVICE))
    assert config.dry_run_for(config.devices[0]) is True


@pytest.mark.parametrize(
    ("text", "message"),
    [
        ("devices = []", "devices: List should have at least 1 item"),
        (DEVICE + DEVICE, "device names must differ: Router"),
        (
            DEVICE.replace('kind = "tuya"', 'kind = "x10"'),
            "device 'Router': unknown plug kind 'x10' (known: tuya)",
        ),
        (DEVICE.replace('"192.0.2.10"', '"router.lan"'), "'router.lan' is not an IPv4 address"),
        (DEVICE.replace('"192.0.2.10"', '"2001:db8::1"'), "is not an IPv4 address"),
        (DEVICE + "[devices.timings]\ncheck_seconds = 120\n", "device 'Router': check_seconds"),
        (DEVICE + "[devices.timings]\noff_seconds = 0\n", "off_seconds: Input should be greater"),
        (
            DEVICE + "[devices.timings]\ndown_after_seconds = -1\n",
            "down_after_seconds: Input should be greater",
        ),
        (
            DEVICE + "[devices.timings]\nplug_check_seconds = 600\n",
            "plug_down_after_seconds must be at least plug_check_seconds",
        ),
        (
            DEVICE.replace('device_id = "abc"\n', ""),
            "device 'Router': device_id: Field required",
        ),
        (DEVICE.replace('kind = "tuya"\n', ""), "needs a kind"),
        (
            DEVICE.replace('device_id = "abc"', 'device_id = "abc"\ncolour = "red"'),
            "colour: Extra inputs",
        ),
        (
            DEVICE + "[devices.timings]\nretry_seconds = [60, 0]\n",
            "every retry wait must be above zero",
        ),
        (DEVICE + "[devices.timings]\nwhen = 1\n", "when: Extra inputs"),
        ("devices = [", "is not valid TOML"),
    ],
)
def test_mistakes_are_reported_by_where_they_are(tmp_path, text, message):
    with pytest.raises(ConfigError, match=message.replace("(", r"\(").replace(")", r"\)")):
        load(write(tmp_path, text))


def test_a_missing_file_is_reported(tmp_path):
    with pytest.raises(ConfigError, match="cannot read"):
        load(tmp_path / "nowhere.toml")


def test_secrets_are_read_without_whitespace_and_must_not_be_empty(tmp_path):
    (tmp_path / "s").write_text("  token\n")
    assert read_secret(tmp_path / "s") == "token"
    (tmp_path / "e").write_text("\n")
    with pytest.raises(ConfigError, match="is empty"):
        read_secret(tmp_path / "e")
    with pytest.raises(ConfigError, match="cannot read"):
        read_secret(tmp_path / "none")
