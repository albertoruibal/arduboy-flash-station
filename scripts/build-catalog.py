#!/usr/bin/env python3
from __future__ import annotations

import argparse
import asyncio
import sys
from pathlib import Path

sys.path.insert(0, str(Path(__file__).resolve().parents[1]))

from server import builder


def parse_args() -> argparse.Namespace:
    parser = argparse.ArgumentParser(
        description="Build the curated Arduboy catalog with the saved settings.",
    )
    parser.add_argument(
        "--only",
        help="comma-separated slugs to build instead of the whole catalog",
    )
    parser.add_argument(
        "--force",
        action="store_true",
        help="rebuild even when a matching cached build exists",
    )
    return parser.parse_args()


def progress(line: str) -> None:
    if line.startswith(
        ("Compiling ", "Downloading ", "Fetching ", "Build complete", "Using cached")
    ):
        print(f"  {line}", flush=True)


async def run(only: set[str] | None, force: bool) -> int:
    seeds = builder.load_seeds()
    if only:
        seeds = [seed for seed in seeds if seed["slug"] in only]
    if not seeds:
        print("No seeds selected.", file=sys.stderr)
        return 1

    succeeded = 0
    failed = 0
    for index, seed in enumerate(seeds, 1):
        print(f"[{index}/{len(seeds)}] {seed['slug']}: {seed['title']}", flush=True)
        try:
            result = await builder.build_game(seed, force=force, on_line=progress)
            status = "cached" if result.get("cached") else "built"
            print(
                f"  OK ({status}) {result['hex_path']} "
                f"{result['program_bytes']} bytes",
                flush=True,
            )
            succeeded += 1
        except builder.BuildError as exc:
            failed += 1
            print(f"  FAILED {exc.code}: {exc.message}", flush=True)
            if exc.log_path:
                print(f"  log: {exc.log_path}", flush=True)
        except Exception as exc:
            failed += 1
            print(f"  FAILED INTERNAL: {exc}", flush=True)

    builder.rebuild_index()
    print(f"\nSummary: {succeeded} succeeded, {failed} failed")
    print(f"Index: {builder.INDEX_PATH}")
    print(f"Failures: {builder.FAILURES_PATH}")
    return 0 if succeeded else 1


def main() -> int:
    args = parse_args()
    only = None
    if args.only:
        only = {item.strip() for item in args.only.split(",") if item.strip()}
    return asyncio.run(run(only, args.force))


if __name__ == "__main__":
    raise SystemExit(main())
