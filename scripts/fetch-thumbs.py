#!/usr/bin/env python3
from __future__ import annotations

import json
import sys
import urllib.request
from pathlib import Path

ROOT = Path(__file__).resolve().parents[1]
LIBRARY = ROOT / "library"
REPO_URL = "https://arduboy.ried.cl/repo.json"

ALIASES = {
    "nineteen43": "1943",
}

THUMB_NAMES = ("thumb.png", "thumb.jpg", "thumb.jpeg", "thumb.webp")


def image_extension(data: bytes) -> str | None:
    if data.startswith(b"\x89PNG\r\n\x1a\n"):
        return ".png"
    if data.startswith(b"\xff\xd8\xff"):
        return ".jpg"
    if data[:4] == b"RIFF" and data[8:12] == b"WEBP":
        return ".webp"
    return None


def fetch(url: str) -> bytes:
    request = urllib.request.Request(url, headers={"User-Agent": "arduboy-flash-station/0.1"})
    with urllib.request.urlopen(request, timeout=45) as response:
        return response.read()


def normalise(title: str) -> str:
    return "".join(ch for ch in title.lower() if ch.isalnum())


def index_items(items: list[dict]) -> tuple[dict[str, dict], dict[str, dict]]:
    by_title: dict[str, dict] = {}
    by_normalised: dict[str, dict] = {}
    for item in items:
        title = (item.get("title") or "").strip()
        if not title:
            continue
        by_title.setdefault(title.lower(), item)
        by_normalised.setdefault(normalise(title), item)
    return by_title, by_normalised


def seed_item(seed: dict, by_title: dict[str, dict], by_normalised: dict[str, dict]) -> dict | None:
    title = (seed.get("title") or "").strip()
    item = by_title.get(title.lower()) or by_normalised.get(normalise(title))
    if item:
        return item
    alias = ALIASES.get(seed.get("slug", ""))
    if alias:
        return by_title.get(alias.lower()) or by_normalised.get(normalise(alias))
    return None


def main() -> int:
    with urllib.request.urlopen(REPO_URL, timeout=45) as response:
        items = json.load(response).get("items", [])
    seeds = json.loads((ROOT / "catalog" / "seeds.json").read_text(encoding="utf-8"))
    by_title, by_normalised = index_items(items)

    saved = 0
    for seed in seeds:
        slug = seed.get("slug")
        title = seed.get("title", slug)
        if not isinstance(slug, str):
            continue
        item = seed_item(seed, by_title, by_normalised)
        if not item:
            print(f"skip {slug}: no catalog entry for {title!r}")
            continue
        url = item.get("banner")
        screenshots = item.get("screenshots") or []
        if screenshots:
            url = screenshots[0]
        if not url:
            print(f"skip {slug}: no image")
            continue
        try:
            data = fetch(url)
        except Exception as exc:
            print(f"skip {slug}: {exc}")
            continue
        extension = image_extension(data)
        if extension is None:
            print(f"skip {slug}: not an image")
            continue
        directory = LIBRARY / slug
        directory.mkdir(parents=True, exist_ok=True)
        for name in THUMB_NAMES:
            (directory / name).unlink(missing_ok=True)
        target = directory / f"thumb{extension}"
        target.write_bytes(data)
        print(f"ok {slug}: {target.relative_to(ROOT)} ({len(data)} bytes)")
        saved += 1

    print(f"\nSaved {saved} thumbnails.")
    return 0


if __name__ == "__main__":
    sys.exit(main())
