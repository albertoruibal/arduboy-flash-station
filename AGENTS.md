# AGENTS.md — Arduboy Flash Station

Implementation brief for a coding agent (opencode). **M0–M4 are complete.**
Deployment is Docker-based; see `README.md` for operation and project notes.

## What you are building

A self-hosted web app, served on the LAN, that:

1. Lets users pick a game from a **curated catalog**, downloads its source, and
   compiles it on demand with selected build options.
2. Previews the selected build in the browser and flashes it from the same UI.
3. Persists build settings server-side and caches builds by option set.

The app is aimed at homemade Arduboy-compatible devices. Homemade builds vary in
board, display controller, core, and bootloader, so games distributed as `.hex`
files may need rebuilding for the user's hardware. This station makes that
rebuild, preview, and flash workflow straightforward.

## Target profile (current validation)

- The current validated build and upload profile is an Arduino-compatible
  **Leonardo** (ATmega32U4) with a stock **Caterina bootloader**, a 1.3"
  **SH1106** OLED, and the standard Arduboy (Leonardo/Micro) pinout.
- The profile is compiled with **MrBlinky's Arduboy homemade board package**:
  FQBN `arduboy-homemade:avr:arduboy-homemade` with
  `based_on=leonardo,core=arduboy-core,display=sh1106`.
- Upload protocol: USB CDC / **avr109** (1200-baud port touch →
  programming mode), NOT avrdude usbasp, NOT DFU.
- No FX / external SPI flash. FX-dependent games are out of scope — filter them
  out at build time.
- Other homemade variants can be supported by adding a compatible board
  definition and validating the resulting build/upload path.

## Stack

- Docker container (canonical deployment; see `README.md`)
- Python 3.15.2 + `fastapi`, `uvicorn` (pinned)
- `arduino-cli` in the image at `tools/arduino-cli`, data under
  `tools/.arduino15`; do NOT assume it is on PATH
- Frontend: single app HTML file + vanilla JS/CSS, no build chain, no CDN deps
  (LAN host; must work offline). The emulator is the only extra page: a small
  static wrapper for locally fetched Ardens WASM assets.

## Repository layout

```
Dockerfile
compose.yaml
requirements.txt
README.md
LICENSE
docs/                     # setup, building, flashing, troubleshooting, architecture
ops/arduboy-flash-station.service
tools/                    # arduino-cli binary + its config (image only; gitignored)
tools/ArduinoSketch/…     # per-game source checkouts (gitignored)
library/                  # local build state (gitignored)
  settings.json           # persisted build defaults
  index.json              # merged catalog + build state
  build-failures.json
  <slug>/
    builds/<options_hash>/ # game.hex + meta.json + build.log
    current.json          # map of options_hash -> latest successful build
    thumb.png             # optional catalog screenshot
catalog/seeds.json        # curated allowlist metadata (committed)
server/main.py            # FastAPI app
server/ihex.py            # IHEX parser + bootloader-area guard
server/builder.py         # clone/fetch + compile + cache
server/patches/           # per-game build-time compatibility patches
web/index.html
web/flash.js              # browser Web Serial avr109 flasher (parser + transport)
web/emulator.html         # loader for the Ardens player
web/vendor/ardens/        # fetched locally; gitignored, not committed
ops/entrypoint.sh         # uvicorn with optional TLS
ops/certs/                # generated local CA + server cert (gitignored)
scripts/build-catalog.py  # CLI batch over server/builder.py
scripts/gen-cert.sh       # local CA + server cert for HTTPS
scripts/test-flash.mjs    # browser flasher parser tests (Node)
scripts/vendor-ardens.sh  # fetch + checksum pinned player assets
scripts/capture-thumbs.py # emulator screenshots (local Ardens + Chromium)
scripts/fetch-thumbs.py   # best-effort upstream fallback thumbnails
```

## Reference material (read before changing the flasher)

- Port/port-logic reference (READ-ONLY, already proven):
  `git clone https://github.com/MrBlinky/Arduboy-Python-Utilities` into a
  temporary directory outside this repository → `uploader.py` contains the
  avr109 sequence: port autodetect by VID:PID, 1200-baud touch, port
  re-enumeration polling, `V`/`r` check, `A`/`B`/`g` page commands, and the
  "don't overwrite Caterina pages ≥ 0x7000" guard. PORT the logic, do not
  subprocess-import it. Do not copy upstream files into this repository. The
  current reference has no `?` command and uses a 0.5 s delay plus polling, not
  a fixed 1.5 s wait.
- Board package URL for arduino-cli:
  `https://raw.githubusercontent.com/MrBlinky/Arduboy-homemade-package/main/package_arduboy_homemade_index.json`
- Catalog source: `https://arduboy.ried.cl/repo.json`
  (fields incl. source URLs; ALSO mirror the curated game list below in
  `catalog/seeds.json` — do not fetch the whole repo for v1).
- Example repo.json entries carry `arduboy:` custom-scheme URLs — ignore that
  scheme entirely.

## Milestones — implement in order; STOP after each with a report

Each milestone: acceptance criteria + how to verify. Print real command output.
**Never fabricate device-flashing results. Flashing steps marked [DEVICE] need
the physical device attached; when it is not attached, report the exact
blocking point instead of simulating.**

### M0 — toolchain + one game compiles for Leonardo+SH1106 (complete)

- Completed in the Docker image: arduino-cli 1.6.0, `arduino:avr@1.8.8`,
  `arduboy-homemade:avr@1.4.1`.
- PipeBoy source: `https://github.com/Glitsch3n/arduboy-game-collection`
  (MIT), commit `b1ffab7e4f2591c93b18380d4ff6eb3011a71bac`, sketch subdir
  `PipeBoy`.
- FQBN: `arduboy-homemade:avr:arduboy-homemade:based_on=leonardo,core=arduboy-core,display=sh1106`.
- ✔ The legacy build produced a 73,613-byte IHEX at
  `library/pipeboy/game.hex`: 26,166 program bytes, max address `0x6635`, no
  bootloader pages. This is a local artifact and is not committed; M2 moves
  such builds under `builds/<options_hash>/`.

### M1 — IHEX validation (complete; server uploader removed)

- The original pyserial avr109 uploader (`server/uploader.py`) and
  `scripts/upload-cli.py` were removed when the station moved to browser-only
  flashing. Nothing in the container opens or writes to the device.
- `server/ihex.py` keeps the parser and bootloader-area guard used by the builder
  (`HEX_BAD` / `HEX_TOO_BIG`, no records at or above `0x7000`).
- Flashing is handled only by `web/flash.js` in the browser.

### M2 — catalog + on-demand builder (complete)

- `catalog/seeds.json`: 318 hand-verified git URLs and pinned commits at the
  time of writing. The original 20 were Pipe Boy,
  Row Farm, ARDecipher, PongHauKi, LATE, Minesweeper, CastleBoy, Quadrastic,
  You Won't Survive, Nineteen43, ArduGolf, ArduChess, Hello Commander, MicroCity,
  Choplifter, Space Fighter, Helii, Crates 3D, Poop Panic!, and Glove. This file
  is both the browse list and the download allowlist; repository.json is
  reference only. Builds are generated locally and are not committed.
- `server/builder.py`: clone/fetch the seed, check out the recorded commit,
  compile with server-validated options, stream logs, and cache by
  `slug + commit + options_hash + toolchain versions`. Store
  `library/<slug>/builds/<options_hash>/{game.hex,meta.json,build.log}` and
  update `library/<slug>/current.json`.
- `library/settings.json`: persisted defaults (`based_on,display,contrast`;
  `core` is pinned to `arduboy-core` and `boot` to `org`, and neither is
  persisted). Allowed values come from `arduino-cli board details`; reject
  anything else. Target-compatible is Leonardo + Arduboy core + SH1106 + stock
  Caterina.
- HTTP entry points: `GET /api/catalog`, `GET /api/options`,
  `GET/PUT /api/settings`, `POST /api/build/<slug>`, `GET /api/builds/<id>`,
  `GET /api/builds/<id>/events` (SSE). One build at a time; 409 while busy; no
  client-supplied source URLs or compiler flags.
- `scripts/build-catalog.py`: CLI batch over the same builder, skip-not-stop,
  records failure reason verbatim (last ~40 lines).
- ✔ The original 20-seed acceptance set built (21 artifacts including an SSD1306
  override). HTTP build of PipeBoy succeeds, cache hit skips recompiling, invalid
  options return 422, concurrent build returns 409, SSE logs stream, and settings
  survive a container restart. Batch writes per-build logs, `index.json`, and
  `build-failures.json`.

### M3 — web UI (FastAPI + index.html) (complete)

- `GET /api/catalog` → seeds merged with build state for the current/requested
  options; `q` and category filters. `GET /api/games` remains for built-only data.
- `GET /api/options` → menu values/labels/defaults/compatibility from
  `arduino-cli board details`; `GET/PUT /api/settings` → server-persisted build
  defaults with validation.
- Settings UI: Board, Display, and Contrast selects populated from
  `/api/options`, Save and reset-to-target actions, FQBN preview, and an
  incompatible-target warning. Core (`arduboy-core`) and bootloader (`org`) are
  pinned and sent as hidden fields, not user-editable. Settings survive restart.
- Build flow: user picks a game, presses Build, sees the SSE log and final state,
  then gets Play/Upload. Per-build option overrides are allowed; saved settings are
  the defaults.
- Device state badge comes from the browser's Web Serial probe
  (`NO_DEVICE | READY | BOOTLOADER`); it can only see granted ports.
- Upload is browser-only: `web/flash.js` flashes a target-compatible build over
  Web Serial. There is no server upload endpoint. Upload is disabled for
  non-Leonardo/SH1106/Caterina builds.
- Emulator: locally fetched Ardens player assets (`display=sh1106`), same-origin
  hex, no third-party requests. Run `scripts/vendor-ardens.sh` first; the assets
  are not committed.
- Serve thumbnails statically. Grid UI: screenshot cards, search box, category
  chips, device-state badge, Settings button, Build button, one global status/log
  area, then Play/Upload.
- ✔ `uvicorn` starts; the catalog loads with real thumbnails when they have been
  captured locally; settings save/reset; cached build streams over SSE; the local
  Ardens emulator renders Pipe Boy with `display=sh1106`; upload returns
  `NO_DEVICE` with the M1 hint; incompatible SSD1306 upload returns 422; headless
  Chromium reports zero external requests and no page errors. Real flashing
  remains `[DEVICE]`-gated.

### M4 — ops polish (complete)

- `ops/arduboy-flash-station.service`: systemd user unit wrapping
  `docker compose up -d`; README covers enable + `loginctl enable-linger`.
- README.md: run/rebuild, TLS for Web Serial, systemd install, and
  troubleshooting (PORT_BUSY = close IDE/serial monitor; NO_DEVICE = picker or
  granted port).
- Server-side USB access is no longer needed: the container has no `/dev` mount
  and flashing happens in the browser.

### Post-M4 — browser flashing + TLS

- `web/flash.js`: browser port of the avr109 uploader using Web Serial (Chrome/
  Edge desktop, secure context, board attached to the client). Same IHEX parser,
  bootloader guard (`< 0x7000`), `V`/`r` check, `A`/`B`/`g` commands, and
  read-back verification. The device badge uses `getPorts()` + connect/disconnect
  and cannot enumerate ungranted ports.
- Upload is browser-only (Web Serial); there is no upload-method preference,
  server upload endpoint, or CLI uploader.
- TLS: `scripts/gen-cert.sh` creates a local CA + server cert with IP/hostname
  SANs under `ops/certs/` (gitignored); `ops/entrypoint.sh` enables uvicorn TLS
  when the cert/key are readable and falls back to HTTP otherwise. Web Serial is
  unavailable on plain LAN HTTP.
- Parser tests: `node --test scripts/test-flash.mjs`. Real browser flashing is
  still `[DEVICE]`-gated and must not be simulated.

## Hard rules

- Never write to the device outside the explicit flash flow; never touch
  fuses; never overwrite bootloader pages (guard stays).
- Original upstream sources stay untouched; all patching happens at build
  time via board package options, never by hex byte-editing in v1.
- All HTTP endpoints bind 0.0.0.0 but assume LAN-trusted single user (no auth
  in v1; keep the door open for a token later).
- Only curated `catalog/seeds.json` sources may be downloaded. Never accept a
  source URL, path, or raw compiler flag from the client; validate slugs and
  board-menu options server-side and invoke processes without a shell.
- Every failed real-world step is reported as a blocker with exact stderr —
  no guessing around it with invented outputs.
