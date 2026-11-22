# Troubleshooting

## UI not reachable

```bash
docker compose ps
docker compose logs --tail=100 app
curl -kfsS https://127.0.0.1:4900/api/games || curl -fsS http://127.0.0.1:4900/api/games
```

Check the host firewall and that port 4900 is not already in use.

## `NO_DEVICE`

The picker was cancelled or no matching port was selected. Click **Upload** and
choose the device in the Chrome prompt.

Confirm the page is `https://` or `localhost`. Web Serial is not exposed on a
plain LAN `http://` origin, and the board must be attached to this computer.

## `PORT_BUSY`

Close any other tab, IDE, or serial monitor that holds the port, then click
**Upload** and re-select the device. On Linux/ChromeOS, also check that the user
can access the USB device.

## `BOOTLOADER_TIMEOUT`

The board resets into the bootloader and Chrome needs to be told which port to
use. Click **Select bootloader & flash** (or **Enter bootloader again** if the
8-second bootloader window already closed) and pick the bootloader entry. No
reset-button press is required.

If the picker stays empty, check the cable, USB port, and power.

## `WEB_SERIAL_UNAVAILABLE`

- Use desktop Chrome or Edge. Firefox, Safari, and mobile browsers have no Web
  Serial API.
- Open the page over HTTPS or `localhost`. A plain `http://<lan-ip>:4900`
  origin is not a secure context.
- If Chrome warns about the certificate, trust `ops/certs/ca.crt`, restart
  Chrome, and reload.

## `HEX_TOO_BIG`

The image overlaps the Caterina bootloader or exceeds the target limit. Rebuild
with the target defaults; the flasher refuses images at or above `0x7000`.

## Build failed

The UI streams the compiler log. Full logs are in
`library/<slug>/builds/<options_hash>/build.log`; summaries are in
`library/build-failures.json`. To retry:

```bash
docker compose run --rm app python scripts/build-catalog.py --only <slug> --force
```

## Reset settings

Use **Settings > Reset to target**, or:

```bash
curl --cacert ops/certs/ca.crt -X POST https://<lan-ip>:4900/api/settings/reset
```

On a client without the CA file, use `curl -k ...` or the plain-HTTP URL when TLS
is not configured.
