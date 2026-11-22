from __future__ import annotations

from dataclasses import dataclass
from pathlib import Path

FLASH_SIZE = 32768
PAGE_SIZE = 128
PAGE_COUNT = FLASH_SIZE // PAGE_SIZE
BOOTLOADER_START = 0x7000
BOOTLOADER_PAGE = BOOTLOADER_START // PAGE_SIZE


class HexError(Exception):
    def __init__(self, code: str, message: str, hint: str | None = None):
        self.code = code
        self.message = message
        self.hint = hint
        super().__init__(f"{code}: {message}")


@dataclass(frozen=True)
class Firmware:
    path: Path
    data: bytes
    used_pages: tuple[int, ...]
    data_bytes: int
    max_address: int


def load_ihex(path: str | Path) -> Firmware:
    source = Path(path)
    try:
        text = source.read_text(encoding="ascii")
    except FileNotFoundError as exc:
        raise HexError("HEX_BAD", f"file not found: {source}") from exc
    except (OSError, UnicodeDecodeError) as exc:
        raise HexError("HEX_BAD", f"cannot read {source}: {exc}") from exc

    data = bytearray(b"\xFF" * FLASH_SIZE)
    used_pages: set[int] = set()
    data_bytes = 0
    max_address = -1
    saw_eof = False

    for line_number, raw_line in enumerate(text.splitlines(), 1):
        line = raw_line.strip()
        if not line:
            continue
        if not line.startswith(":"):
            raise HexError(
                "HEX_BAD", f"line {line_number}: record does not start with ':'"
            )
        try:
            record = bytes.fromhex(line[1:])
        except ValueError as exc:
            raise HexError(
                "HEX_BAD", f"line {line_number}: invalid hexadecimal data"
            ) from exc
        if len(record) < 5 or len(record) != record[0] + 5:
            raise HexError(
                "HEX_BAD", f"line {line_number}: invalid record length"
            )
        if sum(record) & 0xFF:
            raise HexError(
                "HEX_BAD", f"line {line_number}: checksum mismatch"
            )

        count = record[0]
        address = (record[1] << 8) | record[2]
        record_type = record[3]
        payload = record[4 : 4 + count]

        if record_type == 0:
            if count == 0:
                continue
            end = address + count
            if end > FLASH_SIZE:
                raise HexError(
                    "HEX_TOO_BIG",
                    f"line {line_number}: data ends at 0x{end - 1:04X}, "
                    f"past the {FLASH_SIZE}-byte flash",
                )
            data[address:end] = payload
            data_bytes += count
            max_address = max(max_address, end - 1)
            for page in range(address // PAGE_SIZE, (end - 1) // PAGE_SIZE + 1):
                used_pages.add(page)
        elif record_type == 1:
            saw_eof = True
            break
        elif record_type in (2, 4):
            raise HexError(
                "HEX_BAD",
                f"line {line_number}: extended-address records are not supported",
            )
        elif record_type in (3, 5):
            continue
        else:
            raise HexError(
                "HEX_BAD", f"line {line_number}: unknown record type {record_type}"
            )

    if not saw_eof:
        raise HexError("HEX_BAD", "missing end-of-file record")
    if not used_pages:
        raise HexError("HEX_BAD", "no program data found")

    bootloader_pages = [page for page in used_pages if page >= BOOTLOADER_PAGE]
    if bootloader_pages:
        first = min(bootloader_pages)
        raise HexError(
            "HEX_TOO_BIG",
            f"image touches the Caterina bootloader at 0x{first * PAGE_SIZE:04X}; "
            f"maximum program address is 0x{BOOTLOADER_START - 1:04X}",
            "Rebuild the game without bootloader data or choose a build that fits "
            "in 28672 bytes.",
        )

    return Firmware(
        path=source,
        data=bytes(data),
        used_pages=tuple(sorted(used_pages)),
        data_bytes=data_bytes,
        max_address=max_address,
    )
