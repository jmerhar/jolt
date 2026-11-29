# jolt

[![CI](https://github.com/jmerhar/jolt/actions/workflows/ci.yml/badge.svg)](https://github.com/jmerhar/jolt/actions/workflows/ci.yml)
[![codecov](https://codecov.io/gh/jmerhar/jolt/branch/main/graph/badge.svg)](https://app.codecov.io/gh/jmerhar/jolt)
[![License: GPL v3](https://img.shields.io/badge/License-GPLv3-blue.svg)](LICENSE)

Power-cycles a device through a smart plug when it stops answering ping.

Some devices hang now and then and only come back when you pull the plug: a solar inverter's
gateway, a modem, an old access point, a hub. jolt pings each one every few seconds. When a device
stays silent for 90 seconds, jolt switches its smart plug off, waits 10 seconds, switches it on
again, and tells you how long the device took to answer. You no longer have to notice, walk over
and do it yourself.

**It's for you if** a device on your network hangs from time to time, a power cycle reliably brings
it back, and it can sit behind a smart plug that jolt supports (Tuya plugs today, sold under many
brands and run with the Smart Life or Tuya app).

**It's not for you if** a power cycle is risky for the device (a NAS or anything that must shut
down cleanly), the device doesn't answer ping even when it works, or jolt or the plug reaches the
network through it (see [Keeping the device powered](#keeping-the-device-powered)).

## How it decides

- **Silent for long enough.** Every device is pinged every 5 seconds. Only when no ping has been
  answered for 90 seconds is its plug cycled, so the short drops many devices have, which end by
  themselves, are left alone.
- **Off, wait, on.** The plug is switched off for 10 seconds and on again, and the device gets up
  to 90 seconds to answer. Most devices answer well within that.
- **When it worked.** Everything resets. There is no daily limit: a device that hangs five times a
  day is cycled five times.
- **When it didn't.** jolt tries again after 2, 5, 15 and 30 minutes, then hourly, and the third
  failure in a row asks for a look. When the device answers again, you hear so.

Each power cycle is one message, for example:

```
Solar gateway stopped answering 1 min 32 s ago; power-cycled it, and it answered 14 s after power came back.
```

## Keeping the device powered

A watchdog that switches power off must never leave it off. jolt switches the plug back on:

- whatever happens during a cycle, including `docker stop` in the middle of one: jolt finishes
  switching the plug on before it exits;
- when it starts, if the plug is off, which covers jolt being killed outright during a cycle;
- whenever it finds the plug off outside a cycle (it asks the plug every minute).

Set the plug's own *power-on behaviour* to **on** in its app as well, so it comes back on after a
power cut even while jolt isn't running.

**The plug must stay reachable while the device is off.** Don't put a router, switch or access
point that jolt or the plug connects through behind a plug jolt cycles: once it is off, jolt can't
reach the plug to switch it back on, and a plug that only lost its connection keeps its power off.
A modem in front of your router is fine, because cycling it cuts the internet, not your own
network.

## Requirements

- A device that answers ping while it works, and a plug that jolt supports (see
  [Plugs](#plugs)), on the same network as the machine jolt runs on.
- Docker on any machine on that network (amd64 or arm64, such as a Raspberry Pi).
- Optional: a notification service that [Apprise](https://github.com/caronc/apprise/wiki)
  supports (ntfy, Telegram, email, …) for the messages, and a push monitor (Uptime Kuma,
  healthchecks.io) to tell you if jolt itself stops.

## Installing

### 1. Get the plug ready

1. Pair the plug in its app, and plug the device into it.
2. In the app, set its **power-on behaviour** (sometimes *relay status* or *restore state*) to
   **on**, and make sure it has no schedules or timers.
3. Give the plug a fixed address on your network (a DHCP reservation in your router).
4. Find its device id and local key; for Tuya plugs see [Tuya plugs](#tuya-plugs).

### 2. Write the configuration

Make a directory for jolt with a `jolt.toml` and a `secrets/` folder:

```
jolt/
├── docker-compose.yml
├── jolt.toml
└── secrets/
    ├── modem_plug_key        # the plug's local key, on one line
    └── notify_urls           # optional: Apprise URLs, one per line
```

A minimal `jolt.toml` for one device:

```toml
notify_urls_file = "/run/secrets/notify_urls"
dry_run = true                 # only log for now

[[devices]]
name = "Modem"
host = "192.168.100.1"         # the IPv4 address jolt pings

[devices.plug]
kind = "tuya"
device_id = "bf9876543210zyxwvutsrq"
address = "192.168.1.52"       # the plug's fixed address
local_key_file = "/run/secrets/modem_plug_key"
version = 3.5
```

[`examples/jolt.toml`](examples/jolt.toml) shows every setting, with two devices.

### 3. Add the service

```yaml
services:
  jolt:
    image: ghcr.io/jmerhar/jolt:0.1
    restart: unless-stopped
    environment:
      TZ: Europe/Amsterdam     # your time zone, for the log
    volumes:
      - ./jolt.toml:/config/jolt.toml:ro
      - ./secrets:/run/secrets:ro
    # Time to finish switching a plug back on when stopped mid-cycle.
    stop_grace_period: 45s
```

[`docker-compose.yml`](docker-compose.yml) is the same with a few hardening options, and works on
its own.

### 4. Check that it can see everything

```sh
docker compose up -d jolt
docker compose run --rm jolt status
```

`status` pings every device and asks every plug once:

```
Modem: answering; plug on (dry run)
```

`plug unreachable` means jolt can't talk to the plug: check its address, id, local key and
version. `not answering` while the device works means pings don't reach it; see
[Troubleshooting](#troubleshooting).

Then watch the log for a while:

```sh
docker compose logs -f jolt
```

It starts with one line per device, saying which address it pings, which plug it switches and
any timings of its own; check that each device got the plug you meant:

```
watching Modem at 192.168.100.1; dry run: would power-cycle it through its tuya plug (device_id=bf9876543210zyxwvutsrq address=192.168.1.52 version=3.5) after 90 s without an answer
```

In a dry run, a device that stays silent long enough gives `Modem stopped answering 1 min 30 s ago; dry run, so
not power-cycling it`. After about a minute `docker ps` shows the container as healthy.

`cycle` runs inside the running container (`exec`, not `run`), so the watch on that device waits
while it works. It logs the cycle as it happens and sends the usual message; its exit status is 0
when the device answered again.

### 5. Let it switch the plug

Remove `dry_run` from `jolt.toml` (or set it to `false`) and run `docker compose up -d jolt`
again. To see a power cycle straight away, while you're near the device:

```sh
docker compose exec jolt jolt cycle Modem
```

## Settings

Everything is in `jolt.toml`. Settings that hold a secret name a file instead (`*_file`), so the
configuration itself holds no credentials.

**The file**

| Setting | Default | What it does |
|---|---|---|
| `notify_urls_file` | none | A file of [Apprise URLs](https://github.com/caronc/apprise/wiki), one per line (lines starting with `#` are skipped), that every message goes to. Without it, messages are only logged. |
| `dry_run` | `false` | `true` logs the cycles jolt would make without switching any plug. A device can override it. |

**Each `[[devices]]` table**

| Setting | Default | What it does |
|---|---|---|
| `name` | required | The name in messages and the log. Each device needs its own. |
| `host` | required | The IPv4 address jolt pings. A name isn't accepted, so the watch doesn't depend on DNS. |
| `heartbeat_url_file` | none | A file holding a push monitor's URL, called every minute while this device is watched, can be pinged, and its plug answers. See [Knowing jolt is running](#knowing-jolt-is-running). |
| `dry_run` | the file's | Overrides the file's `dry_run` for this device. |
| `[devices.plug]` | required | The plug: `kind` and that kind's settings (see [Plugs](#plugs)). |
| `[devices.timings]` | none | Timings that differ from `[defaults]`. |

**Timings**, in seconds, in `[defaults]` for every device or `[devices.timings]` for one:

| Setting | Default | What it does |
|---|---|---|
| `check_seconds` | `5` | How often each device is pinged; at most `60`. |
| `down_after_seconds` | `90` | How long a device must stay silent before its plug is cycled. Shorter catches a hang sooner; longer leaves more short drops alone. |
| `off_seconds` | `10` | How long the plug stays off. Some devices need longer to lose power fully. |
| `boot_seconds` | `90` | How long the device may take to answer again. A modem that syncs slowly may need a few minutes. |
| `retry_seconds` | `[120, 300, 900, 1800, 3600]` | The waits before each try after a cycle that didn't bring the device back; the last one repeats. |
| `ping_timeout_seconds` | `2` | How long one ping waits for its answer. |
| `boot_check_seconds` | `2` | How often the device is pinged while it boots. |
| `plug_check_seconds` | `60` | How often jolt asks the plug whether it is on. |
| `plug_down_after_seconds` | `180` | How long the plug may be unreachable before the device's heartbeat stops; at least `plug_check_seconds`. |

The container takes two environment variables: `TZ`, your time zone for the log, and `LOG_LEVEL`
(`INFO`; `DEBUG` for more detail).

## Plugs

Each kind of plug is one adapter. `kind` in `[devices.plug]` picks it.

### Tuya plugs

`kind = "tuya"`: plugs made on Tuya's platform, sold under many brands and controlled with the
Smart Life or Tuya app. jolt talks to them on your local network with
[tinytuya](https://github.com/jasonacox/tinytuya), so it keeps working when the internet doesn't.

| Setting | Default | What it does |
|---|---|---|
| `device_id` | required | The plug's device id. |
| `address` | required | Its fixed address on your network. |
| `local_key_file` | required | A file holding its local key (16 characters), on one line. |
| `version` | `3.3` | The protocol version it speaks: `3.1`, `3.2`, `3.3`, `3.4` or `3.5`. Newer plugs mostly speak 3.4 or 3.5. |

The device id and local key come from Tuya's cloud. tinytuya's
[setup wizard](https://github.com/jasonacox/tinytuya#setup-wizard---getting-local-keys) fetches
them, after a one-time link between a free Tuya developer account and your Smart Life or Tuya app:

```sh
pip install tinytuya
python -m tinytuya wizard
```

It lists every device with its `id`, `key` and, after a scan of your network, its `version`. The
local key changes whenever the plug is paired again, so if a plug stops answering after you re-add
it in the app, fetch the key again.

If you don't know the version, try `3.3`, `3.4` and `3.5` with `jolt status`: the right one shows
`plug on` or `plug off` rather than `plug unreachable`.

### Adding a kind of plug

An adapter is a module in [`backend/src/jolt/plugs/`](backend/src/jolt/plugs) with a pydantic
model of its settings and a `build` function returning an object with two methods:

```python
async def state(self) -> bool | None:   # on, off, or None when it can't be reached
async def switch(self, on: bool) -> bool:   # whether the plug took the command
```

It is listed in `plugs/__init__.py` under the `kind` a configuration names it by. Contributions of
adapters for other local-network plugs (Shelly, Kasa, Tasmota, …) are welcome.

## Knowing jolt is running

- **Messages.** Each power cycle, a plug found off, and a device answering again after failed
  cycles are announced to `notify_urls_file`'s URLs, titled `jolt: <device>`.
- **A push monitor per device.** With `heartbeat_url_file`, jolt calls the URL every minute while
  it watches that device, can ping it, and its plug answers. Give the monitor a few minutes before
  it alerts. It then tells you when jolt stops, when it can't send pings at all, or when it can no
  longer reach the plug, so can't help. A device that is down does not stop the heartbeat; jolt's
  messages cover that.
- **The container's health.** `docker ps` shows jolt healthy while every device's watch is running
  and can send its pings; one that can't for 5 minutes makes it unhealthy.

## Day to day

- **To leave a device alone for a while** (you're working on it), set `dry_run = true` in its
  `[[devices]]` table and run `docker compose up -d jolt`, or stop the container. Its plug stays
  on either way.
- **To power-cycle by hand:** `docker compose exec jolt jolt cycle <name>`.
- **To see where things stand:** `docker compose run --rm jolt status`.

## Updating and removing

- **Update:** `docker compose pull jolt && docker compose up -d jolt`. The `0.1` tag follows fixes;
  a new feature release (0.2) needs the tag changed.
- **Remove:** `docker compose rm -sf jolt`, then delete the service from the compose file. Your
  plugs stay on.

## Troubleshooting

| Log line or status | What it means |
|---|---|
| `jolt: cannot read /run/secrets/…` | A file `jolt.toml` names isn't there or isn't readable by the container's user (uid 1000). |
| `jolt: /config/jolt.toml: …` | A mistake in `jolt.toml`; the rest of the line says where. |
| `plug unreachable`, or `tuya plug status: {'Error': 'Network Error' …}` | jolt can't reach the plug: check its `address`, and that the machine jolt runs on can reach it. |
| `tuya plug status: {'Error': 'Check device key or version' …}` | The local key or `version` is wrong. Fetch the key again, or try another version. |
| `cannot ping it: cannot open an ICMP socket: …` | The container may not send pings. See [Networking](#networking). Pings that can't be sent never count as silence; the container turns unhealthy instead. |
| `cannot ping it: cannot ping 192.168.…: Network is unreachable` | The machine jolt runs on has lost its own network, or has no route to the device. Not counted as silence either. |
| `cannot write /tmp/jolt-alive` | The container's `/tmp` isn't writable, so the health check fails while the watches carry on. Keep the `tmpfs: [/tmp]` line with `read_only: true`. |
| `… a Tuya local key has 16 characters` | The key file holds something else: an id, a key with quotes, or a key cut short. |
| `not answering` while the device works | Pings from jolt don't reach the device: a firewall, or a device that doesn't answer ping. See [Networking](#networking). |
| `… dry run, so not power-cycling it` | Not an error: `dry_run` is on. |
| `… the message was not delivered` | The notification service refused the message or can't be reached. Check `notify_urls_file`. |
| `heartbeat to … failed` | The push monitor can't be reached; jolt keeps trying. |
| `… It needs a look.` | Three power cycles in a row didn't bring the device back. It may need more than a power cycle, or longer timings. |

## Networking

jolt pings with an unprivileged ICMP socket, so it needs no extra capabilities. Docker allows
these in every container on its own networks, which is the default. With `network_mode: host`,
the host's setting applies instead, and some distributions don't allow them: run
`sysctl -w net.ipv4.ping_group_range="0 2147483647"` on the host (and add it to
`/etc/sysctl.conf`), or leave out `network_mode: host`.

The plug and the device only need to be reachable from the container; jolt doesn't need to be on
the same subnet or use broadcast discovery, because each plug's address is given.

## Tested setups

Verified in regular use:

- a Hoymiles DTU-Pro-S solar gateway that drops off the network a few times a day, behind a Tuya
  plug (Antela, protocol 3.5): it answers again 11–14 seconds after power returns;
- the amd64 image, on Docker's default network.

The arm64 image is built but has not been run anywhere yet. Reports from other setups are welcome:
open an issue from the [setup report form](https://github.com/jmerhar/jolt/issues/new/choose).

## Limitations

- It judges a device only by ping. A device that answers ping while its service has hung isn't
  noticed.
- IPv4 addresses only.
- Tuya plugs only, so far; other kinds need an adapter (see above).
- A plug's local key changes when it is paired again, and has to be updated in its file.

## Development

```sh
make install   # virtualenv with the test tools
make check     # lint and the test suite with coverage, as CI runs them
```

## Licence

GPL-3.0-or-later
