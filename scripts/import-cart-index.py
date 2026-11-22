#!/usr/bin/env python3
"""Import target-compatible games from the Arduboy cart-builder index.

The cart-builder index is a list of prebuilt cart payloads, not a source
catalog.  This tool resolves the source-backed, non-FX, target-sized entries to
a git repo + pinned commit + sketch directory, compiles each one with the same
builder the app uses, and merges the games that build into catalog/seeds.json.

FX entries (Data/Save payloads) and oversized entries are skipped: this station
targets a stock Leonardo with no external SPI flash.

Run it inside the app container so the Arduboy toolchain is available:

    docker compose exec -T app python scripts/import-cart-index.py --apply

Use --dry-run to only resolve sources and print the candidate table.
"""

from __future__ import annotations

import argparse
import asyncio
import csv
import io
import json
import re
import subprocess
import sys
import unicodedata
import urllib.request
from concurrent.futures import ThreadPoolExecutor, as_completed
from pathlib import Path
from urllib.parse import urlparse

sys.path.insert(0, str(Path(__file__).resolve().parents[1]))

from server import builder

DEFAULT_INDEX = "https://www.bloggingadeadhorse.com/cart/Cart_GetList.php?listId=1&filename=file"
CART_BASE = "https://www.bloggingadeadhorse.com/cart/"
MAX_SIZE = 28672  # 32 KiB flash minus the 4 KiB Caterina bootloader
CATEGORY_NAMES = {
    "0": "Bootloader",
    "1": "Action",
    "2": "Adventure",
    "3": "Arcade",
    "4": "Runner",
    "5": "Game And Watch",
    "6": "Platformer",
    "7": "Strategy",
    "8": "Puzzle",
    "9": "Skill",
    "10": "Tabletop",
    "11": "Racing",
    "12": "RPG",
    "13": "Shooter",
    "14": "Sports",
    "15": "Music",
    "16": "Multi",
    "17": "Application",
    "18": "Tools",
    "19": "Science",
    "20": "Spare",
}
FX_RE = re.compile(r'#include\s*[<"]ArduboyFX|\bFX::')
SOURCE_OVERRIDES = {
    # Upstream repos deleted; ArduboyCollection mirrors are the maintained copies.
    "Pocket Othello": "https://github.com/ArduboyCollection/pocket_othello",
    "Screen Saver": "https://github.com/ArduboyCollection/arduboy-moire",
}
# No Arduino sketch: PlatformIO/Makefile projects, zip-only repos, deleted repos.
SKIP_TITLES = {
    "Ardu-EZ Button",
    "Flappy Birdie",
    "German Whist",
    "Little Rook Chess",
    "Resistor Colour Calculator",
    "Rift",
    "Tiny 2048",
    "Tiny Asteroids",
    "Tiny Depth",
    "Tiny Digital Invader",
    "Tiny NS-Tower",
    "Tiny SQuest",
    "Tiny Sokoban",
}


def title_key(text: str) -> str:
    return re.sub(r"[^a-z0-9]", "", text.lower())


def slugify(text: str) -> str:
    ascii_text = unicodedata.normalize("NFKD", text).encode("ascii", "ignore").decode()
    slug = re.sub(r"[^a-z0-9]+", "-", ascii_text.lower()).strip("-")
    slug = slug[:64].strip("-")
    if not slug or not slug[0].isalnum():
        slug = ("game-" + slug)[:64].strip("-")
    return slug or "game"


def parse_source(raw: str) -> dict | None:
    token = raw.strip().split()[0] if raw.strip() else ""
    parsed = urlparse(token)
    if parsed.hostname not in builder.ALLOWED_SOURCE_HOSTS:
        return None
    parts = [part for part in parsed.path.split("/") if part]
    if len(parts) < 2:
        return None
    owner, repo = parts[0], parts[1]
    if repo.endswith(".git"):
        repo = repo[:-4]
    repo_url = f"https://{parsed.hostname}/{owner}/{repo}"
    ref = None
    subpath = None
    rest = parts[2:]
    if parsed.hostname == "gitlab.com" and rest and rest[0] == "-":
        rest = rest[1:]
    if len(rest) >= 2 and rest[0] in {"tree", "blob"}:
        ref = rest[1]
        path = "/".join(rest[2:])
        if rest[0] == "blob" and path.lower().endswith(".ino"):
            parent = Path(path).parent
            subpath = None if parent == Path(".") else str(parent)
        else:
            subpath = path or None
    elif len(rest) >= 3 and rest[0] == "releases" and rest[1] == "tag":
        ref = rest[2]
    elif len(rest) >= 2 and rest[0] == "commit":
        ref = rest[1]
    elif rest and rest[0] in {"releases", "tags"}:
        ref = None
    elif rest:
        return None
    pinned = None
    if ref and re.fullmatch(r"[0-9a-fA-F]{40}", ref):
        pinned = ref.lower()
        ref = None
    if subpath and (".." in Path(subpath).parts or Path(subpath).is_absolute()):
        return None
    return {"repo_url": repo_url, "ref": ref, "subpath": subpath, "pinned": pinned}


def repo_name(repo_url: str) -> str:
    return builder.repo_name(repo_url)


def repo_key(repo_url: str) -> str:
    return repo_url.lower().removesuffix(".git").rstrip("/")


def run_git(args: list[str], timeout: int = 300) -> subprocess.CompletedProcess:
    return subprocess.run(
        ["git", *args], capture_output=True, text=True, timeout=timeout
    )


def fetch_index(url: str) -> list[dict[str, str]]:
    request = urllib.request.Request(url, headers={"User-Agent": "arduboy-flash-station"})
    with urllib.request.urlopen(request, timeout=60) as response:
        payload = response.read().decode("utf-8", errors="replace")
    return list(csv.DictReader(io.StringIO(payload), delimiter=";"))


def select_candidates(
    rows: list[dict[str, str]], seeds: list[dict], max_size: int
) -> tuple[list[dict], list[dict]]:
    games = [row for row in rows if (row.get("Hex") or "").strip()]
    seed_repos = {repo_key(seed["source_url"]) for seed in seeds}
    seed_titles = {title_key(seed["title"]) for seed in seeds}
    seed_stems = {repo_name(seed["source_url"]) for seed in seeds}
    candidates: list[dict] = []
    rejected: list[dict] = []
    seen_titles: set[str] = set()
    seen_repos: set[str] = set()
    for row in games:
        title = (row.get("Title") or "").strip()
        source = SOURCE_OVERRIDES.get(title, (row.get("Source") or "").strip())
        reason = None
        try:
            size = int((row.get("Size") or "0").strip() or 0)
        except ValueError:
            size = 0
        if title in SKIP_TITLES:
            reason = "no Arduino sketch source"
        elif (row.get("Data") or "").strip() or (row.get("Save") or "").strip():
            reason = "FX data/save payload"
        elif size > max_size:
            reason = f"too big for non-FX target ({size} > {max_size})"
        else:
            parsed = parse_source(source) if source else None
            if parsed is None:
                reason = "no cloneable github/gitlab source"
            elif repo_key(parsed["repo_url"]) in seed_repos:
                reason = "repository already in catalog"
            elif title_key(title) in seed_titles:
                reason = "game already in catalog"
            elif title_key(title) in seen_titles:
                reason = "duplicate title in index"
            elif repo_key(parsed["repo_url"]) in seen_repos:
                reason = "duplicate repository in index"
            elif repo_name(parsed["repo_url"]) in seed_stems:
                reason = "checkout directory collides with existing seed"
        if reason:
            rejected.append({"title": title, "source": source, "reason": reason})
            continue
        seen_titles.add(title_key(title))
        seen_repos.add(repo_key(parsed["repo_url"]))
        candidates.append({"row": row, "parsed": parsed, "size": size})
    return candidates, rejected


def find_sketch(
    directory: Path, title: str, subpath: str | None
) -> tuple[Path | None, str | None]:
    def pick(dirs: list[Path]) -> Path:
        if len(dirs) == 1:
            return dirs[0]
        wanted = title_key(title)
        scored = []
        for where in dirs:
            rel = where.relative_to(directory)
            names = title_key(str(rel)) + " " + " ".join(
                title_key(path.stem) for path in where.glob("*.ino")
            )
            score = (10 if wanted and wanted in names else 0) - len(rel.parts)
            scored.append((score, where))
        return max(scored, key=lambda item: item[0])[1]

    if subpath:
        where = directory / subpath
        if where.is_file() and where.suffix.lower() == ".ino":
            where = where.parent
        if not where.is_dir():
            return None, f"subpath missing: {subpath}"
        direct = sorted(where.glob("*.ino"))
        if direct:
            return where, None
        nested = sorted({path.parent for path in where.rglob("*.ino") if ".git" not in path.parts})
        if not nested:
            return None, f"no .ino under subpath: {subpath}"
        return pick(nested), None
    all_sketches = sorted({path.parent for path in directory.rglob("*.ino") if ".git" not in path.parts})
    if not all_sketches:
        return None, "no .ino files"
    return pick(all_sketches), None


def uses_fx(sketch: Path) -> bool:
    for path in sketch.rglob("*"):
        if path.suffix.lower() not in {".ino", ".h", ".hpp", ".cpp", ".c"} or not path.is_file():
            continue
        try:
            text = path.read_text(encoding="utf-8", errors="ignore")
        except OSError:
            continue
        if FX_RE.search(text):
            return True
    return False


def discover(item: dict) -> dict:
    parsed = item["parsed"]
    row = item["row"]
    title = row["Title"].strip()
    directory = builder.SKETCH_ROOT / repo_name(parsed["repo_url"])
    result = {
        "title": title,
        "source": parsed["repo_url"],
        "checkout": str(directory),
        "ok": False,
    }
    if not (directory / ".git").exists():
        if directory.exists():
            subprocess.run(["rm", "-rf", str(directory)], check=False)
        command = ["clone", "--depth", "1", "--no-tags"]
        if parsed["ref"]:
            command += ["--branch", parsed["ref"]]
        command += [parsed["repo_url"], str(directory)]
        completed = run_git(command)
        if completed.returncode != 0:
            tail = (completed.stderr.strip().splitlines() or [""])[-1]
            result["reason"] = f"clone failed: {tail}"
            return result
    if parsed["pinned"]:
        head = run_git(["-C", str(directory), "rev-parse", "HEAD"]).stdout.strip()
        if head != parsed["pinned"]:
            fetched = run_git(
                ["-C", str(directory), "fetch", "--depth", "1", "--no-tags", "origin", parsed["pinned"]]
            )
            if fetched.returncode != 0:
                result["reason"] = "cannot fetch pinned commit"
                return result
            run_git(["-C", str(directory), "checkout", "--detach", "--force", parsed["pinned"]])
    commit = run_git(["-C", str(directory), "rev-parse", "HEAD"]).stdout.strip()
    if not re.fullmatch(r"[0-9a-f]{40}", commit):
        result["reason"] = "cannot resolve commit"
        return result
    result["commit"] = commit
    commit_date = run_git(
        ["-C", str(directory), "show", "-s", "--format=%cI", commit]
    ).stdout.strip()
    result["commit_date"] = commit_date
    sketch, error = find_sketch(directory, title, parsed["subpath"])
    if error:
        result["reason"] = error
        return result
    if uses_fx(sketch):
        result["reason"] = "sketch references ArduboyFX"
        return result
    relative = sketch.relative_to(directory)
    result.update(
        {
            "ok": True,
            "sketch_subdir": "." if relative == Path(".") else relative.as_posix(),
        }
    )
    return result


def build_seed(discovered: dict, row: dict, size: int, slug: str) -> dict:
    notes = (row.get("Description") or "").strip().replace("\n", " ")
    if len(notes) > 200:
        notes = notes[:197].rstrip() + "..."
    return {
        "slug": slug,
        "title": row["Title"].strip(),
        "author": (row.get("Developer") or "").strip() or "Unknown",
        "source_url": discovered["source"],
        "commit": discovered["commit"],
        "commit_date": discovered.get("commit_date", ""),
        "sketch_subdir": discovered["sketch_subdir"],
        "category": CATEGORY_NAMES.get((row.get("CategoryID") or "").strip(), "Other"),
        "license": "Unknown",
        "notes": notes or f"Arduboy cart index entry ({(row.get('Version') or '').strip() or 'unknown version'}).",
    }


def clean_failed_artifacts(slug: str) -> None:
    import shutil

    shutil.rmtree(builder.LIBRARY / slug, ignore_errors=True)
    failures = builder._read_json(builder.FAILURES_PATH, [])
    if isinstance(failures, list):
        builder._write_json(
            builder.FAILURES_PATH,
            [entry for entry in failures if not (isinstance(entry, dict) and entry.get("slug") == slug)],
        )


def write_seeds(seeds: list[dict]) -> None:
    temporary = builder.SEEDS_PATH.with_suffix(".json.tmp")
    temporary.write_text(json.dumps(seeds, indent=2) + "\n", encoding="utf-8")
    temporary.replace(builder.SEEDS_PATH)


def fetch_thumb(image_path: str, destination: Path) -> bool:
    if not image_path:
        return False
    request = urllib.request.Request(
        f"{CART_BASE}{image_path.lstrip('/')}",
        headers={"User-Agent": "arduboy-flash-station"},
    )
    try:
        with urllib.request.urlopen(request, timeout=30) as response:
            data = response.read()
    except OSError:
        return False
    if not data.startswith(b"\x89PNG\r\n\x1a\n"):
        return False
    destination.parent.mkdir(parents=True, exist_ok=True)
    destination.write_bytes(data)
    return True


def refresh_thumbs(rows: list[dict[str, str]], seeds: list[dict]) -> int:
    by_title = {title_key(row.get("Title", "")): row for row in rows}
    saved = 0
    for seed in seeds:
        target = builder.LIBRARY / seed["slug"] / "thumb.png"
        if target.exists():
            continue
        row = by_title.get(title_key(seed["title"]))
        if not row:
            continue
        if fetch_thumb((row.get("Image") or "").strip(), target):
            saved += 1
            print(f"thumb {seed['slug']}", flush=True)
    return saved


async def main() -> int:
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("--index-url", default=DEFAULT_INDEX)
    parser.add_argument("--max-size", type=int, default=MAX_SIZE)
    parser.add_argument("--only", help="comma-separated titles or slugs")
    parser.add_argument("--limit", type=int, help="stop after N candidates")
    parser.add_argument("--workers", type=int, default=4, help="parallel source resolutions")
    parser.add_argument("--dry-run", action="store_true", help="resolve sources but do not build")
    parser.add_argument("--apply", action="store_true", help="write accepted games to catalog/seeds.json")
    parser.add_argument("--force", action="store_true", help="recompile cached builds")
    parser.add_argument("--thumbs", action="store_true", help="fetch cart screenshots for accepted games")
    parser.add_argument(
        "--thumbs-only",
        action="store_true",
        help="only fetch missing thumbnails for seeds already in the catalog",
    )
    parser.add_argument("--report", help="write a JSON report to this path")
    args = parser.parse_args()

    rows = fetch_index(args.index_url)
    seeds = builder.load_seeds()
    if args.thumbs_only:
        saved = refresh_thumbs(rows, seeds)
        print(f"Fetched {saved} thumbnails.")
        return 0
    candidates, rejected = select_candidates(rows, seeds, args.max_size)
    if args.only:
        wanted = {part.strip().lower() for part in args.only.split(",") if part.strip()}
        candidates = [
            item
            for item in candidates
            if item["row"]["Title"].strip().lower() in wanted
            or slugify(item["row"]["Title"]) in wanted
        ]
    if args.limit:
        candidates = candidates[: args.limit]
    print(
        f"index rows: {len(rows)}  catalog seeds: {len(seeds)}  "
        f"candidates: {len(candidates)}  skipped: {len(rejected)}",
        flush=True,
    )

    resolved: list[dict] = []
    with ThreadPoolExecutor(max_workers=max(1, args.workers)) as pool:
        futures = {pool.submit(discover, item): item for item in candidates}
        for index, future in enumerate(as_completed(futures), 1):
            item = futures[future]
            result = future.result()
            result["size"] = item["size"]
            resolved.append(result)
            state = "OK " if result.get("ok") else "ERR"
            print(
                f"[{index:3}/{len(candidates)}] {state} {result['title'][:28]:28} "
                f"{result.get('sketch_subdir', ''):36} {result.get('reason', '')}",
                flush=True,
            )
    resolved.sort(key=lambda entry: entry["title"].lower())

    accepted: list[dict] = []
    failed: list[dict] = []
    used_slugs = {seed["slug"] for seed in seeds}
    for result in resolved:
        row = next(item["row"] for item in candidates if item["row"]["Title"].strip() == result["title"])
        size = result["size"]
        if not result.get("ok"):
            failed.append({"title": result["title"], "source": result["source"], "reason": result["reason"]})
            continue
        base = slugify(result["title"])
        slug = base
        suffix = 2
        while slug in used_slugs:
            slug = f"{base[:60]}-{suffix}"
            suffix += 1
        seed = build_seed(result, row, size, slug)
        if args.dry_run:
            accepted.append(seed)
            continue
        print(f"BUILD {seed['slug']}: {seed['title']} ({seed['sketch_subdir']})", flush=True)
        try:
            built = await builder.build_game(seed, builder.load_settings(), force=args.force)
        except builder.BuildError as exc:
            failed.append(
                {
                    "title": seed["title"],
                    "source": seed["source_url"],
                    "reason": f"{exc.code}: {exc.message}",
                }
            )
            clean_failed_artifacts(seed["slug"])
            print(f"  FAILED {exc.code}: {exc.message}", flush=True)
            continue
        accepted.append(seed)
        used_slugs.add(slug)
        print(f"  OK {built['program_bytes']} bytes max {built['max_address']}", flush=True)

    if args.thumbs and accepted:
        print(f"Fetched {refresh_thumbs(rows, accepted)} thumbnails.")

    if args.dry_run:
        print(json.dumps({entry["slug"]: entry for entry in accepted}, indent=2))
    elif args.apply:
        merged = seeds + sorted(accepted, key=lambda entry: entry["title"].lower())
        write_seeds(merged)
        builder.rebuild_index()
        print(f"\nAdded {len(accepted)} games to {builder.SEEDS_PATH} (now {len(merged)} seeds).")
    else:
        print(f"\nBuilt {len(accepted)} games; rerun with --apply to add them to the catalog.")

    if args.report:
        report = {
            "index_url": args.index_url,
            "candidates": len(candidates),
            "added": accepted,
            "failed": failed,
            "rejected": rejected,
        }
        Path(args.report).write_text(json.dumps(report, indent=2) + "\n", encoding="utf-8")
        print(f"Report: {args.report}")
    print(f"\nOK {len(accepted)} / {len(resolved)} resolved candidates; failed {len(failed)}.")
    if failed:
        print("Failures:")
        for entry in failed:
            print(f"  - {entry['title']}: {entry['reason']}")
    return 0


if __name__ == "__main__":
    sys.exit(asyncio.run(main()))
