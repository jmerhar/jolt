# jolt

Power-cycles a device through a smart plug when it stops answering ping. See README.md for
behaviour and settings.

## Data in the repository

Tests use synthetic data, documentation addresses (192.0.2.0/24) and stand-ins for the plug and
the network. A deployment's addresses, device ids, local keys, push URLs and notification URLs
never belong in the repository, in code, tests, examples or commit messages.

## Writing for readers of this repository

Commit messages, comments and docs describe jolt in its own terms, for someone who has only this
repository and the public repositories it links to.

## Layout

- `backend/src/jolt/watchdog.py` holds the whole decision for one device, with every effect
  injected; keep the network and the plug out of it.
- `backend/src/jolt/plugs/` has one module per kind of plug, listed in `plugs/__init__.py`. A new
  kind needs only its module and its entry there, plus a page in the README.
- `bin/` holds the project's own scripts; lint, versioning and releases come from jmerhar/devtools,
  fetched into `.devtools/` as `devtools.toml` lists.

## jigkit

jigkit is maintained in its own repository (github.com/jmerhar/jigkit). If something is missing
or wrong there, fix it in jigkit and release it, rather than working around it here.

## Checks

`make check` (lint + coverage, gate in `coverage.toml`) must pass before a commit.
