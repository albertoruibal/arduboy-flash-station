# Setup and operation

## Requirements

- Linux host with Docker Engine and Docker Compose v2.
- A homemade Arduboy-compatible device.
- Desktop Chrome or Edge on the computer with the device attached.
- A secure context for Web Serial: HTTPS or `localhost`.
- No Arduino IDE is required. Close any IDE or serial monitor that holds the
  port.

The Compose service runs as UID/GID `1000:1000`. If your user differs, edit
`user:` in `compose.yaml` or adjust ownership of the bind-mounted directories:

```bash
mkdir -p library tools/ArduinoSketch web/vendor/ardens ops/certs
```

The repository already includes `.gitkeep` placeholders for these directories.

## Clone and start

```bash
git clone <repository-url> arduboy-flash-station
cd arduboy-flash-station
```

### Optional emulator assets

```bash
./scripts/vendor-ardens.sh
```

This downloads the pinned Ardens WASM player, verifies its checksum, and stores
it under `web/vendor/ardens/`. The directory is gitignored. Skip this step if
you do not need the in-browser preview; building and flashing still work.

Requires `curl`, `unzip`, and `sha256sum` on the host.

### Build and run

```bash
docker compose build
docker compose up -d
```

## HTTPS and certificate trust

```bash
./scripts/gen-cert.sh --ip <lan-ip>
docker compose up -d --force-recreate
```

The script writes `ops/certs/ca.crt`, `server.crt`, and `server.key`. The
certificate SAN includes the LAN IP, the hostname, `127.0.0.1`, and `localhost`.
Compose mounts the directory read-only into the container.

Trust `ca.crt` on each client, restart the browser, and open:

```text
https://<lan-ip>:4900/
```

Trusting the CA once per client:

- **Linux (Chrome/Chromium):**

  ```bash
  sudo cp ops/certs/ca.crt /usr/local/share/ca-certificates/arduboy-flash-station.crt
  sudo update-ca-certificates
  ```

  Some Chromium builds use NSS instead:

  ```bash
  certutil -d sql:$HOME/.pki/nssdb -A -t "C,," \
    -n "Arduboy Flash Station CA" -i ops/certs/ca.crt
  ```

- **macOS:** import `ops/certs/ca.crt` into Keychain Access (System), open it,
  and set **Always Trust**.
- **Windows:** import `ops/certs/ca.crt` into **Trusted Root Certification
  Authorities** with `certmgr.msc` or `Import-Certificate`.

Without certificates the app falls back to plain HTTP. Browsing and building
work, but a plain LAN IP is not a secure context, so Web Serial is unavailable.

## Useful commands

```bash
docker compose ps
docker compose logs --tail=100 app
docker compose restart app
docker compose down
```

After changing `server/`, `scripts/`, or `web/`, restart the container. Rebuild
the image after changing `requirements.txt` or the toolchain:

```bash
docker compose build
docker compose up -d
```

The container binds `0.0.0.0:4900` and uses `restart: unless-stopped`. The UI is
LAN-trusted and has no authentication; do not expose it to the internet.

## Autostart with systemd

A user unit is provided at `ops/arduboy-flash-station.service`. It wraps
`docker compose up -d`; Docker's `restart: unless-stopped` policy handles
container crashes.

The unit contains `/path/to/arduboy-flash-station` as a placeholder. From the
repository root, substitute your checkout path while installing it:

```bash
mkdir -p ~/.config/systemd/user
STATION_DIR="$PWD"
sed "s#/path/to/arduboy-flash-station#${STATION_DIR}#g" \
  ops/arduboy-flash-station.service \
  > ~/.config/systemd/user/arduboy-flash-station.service
systemctl --user daemon-reload
systemctl --user enable --now arduboy-flash-station.service
loginctl enable-linger "$USER"
```

If you prefer to edit the unit manually, copy it first and replace the
placeholder path:

```bash
cp ops/arduboy-flash-station.service ~/.config/systemd/user/
```

```bash
systemctl --user status arduboy-flash-station.service
journalctl --user -u arduboy-flash-station.service -n 50
```
