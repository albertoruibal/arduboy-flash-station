# Architecture

## How it works

```text
Browser
  ├── catalog / settings / build requests ──> FastAPI
  │                                             └── arduino-cli
  │                                                   └── cached builds in library/
  ├── preview ──> local Ardens WASM player ──> cached .hex
  └── upload  ──> Web Serial ──> Caterina bootloader on the device
```

The server never opens or writes to the USB device. Flashing is performed only
by the browser on the computer where the board is attached.

## Security model and limitations

- The UI is LAN-trusted and has no authentication in this version. Do not expose
  it to the internet.
- Only curated sources in `catalog/seeds.json` are downloaded. The server never
  accepts a source URL, path, or raw compiler flag from the client.
- The server never opens or writes to the USB device. Flashing is browser-only.
- The browser flasher refuses to write at or above `0x7000`, protecting the
  Caterina bootloader.
- The emulator is a preview, not proof of behavior on physical hardware.
- Real flashing requires a compatible device, desktop Chromium, and a secure
  context.

## Repository layout

```text
catalog/seeds.json        curated source allowlist metadata (committed)
library/                  local build state (gitignored)
  settings.json           persisted build defaults
  index.json              catalog plus build state
  build-failures.json
  <slug>/builds/          game.hex, meta.json, build.log
ops/certs/                local CA + server certificate (generated, gitignored)
ops/entrypoint.sh         uvicorn with TLS when certificates exist
server/                   FastAPI, builder, IHEX validation
server/patches/           per-game build-time compatibility patches
scripts/                  batch build, cert generation, tests, thumbnails
web/                      UI (index.html, flash.js), emulator wrapper
web/vendor/ardens/        fetched Ardens assets (gitignored, not committed)
tools/ArduinoSketch/      transient source checkouts (gitignored, not committed)
```

## Third-party content and licenses

This repository contains project code and catalog metadata only. It does not
redistribute game source code, compiled `.hex` files, game screenshots, or
emulator binaries.

- Game sources and builds remain under their upstream licenses.
  `catalog/seeds.json` records the license for each entry; some entries are
  marked proprietary or unknown. Building a game does not change its license.
- Ardens player assets are fetched locally by `scripts/vendor-ardens.sh` and are
  not committed. Ardens is MIT-licensed; its license is included in the fetched
  assets.
- Arduboy is a trademark of its respective owner. This project is not affiliated
  with or endorsed by Arduboy, Inc.

## Acknowledgements

- MrBlinky for the Arduboy homemade board package and the avr109 upload
  reference.
- The Arduboy community for the games and catalog data indexed here.
- Ardens for the browser emulator.
