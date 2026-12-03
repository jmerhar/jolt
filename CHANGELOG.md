# Changelog

Notable changes to jolt. The format follows [Keep a Changelog](https://keepachangelog.com/), and
versions follow [Semantic Versioning](https://semver.org/).

## Unreleased

### Changed

- A call to a Tuya plug that does not answer gives up after about 10 s instead of 15 s, so a stop
  waits less for one still running.

## 0.1.1 — 2026-11-30

### Added

- At start, each device's line in the log names the address it pings, the plug it switches (every
  setting but the files holding secrets) and the timings that differ from the defaults.

## 0.1.0 — 2026-11-29

### Added

- Watches any number of devices by ping, and power-cycles a device through its smart plug when it
  stays silent for `down_after_seconds` (90): off for `off_seconds` (10), then up to
  `boot_seconds` (90) for it to answer again. A cycle that works resets everything; one that
  doesn't is retried after growing waits, and the third failure in a row asks for a look.
- The plug is switched back on whatever happens during a cycle, including `docker stop`, at start,
  and whenever it is found off outside a cycle.
- A ping that cannot be sent at all (no ICMP permission, no route) never counts as silence; it
  stops the heartbeat and makes the container unhealthy instead.
- `jolt cycle`, run with `docker compose exec`, pauses the running watch on that device while it
  works.
- Tuya plugs, switched over the local network. Other kinds of plug are one adapter module each.
- Every power cycle is announced through Apprise (ntfy, Telegram, email and more), and each device
  can call a push monitor (Uptime Kuma, healthchecks.io) while it is watched and its plug answers.
- `dry_run` logs the cycles jolt would make without switching any plug; `jolt status` pings every
  device and reads its plug once; `jolt cycle NAME` power-cycles one device by hand.
- An image for amd64 and arm64, running unprivileged with a read-only filesystem, with a health
  check on the watches.
