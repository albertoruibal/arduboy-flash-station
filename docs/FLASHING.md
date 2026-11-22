# Browser flashing

Flashing is browser-only. The server never opens or writes to the USB device.

## Requirements

- Desktop Chrome or Edge. Firefox, Safari, and mobile browsers do not expose the
  Web Serial API.
- A secure context: `https://...` or `http://localhost`. A plain
  `http://<lan-ip>:4900` is not a secure context, so `navigator.serial` is
  unavailable there.
- The device plugged into the same computer that is running the browser.
- A build compatible with the currently validated upload profile.

## Flow

1. Build a compatible game.
2. Click **Upload**.
3. If the board is already in its bootloader, Chrome's picker lists it and
   flashing starts.
4. If the board is running a sketch, the flasher sends the 1200-baud touch and
   then opens the picker for the Caterina bootloader (`2341:0036`). Select the
   bootloader entry to continue.
5. If Chrome refuses a picker that follows the reset in the same click, the panel
   shows **Select bootloader & flash** for a fresh click. On the first run Chrome
   may also ask for the sketch port first; that grant is reused on later uploads.
6. If the bootloader was missed (it waits about 8 seconds), use **Enter
   bootloader again** to repeat the touch and selection. No reset-button press is
   needed.
7. The flasher writes only the pages used by the image, verifies them by reading
   them back, and refuses any image that overlaps the Caterina bootloader
   (`>= 0x7000`).

## Why port selection is sometimes required

Web Serial permissions are keyed by USB vendor/product/serial. The Arduboy
sketch exposes a serial string, so Chrome can keep its grant. The Caterina
bootloader has no USB serial descriptor, so on Linux and macOS Chrome stores the
bootloader grant only for the current connection and revokes it when the device
re-enumerates. On Windows Chrome keys the grant on the Windows device instance
ID, so the bootloader can be reused across flashes.

The flasher adapts to the grants it already has: a granted bootloader is used
immediately; a granted sketch is touched without a picker; when nothing is
granted it asks for the sketch and then the bootloader.

The device badge only sees ports this origin has already been granted (Web
Serial does not enumerate ungranted devices). "No device" therefore means "no
granted port", not necessarily "nothing is plugged in".

## Flashing errors

See [Troubleshooting](TROUBLESHOOTING.md) for `NO_DEVICE`, `PORT_BUSY`,
`BOOTLOADER_TIMEOUT`, `WEB_SERIAL_UNAVAILABLE`, `HEX_TOO_BIG`, and related
errors.
