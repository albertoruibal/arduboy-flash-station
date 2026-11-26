# Arduboy Flash Station

A self-hosted web app for building, previewing, and flashing Arduboy games on
homemade Arduboy-compatible devices.

Homemade builds vary in board, display controller, core, and bootloader, so a
`.hex` built for one device may not run correctly on another. Owners often need
to rebuild games themselves. This station makes that workflow repeatable:
choose a game from a curated catalog, build it, preview it, and flash it from
the browser.

![Arduboy Flash Station catalogue](docs/screenshot.png)

## Why this project exists

Arduboy games are usually distributed as source or loose `.hex` files. Building
them reliably normally means installing the Arduino toolchain, adding a board
package, pinning compatible core versions, and repeating the same manual steps
for every game.

This project turns that into a web workflow:

- sources are pinned to known commits;
- builds use a validated profile and cached toolchain;
- results are previewed before flashing;
- flashing happens directly in the browser.

It is not a general Arduino IDE replacement, a game store, or a way to
redistribute other projects' binaries.

## Features

- Curated catalog of games with pinned sources and commits.
- On-demand builds with server-validated options and cached artifacts.
- One-click build or rebuild of the whole catalogue, including screenshots.
- Build logs streamed to the browser.
- In-browser preview through a locally fetched Ardens emulator.
- Browser flashing over Web Serial using avr109.
- Bootloader protection: images at or above `0x7000` are rejected.
- Persisted settings and per-build option overrides.

## Quick start

Requirements: Linux with Docker Engine and Docker Compose v2, a homemade
Arduboy-compatible device, and desktop Chrome or Edge.

```bash
git clone <repository-url> arduboy-flash-station
cd arduboy-flash-station

./scripts/vendor-ardens.sh        # optional: browser preview
docker compose build
docker compose up -d

./scripts/gen-cert.sh --ip <lan-ip>
docker compose up -d --force-recreate
```

Trust `ops/certs/ca.crt` on the client, restart the browser, and open:

```text
https://<lan-ip>:4900/
```

Without HTTPS, browsing and building work, but Web Serial flashing does not.

## Current validated profile

The current build and upload validation targets a Leonardo-compatible board
with an SH1106 display and the stock Caterina bootloader. Other homemade
variants can be supported by adding a compatible board profile.

## Documentation

- [Setup and operation](docs/SETUP.md) — requirements, TLS, updates, systemd.
- [Building games](docs/BUILDING.md) — catalog builds, settings, imports,
  screenshots.
- [Browser flashing](docs/FLASHING.md) — Web Serial flow and error handling.
- [Troubleshooting](docs/TROUBLESHOOTING.md) — common failures and fixes.
- [Architecture](docs/ARCHITECTURE.md) — design, security model, layout,
  third-party content.

## Repository contents

This repository contains application code and catalog metadata only. It does
not contain game sources, compiled `.hex` files, game screenshots, or emulator
binaries. Those are generated or fetched locally and are gitignored.

The UI is LAN-trusted and has no authentication. Do not expose it to the
internet.

## License

Application code is MIT-licensed. See [LICENSE](LICENSE). Catalog metadata and
upstream game sources retain their own terms.
