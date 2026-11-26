from __future__ import annotations

import asyncio
import os
import sys
from pathlib import Path

from server import builder

CAPTURE_SCRIPT = builder.ROOT / "scripts" / "capture-thumbs.py"
VENDOR_ASSETS = builder.ROOT / "web" / "vendor" / "ardens"
CAPTURE_WORKERS = int(os.environ.get("ARDUBOY_CAPTURE_WORKERS", "2"))


class BatchManager:
    """Build every catalog seed in sequence, then capture catalog screenshots.

    The batch reserves the same single-operation slot as interactive builds so
    the two kinds of job can never run at the same time.
    """

    def __init__(self, build_manager: builder.BuildManager) -> None:
        self.build_manager = build_manager
        self.jobs: dict[str, dict] = {}

    def start(self, force: bool = False, screenshots: bool = True) -> dict:
        if self.build_manager.busy:
            raise builder.BuildError("BUILD_IN_PROGRESS", "another build is already running")
        seeds = builder.load_seeds()
        job_id = "batch-" + os.urandom(6).hex()
        job = {
            "id": job_id,
            "kind": "batch",
            "slug": None,
            "title": "All games",
            "options": None,
            "status": "running",
            "lines": [],
            "result": None,
            "error": None,
            "created_at": builder.utc_now(),
            "finished_at": None,
            "force": force,
            "screenshots": screenshots,
            "progress": {
                "phase": "starting",
                "index": 0,
                "total": len(seeds),
                "built": 0,
                "cached": 0,
                "failed": 0,
            },
        }
        self.jobs[job_id] = job
        self.build_manager.busy = True
        asyncio.create_task(self._run(job, force, screenshots))
        return job

    def get(self, job_id: str) -> dict | None:
        return self.jobs.get(job_id)

    async def _run(self, job: dict, force: bool, screenshots: bool) -> None:
        seeds = builder.load_seeds()
        total = len(seeds)
        built = cached = failed = 0
        capture_slugs: list[str] = []
        failures: list[dict] = []

        def log(line: str) -> None:
            job["lines"].append(line)

        try:
            log(
                f"Building {total} game(s) with saved settings"
                + (" (forced rebuild)" if force else " (cached builds reused)")
            )
            for index, seed in enumerate(seeds, 1):
                job["progress"] = {
                    "phase": "building",
                    "index": index,
                    "total": total,
                    "slug": seed["slug"],
                    "title": seed["title"],
                    "built": built,
                    "cached": cached,
                    "failed": failed,
                }
                log(f"[{index}/{total}] {seed['title']} ({seed['slug']})")
                try:
                    result = await builder.build_game(seed, force=force, on_line=log)
                except builder.BuildError as exc:
                    failed += 1
                    failures.append(
                        {
                            "slug": seed["slug"],
                            "title": seed["title"],
                            "code": exc.code,
                            "message": exc.message,
                        }
                    )
                    log(f"FAILED {seed['slug']}: {exc.code}: {exc.message}")
                    continue
                except Exception as exc:  # pragma: no cover - defensive
                    failed += 1
                    failures.append(
                        {
                            "slug": seed["slug"],
                            "title": seed["title"],
                            "code": "BUILD_FAILED",
                            "message": str(exc),
                        }
                    )
                    log(f"FAILED {seed['slug']}: {exc}")
                    continue

                if result.get("cached"):
                    cached += 1
                else:
                    built += 1
                if result.get("target_compatible"):
                    capture_slugs.append(seed["slug"])

            job["progress"] = {
                "phase": "screenshots",
                "index": total,
                "total": len(capture_slugs),
                "done": 0,
                "slug": None,
                "title": None,
                "built": built,
                "cached": cached,
                "failed": failed,
            }
            capture = await self._capture(job, capture_slugs, screenshots)
            job["result"] = {
                "total": total,
                "built": built,
                "cached": cached,
                "failed": failed,
                "failures": failures,
                "capture": capture,
            }
            job["progress"] = {
                **job["progress"],
                "phase": "complete",
                "done": (
                    capture.get("captured", 0)
                    + capture.get("skipped", 0)
                    + capture.get("failed", 0)
                ),
            }
            job["status"] = "success"
            log(
                "Build all complete: "
                f"{built} built, {cached} cached, {failed} failed"
                + self._capture_suffix(capture)
            )
        except Exception as exc:  # pragma: no cover - defensive
            job["error"] = {"code": "BATCH_FAILED", "message": str(exc), "log_path": None}
            job["status"] = "failed"
            log(f"Batch failed: {exc}")
        finally:
            job["finished_at"] = builder.utc_now()
            self.build_manager.busy = False

    async def _capture(self, job: dict, slugs: list[str], enabled: bool) -> dict:
        if not enabled:
            job["lines"].append("Screenshots disabled; skipping capture.")
            return {"enabled": False, "captured": 0, "skipped": 0, "failed": 0}
        if not slugs:
            job["lines"].append(
                "No target-compatible (Leonardo + SH1106) builds were produced; "
                "skipping screenshots."
            )
            return {
                "enabled": True,
                "captured": 0,
                "skipped": 0,
                "failed": 0,
                "error": "no target-compatible builds",
            }
        if not CAPTURE_SCRIPT.is_file():
            job["lines"].append(f"Screenshot script missing: {CAPTURE_SCRIPT}")
            return {
                "enabled": True,
                "captured": 0,
                "skipped": 0,
                "failed": 0,
                "error": "capture script missing",
            }
        if not (VENDOR_ASSETS / "ArdensPlayer.js").is_file() or not (
            VENDOR_ASSETS / "ArdensPlayer.wasm"
        ).is_file():
            job["lines"].append(
                "Ardens assets missing in web/vendor/ardens; "
                "run scripts/vendor-ardens.sh before capturing screenshots."
            )
            return {
                "enabled": True,
                "captured": 0,
                "skipped": 0,
                "failed": 0,
                "error": "Ardens assets missing",
            }

        command = [
            sys.executable,
            str(CAPTURE_SCRIPT),
            "--only",
            ",".join(slugs),
            "--workers",
            str(max(1, CAPTURE_WORKERS)),
        ]
        job["lines"].append(
            f"Capturing screenshots for {len(slugs)} target-compatible build(s)..."
        )
        process = await asyncio.create_subprocess_exec(
            *command,
            stdout=asyncio.subprocess.PIPE,
            stderr=asyncio.subprocess.STDOUT,
            cwd=str(builder.ROOT),
            env={**os.environ, "PYTHONUNBUFFERED": "1"},
        )
        captured = skipped = failed = 0
        assert process.stdout is not None
        while True:
            raw = await process.stdout.readline()
            if not raw:
                break
            line = raw.decode("utf-8", "replace").rstrip()
            job["lines"].append(line)
            marker = line.split("] ", 1)[-1]
            if marker.startswith("ok "):
                captured += 1
            elif marker.startswith("skip "):
                skipped += 1
            elif marker.startswith(("FAIL ", "blank ")):
                failed += 1
            if line.startswith("Capturing "):
                job["progress"] = {**job["progress"], "done": 0}
            elif marker.startswith(("ok ", "skip ", "FAIL ", "blank ")):
                job["progress"] = {
                    **job["progress"],
                    "done": captured + skipped + failed,
                }
        returncode = await process.wait()
        if returncode != 0 and not (captured or skipped or failed):
            job["lines"].append(f"Screenshot capture exited with status {returncode}.")
        return {
            "enabled": True,
            "returncode": returncode,
            "captured": captured,
            "skipped": skipped,
            "failed": failed,
        }

    @staticmethod
    def _capture_suffix(capture: dict) -> str:
        if not capture.get("enabled"):
            return ""
        if capture.get("error"):
            return f"; screenshots skipped ({capture['error']})"
        return (
            "; screenshots: "
            f"{capture.get('captured', 0)} captured, "
            f"{capture.get('skipped', 0)} skipped, "
            f"{capture.get('failed', 0)} failed"
        )
