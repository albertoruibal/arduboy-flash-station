# Building games

## Validated build profile

The current build and upload validation targets an Arduino-compatible
**Leonardo** (ATmega32U4) with a stock **Caterina bootloader**, a 1.3"
**SH1106** OLED, and the standard Arduboy (Leonardo/Micro) pinout.

The profile is compiled with **MrBlinky's Arduboy homemade board package**:

```text
FQBN: arduboy-homemade:avr:arduboy-homemade
      based_on=leonardo,core=arduboy-core,display=sh1106
```

Other homemade variants can be supported by adding a compatible board
definition and validating its build and upload path.

No FX / external SPI flash support is included. FX-dependent games are filtered
out at build time.

## First catalog build

The curated list is `catalog/seeds.json` and currently ships with 317 games.
Build one game from the UI, or build the whole catalog with the saved settings:

```bash
docker compose run --rm app python scripts/build-catalog.py
```

Build only some games or force a rebuild:

```bash
docker compose run --rm app python scripts/build-catalog.py --only pipeboy,late
docker compose run --rm app python scripts/build-catalog.py --only pipeboy --force
```

Artifacts are stored under `library/<slug>/builds/<options_hash>/`
(`game.hex`, `meta.json`, `build.log`). Failures are recorded in
`library/build-failures.json`; the batch is skip-not-stop.

`library/` is local runtime state and is not committed. A fresh clone contains
only a placeholder so the bind mount exists.

## Settings and build options

The Settings dialog controls the persisted defaults:

- Based on: Arduino Leonardo (the validated target profile)
- Display: SH1106
- Contrast: Normal / Dimmed / Low / Lowest / Highest

The core is pinned to the **Arduboy optimized core** (`core=arduboy-core`) and
the bootloader to **original Caterina** (`boot=org`); neither is a setting, and
every build uses them. Allowed values come from `arduino-cli board details`. The
UI shows the resolved FQBN. A per-build options override is available from the
Build dialog.

Uploads are restricted to the currently validated profile: Leonardo-compatible
board, Arduboy core, SH1106, and org Caterina. Other option sets can be built for
experimentation; the UI marks them and disables Upload. Changing settings does
not silently rebuild existing artifacts; press Build/Rebuild for the new option
set.

Uploads always use Web Serial on the computer that has the board attached; there
is no server-side USB uploader or upload-method preference.

## Importing from the Arduboy cart index

`scripts/import-cart-index.py` reads the public cart-builder index
(`flashcart-index`), resolves each source-backed entry to a git repo, pinned
commit and sketch directory, compiles it with the validated toolchain, and adds
the games that build to `catalog/seeds.json`:

```bash
docker compose exec -T app python scripts/import-cart-index.py --apply
```

Entries with no cloneable source, FX data/save payloads, or firmware larger than
the non-FX limit are skipped; failures are reported but not added.
Use `--dry-run` to only resolve sources, or `--only`/`--limit` for a subset.

## Catalog screenshots

Screenshots are captured from the locally fetched Ardens WASM player, using each
game's target-compatible SH1106 build. They are stored as
`library/<slug>/thumb.png` and served by the app. Screenshots are not committed.

The **Build all** button in the web UI compiles every catalogue game with the
saved settings and then captures these screenshots. Tick *Rebuild cached builds*
to force a full recompile. The container image includes Chromium for this; the
Ardens assets still have to be vendored first.

This needs Chromium/Chrome on the host (set `CHROMIUM=/path/to/chromium` if it is
not on `PATH`) and the emulator assets fetched first:

```bash
./scripts/vendor-ardens.sh
python3 scripts/capture-thumbs.py
```

Capture only some games, or use more parallel browsers:

```bash
python3 scripts/capture-thumbs.py --only pipeboy,blocks --workers 2
python3 scripts/capture-thumbs.py --workers 6
```

The script presses B/A automatically when a game's first screen is black (some
titles wait for a button). Two seeds cannot produce an emulator screenshot:
`box-stacker` and `atomic-puzzle-pack` hard-code the old devkit OLED pins
(CS 6 / RST 12) instead of the standard Arduboy pins. They are reported as
`blank` and the UI shows its generated placeholder instead.

`scripts/fetch-thumbs.py` remains a best-effort fallback that pulls artwork
from the upstream catalog; it can overwrite the emulator screenshots. Any
downloaded artwork remains local and is not committed.
