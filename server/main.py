from __future__ import annotations

import asyncio
import json
import mimetypes
from contextlib import asynccontextmanager
from pathlib import Path
from typing import AsyncIterator

from fastapi import FastAPI, HTTPException, Query
from fastapi.responses import FileResponse, JSONResponse, StreamingResponse
from fastapi.staticfiles import StaticFiles
from pydantic import BaseModel, ConfigDict

from server import builder
from server.batch import BatchManager

WEB = builder.ROOT / "web"
mimetypes.add_type("application/wasm", ".wasm")


class SettingsBody(BaseModel):
    model_config = ConfigDict(extra="forbid")

    based_on: str | None = None
    core: str | None = None
    display: str | None = None
    contrast: str | None = None
    boot: str | None = None


class BuildBody(BaseModel):
    model_config = ConfigDict(extra="forbid")

    options: dict[str, str] | None = None
    force: bool = False


class BuildAllBody(BaseModel):
    model_config = ConfigDict(extra="forbid")

    force: bool = False
    screenshots: bool = True


@asynccontextmanager
async def lifespan(app: FastAPI):
    builder.LIBRARY.mkdir(parents=True, exist_ok=True)
    builder.load_settings()
    builder.rebuild_index()
    yield


app = FastAPI(title="Arduboy Flash Station", lifespan=lifespan)
manager = builder.BuildManager()
batch_manager = BatchManager(manager)

if (WEB / "vendor").is_dir():
    app.mount("/vendor", StaticFiles(directory=WEB / "vendor"), name="vendor")


@app.exception_handler(builder.BuildError)
async def build_error_handler(request, exc: builder.BuildError):
    status = {
        "INVALID_OPTIONS": 422,
        "BUILD_IN_PROGRESS": 409,
        "SOURCE_NOT_FOUND": 404,
        "SOURCE_FETCH_FAILED": 502,
        "BUILD_FAILED": 500,
    }.get(exc.code, 500)
    return JSONResponse(
        status_code=status,
        content={
            "error": exc.code,
            "message": exc.message,
            "log_path": exc.log_path,
        },
    )


def public_board_options() -> dict:
    info = builder.get_board_options()
    return {
        "fqbn": info["fqbn"],
        "board": info["board"],
        "version": info["version"],
        "target": info["target"],
        "defaults": info["defaults"],
        "options": info["options"],
    }


def _load_json(path: Path):
    try:
        return json.loads(path.read_text(encoding="utf-8"))
    except (FileNotFoundError, OSError, json.JSONDecodeError):
        return None


THUMB_NAMES = ("thumb.png", "thumb.jpg", "thumb.jpeg", "thumb.webp")


def thumb_url_for(slug: str) -> str | None:
    for name in THUMB_NAMES:
        path = builder.LIBRARY / slug / name
        if path.is_file():
            try:
                version = path.stat().st_mtime_ns
            except OSError:
                version = 0
            return f"/api/thumbs/{slug}?v={version}"
    return None


def _sse(event: str, payload) -> str:
    return f"event: {event}\ndata: {json.dumps(payload)}\n\n"


def _job_public(job: dict) -> dict:
    return {
        "id": job["id"],
        "kind": job.get("kind", "build"),
        "slug": job["slug"],
        "title": job["title"],
        "options": job["options"],
        "status": job["status"],
        "progress": job.get("progress"),
        "result": job["result"],
        "error": job["error"],
        "created_at": job["created_at"],
        "finished_at": job["finished_at"],
    }


async def _stream_job(job: dict) -> AsyncIterator[str]:
    sent = 0
    last_progress = None
    while True:
        lines = job["lines"]
        while sent < len(lines):
            yield _sse("log", {"line": lines[sent]})
            sent += 1
        progress = job.get("progress")
        if progress is not None and progress != last_progress:
            yield _sse("progress", progress)
            last_progress = progress
        if job["status"] != "running":
            yield _sse("done", _job_public(job))
            return
        await asyncio.sleep(0.25)


@app.get("/api/options")
async def api_options():
    return public_board_options()


@app.get("/api/settings")
async def api_get_settings():
    return builder.load_settings()


@app.put("/api/settings")
async def api_put_settings(body: SettingsBody):
    payload = body.model_dump(exclude_none=True)
    return builder.save_settings(payload)


@app.post("/api/settings/reset")
async def api_reset_settings():
    return builder.reset_settings()


@app.get("/api/catalog")
async def api_catalog(
    q: str | None = None,
    category: str | None = None,
    based_on: str | None = None,
    core: str | None = None,
    display: str | None = None,
    contrast: str | None = None,
    boot: str | None = None,
):
    requested = {
        key: value
        for key, value in {
            "based_on": based_on,
            "core": core,
            "display": display,
            "contrast": contrast,
            "boot": boot,
        }.items()
        if value is not None
    }
    options = builder.validate_options(requested, builder.load_settings())
    failures = _load_json(builder.FAILURES_PATH) or []
    failure_map = {
        item.get("options_hash"): item
        for item in failures
        if isinstance(item, dict)
    }

    games = []
    for seed in builder.load_seeds():
        if q and q.casefold() not in " ".join(
            [seed["title"], seed["author"], seed["slug"]]
        ).casefold():
            continue
        if category and category.casefold() != seed["category"].casefold():
            continue
        build_id = builder.build_id_for(seed, options)
        build_dir = builder.build_dir_for(seed["slug"], build_id)
        meta = _load_json(build_dir / "meta.json")
        job = manager.get(build_id)
        build = None
        status = "not_built"
        if isinstance(meta, dict) and meta.get("build_ok"):
            build = builder._summary(meta)
            status = "built"
        if job and job["status"] == "running":
            status = "building"
        elif build_id in failure_map and status == "not_built":
            status = "failed"
        games.append(
            {
                **seed,
                "build_id": build_id,
                "options": options,
                "target_compatible": builder.target_compatible(options),
                "build_status": status,
                "build": build,
                "failure": failure_map.get(build_id) if status == "failed" else None,
                "thumb_url": thumb_url_for(seed["slug"]),
            }
        )

    games.sort(key=lambda item: item["title"].casefold())
    return {
        "games": games,
        "settings": builder.load_settings(),
        "options": public_board_options(),
    }


@app.get("/api/games")
async def api_games():
    if builder.INDEX_PATH.exists():
        return _load_json(builder.INDEX_PATH)
    return builder.rebuild_index()


@app.get("/api/games/{slug}/hex")
async def api_game_hex(slug: str, build: str | None = Query(default=None)):
    seed = builder.get_seed(slug)
    if build is None:
        build = builder.build_id_for(seed, builder.load_settings())
    if not builder.BUILD_ID_RE.match(build):
        raise HTTPException(status_code=400, detail="invalid build id")
    path = builder.build_dir_for(slug, build) / "game.hex"
    if not path.is_file():
        raise HTTPException(status_code=404, detail="build not found")
    return FileResponse(
        path,
        media_type="application/octet-stream",
        filename=f"{slug}.hex",
    )


@app.get("/api/build-failures")
async def api_build_failures():
    return _load_json(builder.FAILURES_PATH) or []


@app.post("/api/build/{slug}")
async def api_build(slug: str, body: BuildBody | None = None):
    seed = builder.get_seed(slug)
    options = body.options if body else None
    force = bool(body.force) if body else False
    job = manager.start(seed, options, force=force)
    return JSONResponse(
        status_code=202,
        content={
            **_job_public(job),
            "events_url": f"/api/builds/{job['id']}/events",
        },
    )


@app.post("/api/build-all")
async def api_build_all(body: BuildAllBody | None = None):
    force = bool(body.force) if body else False
    screenshots = body.screenshots if body else True
    job = batch_manager.start(force=force, screenshots=screenshots)
    return JSONResponse(
        status_code=202,
        content={
            **_job_public(job),
            "events_url": f"/api/build-all/{job['id']}/events",
        },
    )


@app.get("/api/build-all/{batch_id}")
async def api_build_all_status(batch_id: str):
    job = batch_manager.get(batch_id)
    if not job:
        raise HTTPException(status_code=404, detail="batch not found")
    return _job_public(job)


@app.get("/api/build-all/{batch_id}/events")
async def api_build_all_events(batch_id: str):
    job = batch_manager.get(batch_id)
    if not job:
        async def missing() -> AsyncIterator[str]:
            yield _sse("error", {"message": "batch not found"})

        return StreamingResponse(missing(), media_type="text/event-stream")

    return StreamingResponse(
        _stream_job(job),
        media_type="text/event-stream",
        headers={
            "Cache-Control": "no-cache",
            "X-Accel-Buffering": "no",
        },
    )


@app.get("/api/builds/{build_id}")
async def api_build_status(build_id: str):
    job = manager.get(build_id)
    if job:
        return _job_public(job)
    found = builder.find_build(build_id)
    if not found:
        raise HTTPException(status_code=404, detail="build not found")
    return found


@app.get("/api/builds/{build_id}/events")
async def api_build_events(build_id: str):
    async def stream() -> AsyncIterator[str]:
        job = manager.get(build_id)
        if job:
            async for chunk in _stream_job(job):
                yield chunk
            return

        found = builder.find_build(build_id)
        if not found:
            yield _sse("error", {"message": "build not found"})
            return
        build = found.get("build") or {}
        error = found.get("error") or {}
        log_path = build.get("log_path") or error.get("log_path")
        if log_path:
            path = builder.ROOT / log_path
            if path.is_file():
                for line in path.read_text(encoding="utf-8", errors="replace").splitlines():
                    yield _sse("log", {"line": line})
        yield _sse("done", found)

    return StreamingResponse(
        stream(),
        media_type="text/event-stream",
        headers={
            "Cache-Control": "no-cache",
            "X-Accel-Buffering": "no",
        },
    )


@app.get("/api/thumbs/{slug}")
async def api_thumb(slug: str):
    builder.get_seed(slug)
    for name in THUMB_NAMES:
        path = builder.LIBRARY / slug / name
        if path.is_file():
            return FileResponse(path)
    raise HTTPException(status_code=404, detail="thumbnail not found")


@app.get("/flash.js", include_in_schema=False)
async def flash_script():
    path = WEB / "flash.js"
    if not path.is_file():
        raise HTTPException(status_code=404, detail="flash.js not found")
    return FileResponse(
        path,
        media_type="text/javascript",
        headers={"Cache-Control": "no-cache"},
    )


@app.get("/emulator.html", include_in_schema=False)
async def emulator_page():
    path = WEB / "emulator.html"
    if not path.is_file():
        raise HTTPException(status_code=404, detail="emulator page not found")
    return FileResponse(path)


@app.get("/")
async def index():
    path = WEB / "index.html"
    if path.is_file():
        return FileResponse(path)
    return JSONResponse(
        {
            "app": "Arduboy Flash Station",
            "status": "M2 backend ready",
            "ui": "web/index.html not built yet",
        }
    )
