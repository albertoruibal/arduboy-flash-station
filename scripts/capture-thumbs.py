#!/usr/bin/env python3
"""Render catalog thumbnails from the vendored Ardens (WASM) emulator.

Every game in catalog/seeds.json is loaded from its target-compatible
(SH1106) build in library/<slug>/current.json and captured after a fixed
number of emulated frames. The resulting 128x64 PNG replaces
library/<slug>/thumb.*; no network access is required. Games whose screen
stays blank after button retries are reported and left without a thumbnail.

Requirements: a Chromium/Chrome binary (set CHROMIUM to override) and a
working local Ardens build under web/vendor/ardens/.
"""

from __future__ import annotations

import argparse
import base64
import json
import os
import queue
import shutil
import socket
import struct
import subprocess
import sys
import tempfile
import threading
import time
import urllib.parse
import urllib.request
import zlib
from http.server import BaseHTTPRequestHandler, ThreadingHTTPServer
from pathlib import Path

ROOT = Path(__file__).resolve().parents[1]
LIBRARY = ROOT / "library"
WEB = ROOT / "web"
VENDOR = WEB / "vendor" / "ardens"
SEEDS = ROOT / "catalog" / "seeds.json"

THUMB_STEMS = ("thumb.png", "thumb.jpg", "thumb.jpeg", "thumb.webp")
SCREEN_W, SCREEN_H = 128, 64
SETTLE_BEFORE_KEY = 5.0
SETTLE_AFTER_KEY = 2.0
CHROMIUM_NAMES = ("chromium", "chromium-browser", "google-chrome", "google-chrome-stable")


CAPTURE_HTML = """<!doctype html>
<html lang="en">
<head>
<meta charset="utf-8">
<style>
  html, body { margin: 0; padding: 0; width: 100%; height: 100%; background: #000; overflow: hidden; }
  canvas { display: block; width: 128px; height: 64px; image-rendering: pixelated; }
</style>
</head>
<body>
<canvas id="screen" width="128" height="64"></canvas>
<script>
(() => {
  const raf = window.requestAnimationFrame.bind(window);
  window.__frames = 0;
  window.requestAnimationFrame = (callback) => raf((time) => {
    window.__frames += 1;
    callback(time);
  });
})();
</script>
<script>
(() => {
  "use strict";

  const params = new URLSearchParams(window.location.search);
  const hexUrl = params.get("hex");
  const display = params.get("display") || "sh1106";
  const canvas = document.getElementById("screen");
  window.__ready = false;
  window.__error = null;

  function setParam(key, value) {
    try {
      return window.Module.ccall("setparam", "number", ["string", "string"], [key, value]);
    } catch (error) {
      return 0;
    }
  }

  async function loadGame() {
    try {
      if (!hexUrl) throw new Error("missing hex url");
      const response = await fetch(hexUrl, { cache: "no-store" });
      if (!response.ok) throw new Error("HTTP " + response.status + " loading hex");
      const bytes = new Uint8Array(await response.arrayBuffer());
      const pointer = window.Module._malloc(bytes.length);
      window.Module.HEAPU8.set(bytes, pointer);
      window.__loadResult = window.Module.ccall(
        "load_file",
        "number",
        ["string", "string", "number", "number"],
        ["file", "game.hex", pointer, bytes.length]
      );
      window.Module._free(pointer);
      window.__ready = true;
    } catch (error) {
      window.__error = String((error && error.message) || error);
      document.title = "ERROR: " + window.__error;
    }
  }

  window.Module = {
    canvas,
    locateFile: (path) => "/vendor/ardens/" + path,
    print: () => {},
    printErr: (text) => {
      window.__logs = window.__logs || [];
      if (window.__logs.length < 20) window.__logs.push(String(text));
    },
    onRuntimeInitialized: async () => {
      setParam("display", display);
      setParam("loading", "1");
      await loadGame();
    }
  };
})();
</script>
<script src="/vendor/ardens/ArdensPlayer.js"></script>
</body>
</html>
"""


class Handler(BaseHTTPRequestHandler):
    server_version = "arduboy-capture"

    def log_message(self, *args):  # silence request logging
        pass

    def _send(self, status: int, body: bytes, content_type: str) -> None:
        self.send_response(status)
        self.send_header("Content-Type", content_type)
        self.send_header("Content-Length", str(len(body)))
        self.send_header("Cache-Control", "no-store")
        self.end_headers()
        self.wfile.write(body)

    def do_GET(self) -> None:  # noqa: N802
        parsed = urllib.parse.urlsplit(self.path)
        if parsed.path == "/capture.html":
            self._send(200, CAPTURE_HTML.encode("utf-8"), "text/html; charset=utf-8")
            return
        if parsed.path.startswith("/vendor/ardens/"):
            name = parsed.path[len("/vendor/ardens/"):]
            if "/" in name or name not in {"ArdensPlayer.js", "ArdensPlayer.wasm"}:
                self._send(404, b"not found", "text/plain")
                return
            try:
                body = (VENDOR / name).read_bytes()
            except OSError:
                self._send(404, b"not found", "text/plain")
                return
            content_type = "application/wasm" if name.endswith(".wasm") else "text/javascript"
            self._send(200, body, content_type)
            return
        if parsed.path == "/game.hex":
            query = urllib.parse.parse_qs(parsed.query)
            slug = (query.get("slug") or [""])[0]
            build = (query.get("build") or [""])[0]
            path = hex_path(slug, build)
            if path is None:
                self._send(404, b"build not found", "text/plain")
                return
            self._send(200, path.read_bytes(), "application/octet-stream")
            return
        self._send(404, b"not found", "text/plain")


def hex_path(slug: str, build: str) -> Path | None:
    if not slug or not build or "/" in slug or not build.isalnum():
        return None
    try:
        current = json.loads((LIBRARY / slug / "current.json").read_text(encoding="utf-8"))
    except (OSError, ValueError):
        return None
    meta = current.get(build)
    if not isinstance(meta, dict) or not meta.get("target_compatible"):
        return None
    path = ROOT / str(meta.get("hex_path", ""))
    try:
        path.resolve().relative_to(LIBRARY.resolve())
    except (OSError, ValueError):
        return None
    return path if path.is_file() else None


class Browser:
    def __init__(self, binary: str, server_port: int, width: int = SCREEN_W, height: int = SCREEN_H):
        self.profile = tempfile.mkdtemp(prefix="arduboy-capture-")
        self.process = subprocess.Popen(
            [
                binary,
                "--headless=new",
                "--no-sandbox",
                "--disable-dev-shm-usage",
                "--disable-gpu",
                "--disable-frame-rate-limit",
                "--disable-gpu-vsync",
                "--disable-background-timer-throttling",
                "--disable-renderer-backgrounding",
                "--disable-backgrounding-occluded-windows",
                "--hide-scrollbars",
                "--mute-audio",
                f"--window-size={width},{height}",
                f"--user-data-dir={self.profile}",
                "--remote-debugging-port=0",
                "about:blank",
            ],
            stdout=subprocess.DEVNULL,
            stderr=subprocess.DEVNULL,
        )
        port = self._wait_for_port()
        target = self._wait_for_page(port)
        self.cdp = CDP(target["webSocketDebuggerUrl"])
        self.cdp.call("Page.enable")
        self.cdp.call("Runtime.enable")
        self.base = f"http://127.0.0.1:{server_port}"

    def _wait_for_port(self) -> int:
        path = Path(self.profile) / "DevToolsActivePort"
        deadline = time.monotonic() + 30
        while time.monotonic() < deadline:
            if self.process.poll() is not None:
                raise RuntimeError("Chromium exited before DevTools was ready")
            try:
                lines = path.read_text(encoding="utf-8").splitlines()
                if lines:
                    return int(lines[0])
            except (OSError, ValueError):
                pass
            time.sleep(0.05)
        raise RuntimeError("timed out waiting for Chromium DevTools port")

    @staticmethod
    def _wait_for_page(port: int) -> dict:
        deadline = time.monotonic() + 30
        while time.monotonic() < deadline:
            try:
                with urllib.request.urlopen(f"http://127.0.0.1:{port}/json/list", timeout=2) as response:
                    targets = json.load(response)
                for target in targets:
                    if target.get("type") == "page" and target.get("webSocketDebuggerUrl"):
                        return target
            except (OSError, ValueError):
                pass
            time.sleep(0.05)
        raise RuntimeError("timed out waiting for a Chromium page target")

    def press_key(self, key: str) -> None:
        arrows = {"up": (38, "ArrowUp"), "down": (40, "ArrowDown"),
                  "left": (37, "ArrowLeft"), "right": (39, "ArrowRight")}
        if key in arrows:
            code, name = arrows[key]
        else:
            code = {"a": 65, "b": 66}[key]
            name = f"Key{key.upper()}"
        for event_type in ("keyDown", "keyUp"):
            self.cdp.call(
                "Input.dispatchKeyEvent",
                {
                    "type": event_type,
                    "key": key,
                    "code": name,
                    "windowsVirtualKeyCode": code,
                    "nativeVirtualKeyCode": code,
                },
            )
            time.sleep(0.08)

    def close(self) -> None:
        try:
            self.cdp.close()
        finally:
            self.process.terminate()
            try:
                self.process.wait(timeout=10)
            except subprocess.TimeoutExpired:
                self.process.kill()
                self.process.wait()
            shutil.rmtree(self.profile, ignore_errors=True)


class CDP:
    """Minimal Chrome DevTools Protocol client over a stdlib WebSocket."""

    def __init__(self, url: str):
        parsed = urllib.parse.urlsplit(url)
        self.sock = socket.create_connection((parsed.hostname, parsed.port or 80), timeout=60)
        self.sock.settimeout(120)
        self.rfile = self.sock.makefile("rb")
        key = base64.b64encode(os.urandom(16)).decode("ascii")
        path = parsed.path + (("?" + parsed.query) if parsed.query else "")
        request = (
            f"GET {path} HTTP/1.1\r\n"
            f"Host: {parsed.hostname}:{parsed.port}\r\n"
            "Upgrade: websocket\r\n"
            "Connection: Upgrade\r\n"
            f"Sec-WebSocket-Key: {key}\r\n"
            "Sec-WebSocket-Version: 13\r\n\r\n"
        )
        self.sock.sendall(request.encode("ascii"))
        status = self.rfile.readline().decode("latin-1")
        if " 101 " not in status:
            raise RuntimeError(f"WebSocket handshake failed: {status.strip()}")
        while True:
            line = self.rfile.readline()
            if line in (b"\r\n", b"\n", b""):
                break
        self.next_id = 0

    def _send_frame(self, opcode: int, payload: bytes) -> None:
        header = bytearray([0x80 | opcode])
        length = len(payload)
        if length < 126:
            header.append(0x80 | length)
        elif length < 65536:
            header.append(0x80 | 126)
            header += struct.pack(">H", length)
        else:
            header.append(0x80 | 127)
            header += struct.pack(">Q", length)
        mask = os.urandom(4)
        header += mask
        masked = bytes(byte ^ mask[index % 4] for index, byte in enumerate(payload))
        self.sock.sendall(bytes(header) + masked)

    def _recv_message(self) -> tuple[int, bytes]:
        chunks = bytearray()
        opcode = 0
        while True:
            head = self.rfile.read(2)
            if len(head) < 2:
                raise ConnectionError("WebSocket closed")
            first, second = head[0], head[1]
            final = first & 0x80
            kind = first & 0x0F
            masked = second & 0x80
            length = second & 0x7F
            if length == 126:
                length = struct.unpack(">H", self.rfile.read(2))[0]
            elif length == 127:
                length = struct.unpack(">Q", self.rfile.read(8))[0]
            mask = self.rfile.read(4) if masked else None
            payload = self.rfile.read(length)
            if mask:
                payload = bytes(byte ^ mask[index % 4] for index, byte in enumerate(payload))
            if kind == 0x8:
                raise ConnectionError("WebSocket closed by peer")
            if kind == 0x9:
                self._send_frame(0xA, payload)
                continue
            if kind == 0xA:
                continue
            if kind in (0x1, 0x2):
                opcode = kind
                chunks = bytearray(payload)
            elif kind == 0x0:
                chunks += payload
            if final:
                return opcode, bytes(chunks)

    def call(self, method: str, params: dict | None = None) -> dict:
        self.next_id += 1
        request = {"id": self.next_id, "method": method, "params": params or {}}
        self._send_frame(0x1, json.dumps(request).encode("utf-8"))
        while True:
            _opcode, payload = self._recv_message()
            message = json.loads(payload)
            if message.get("id") == self.next_id:
                if "error" in message:
                    raise RuntimeError(f"{method}: {message['error']}")
                return message.get("result", {})
            # Notifications (Page/Load events) are ignored.

    def evaluate(self, expression: str):
        result = self.call(
            "Runtime.evaluate",
            {"expression": expression, "returnByValue": True, "awaitPromise": True},
        )
        return result.get("result", {}).get("value")

    def close(self) -> None:
        try:
            self._send_frame(0x8, b"")
        except OSError:
            pass
        try:
            self.sock.close()
        except OSError:
            pass


def png_ink(data: bytes) -> int:
    """Count non-black pixels in an 8-bit RGB/RGBA PNG (blank detector)."""
    try:
        if data[:8] != b"\x89PNG\r\n\x1a\n":
            return -1
        offset = 8
        width = height = depth = color = 0
        idat = bytearray()
        while offset < len(data):
            length = struct.unpack(">I", data[offset:offset + 4])[0]
            kind = data[offset + 4:offset + 8]
            body = data[offset + 8:offset + 8 + length]
            offset += 12 + length
            if kind == b"IHDR":
                width, height, depth, color = struct.unpack(">IIBB", body[:10])
            elif kind == b"IDAT":
                idat += body
            elif kind == b"IEND":
                break
        if depth != 8 or color not in (2, 6):
            return 0
        channels = 3 if color == 2 else 4
        stride = width * channels
        raw = zlib.decompress(bytes(idat))
        previous = bytearray(stride)
        count = 0
        position = 0
        for _ in range(height):
            filter_type = raw[position]
            position += 1
            line = bytearray(raw[position:position + stride])
            position += stride
            for index in range(stride):
                left = line[index - channels] if index >= channels else 0
                up = previous[index]
                upleft = previous[index - channels] if index >= channels else 0
                if filter_type == 1:
                    line[index] = (line[index] + left) & 0xFF
                elif filter_type == 2:
                    line[index] = (line[index] + up) & 0xFF
                elif filter_type == 3:
                    line[index] = (line[index] + ((left + up) >> 1)) & 0xFF
                elif filter_type == 4:
                    p = left + up - upleft
                    pa, pb, pc = abs(p - left), abs(p - up), abs(p - upleft)
                    predictor = left if pa <= pb and pa <= pc else (up if pb <= pc else upleft)
                    line[index] = (line[index] + predictor) & 0xFF
            for index in range(0, stride, channels):
                if line[index] > 8 or line[index + 1] > 8 or line[index + 2] > 8:
                    count += 1
            previous = line
        return count
    except Exception:
        return -1


def wait_for_frames(browser: Browser, frames: int, timeout: float) -> int:
    deadline = time.monotonic() + timeout
    frames_seen = 0
    while time.monotonic() < deadline:
        state = browser.cdp.evaluate(
            "({ready: !!window.__ready, error: window.__error || null, frames: window.__frames || 0})"
        )
        if state:
            frames_seen = int(state.get("frames") or 0)
            if state.get("error"):
                raise RuntimeError(state["error"])
            if state.get("ready") and frames_seen >= frames:
                break
        time.sleep(0.05)
    return frames_seen


def screenshot(browser: Browser) -> bytes:
    rect = browser.cdp.evaluate(
        "(() => { const r = document.querySelector('canvas').getBoundingClientRect();"
        " return {x: r.x, y: r.y, width: r.width, height: r.height}; })()"
    ) or {"x": 0, "y": 0, "width": SCREEN_W, "height": SCREEN_H}
    shot = browser.cdp.call(
        "Page.captureScreenshot",
        {
            "format": "png",
            "clip": {
                "x": float(rect["x"]),
                "y": float(rect["y"]),
                "width": float(rect["width"]),
                "height": float(rect["height"]),
                "scale": 1,
            },
            "captureBeyondViewport": True,
        },
    )
    return base64.b64decode(shot["data"])


def capture_game(
    browser: Browser,
    seed: dict,
    build: str,
    frames: int,
    timeout: float,
    display: str = "sh1106",
) -> tuple[bytes, int]:
    slug = seed["slug"]
    query = urllib.parse.urlencode({"slug": slug, "build": build})
    hex_url = f"/game.hex?{query}"
    params = urllib.parse.urlencode({"hex": hex_url, "display": display})
    page_url = f"{browser.base}/capture.html?{params}"
    browser.cdp.call("Page.navigate", {"url": page_url})
    frames_seen = wait_for_frames(browser, frames, timeout)
    time.sleep(SETTLE_BEFORE_KEY)
    browser.press_key("a")
    time.sleep(SETTLE_AFTER_KEY)
    return screenshot(browser), frames_seen


def seeds_by_slug() -> dict[str, dict]:
    seeds = json.loads(SEEDS.read_text(encoding="utf-8"))
    return {seed["slug"]: seed for seed in seeds}


def build_for(slug: str) -> str | None:
    try:
        current = json.loads((LIBRARY / slug / "current.json").read_text(encoding="utf-8"))
    except (OSError, ValueError):
        return None
    compatible = [
        (key, meta) for key, meta in current.items() if meta.get("target_compatible")
    ]
    if not compatible:
        return None
    preferred = [
        item for item in compatible
        if item[1].get("options", {}).get("display") == "sh1106"
    ]
    newest = max(preferred or compatible, key=lambda item: item[1].get("build_date", ""))
    return newest[0]


def find_chromium(explicit: str | None) -> str:
    if explicit:
        return explicit
    for name in CHROMIUM_NAMES:
        found = shutil.which(name)
        if found:
            return found
    raise RuntimeError("Chromium/Chrome not found; set CHROMIUM=/path/to/chromium")


def worker(
    name: str,
    binary: str,
    server_port: int,
    jobs: queue.Queue,
    results: list,
    results_lock: threading.Lock,
    frames: int,
    timeout: float,
    skip_existing: bool,
):
    browser = None
    try:
        browser = Browser(binary, server_port)
    except Exception as exc:
        with results_lock:
            results.append({"slug": "<browser>", "ok": False, "error": str(exc)})
        print(f"[{name}] browser failed: {exc}", flush=True)
        return
    while True:
        try:
            seed = jobs.get_nowait()
        except queue.Empty:
            break
        slug = seed["slug"]
        target = LIBRARY / slug / "thumb.png"
        if skip_existing and target.is_file():
            with results_lock:
                results.append({"slug": slug, "ok": True, "skipped": True})
            print(f"[{name}] skip {slug}", flush=True)
            continue
        build = build_for(slug)
        if build is None:
            with results_lock:
                results.append({"slug": slug, "ok": False, "error": "no target-compatible build"})
            print(f"[{name}] skip {slug}: no target-compatible build", flush=True)
            continue
        try:
            png, frames_seen = capture_game(browser, seed, build, frames, timeout)
            ink = png_ink(png)
            for key in ("b", "a"):
                if ink > 0:
                    break
                browser.press_key(key)
                frames_seen = wait_for_frames(browser, frames_seen + 240, timeout)
                time.sleep(SETTLE_AFTER_KEY)
                png = screenshot(browser)
                ink = png_ink(png)
            if ink <= 0:
                with results_lock:
                    results.append({
                        "slug": slug,
                        "ok": False,
                        "blank": True,
                        "frames": frames_seen,
                        "error": "emulator screen is blank after input retries",
                    })
                print(f"[{name}] blank {slug}: emulator screen is blank", flush=True)
                continue
            target.parent.mkdir(parents=True, exist_ok=True)
            for name_ in THUMB_STEMS:
                (target.parent / name_).unlink(missing_ok=True)
            target.write_bytes(png)
            with results_lock:
                results.append({"slug": slug, "ok": True, "ink": ink, "frames": frames_seen})
            print(f"[{name}] ok {slug} frames={frames_seen} ink={ink} bytes={len(png)}", flush=True)
        except Exception as exc:
            with results_lock:
                results.append({"slug": slug, "ok": False, "error": str(exc)})
            print(f"[{name}] FAIL {slug}: {exc}", flush=True)
        finally:
            jobs.task_done()
    if browser:
        browser.close()


def main() -> int:
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("--only", help="comma-separated slugs to capture")
    parser.add_argument("--workers", type=int, default=4, help="parallel browsers (default 4)")
    parser.add_argument("--frames", type=int, default=720, help="emulated frames to wait for (default 720)")
    parser.add_argument("--timeout", type=float, default=30.0, help="per-game wall-clock timeout (default 30s)")
    parser.add_argument("--skip-existing", action="store_true", help="keep existing thumbnails")
    parser.add_argument("--chromium", default=os.environ.get("CHROMIUM"), help="Chromium/Chrome binary")
    args = parser.parse_args()

    if not (VENDOR / "ArdensPlayer.js").is_file() or not (VENDOR / "ArdensPlayer.wasm").is_file():
        print(f"error: Ardens assets missing in {VENDOR}", file=sys.stderr)
        return 2
    try:
        binary = find_chromium(args.chromium)
    except RuntimeError as exc:
        print(f"error: {exc}", file=sys.stderr)
        return 2

    seeds = seeds_by_slug()
    selected = list(seeds.values())
    if args.only:
        wanted = [name.strip() for name in args.only.split(",") if name.strip()]
        unknown = [name for name in wanted if name not in seeds]
        if unknown:
            print(f"error: unknown slug(s): {', '.join(unknown)}", file=sys.stderr)
            return 2
        selected = [seeds[name] for name in wanted]

    server = ThreadingHTTPServer(("127.0.0.1", 0), Handler)
    server.daemon_threads = True
    threading.Thread(target=server.serve_forever, daemon=True).start()
    port = server.server_address[1]

    jobs: queue.Queue = queue.Queue()
    for seed in selected:
        jobs.put(seed)
    results: list = []
    results_lock = threading.Lock()
    workers = min(max(1, args.workers), len(selected))
    threads = [
        threading.Thread(
            target=worker,
            args=(f"w{index + 1}", binary, port, jobs, results, results_lock,
                  args.frames, args.timeout, args.skip_existing),
            daemon=True,
        )
        for index in range(workers)
    ]
    print(f"Capturing {len(selected)} game(s) with {workers} Chromium worker(s)...", flush=True)
    for thread in threads:
        thread.start()
    for thread in threads:
        thread.join()
    server.shutdown()

    failures = [item for item in results if not item.get("ok")]
    done = [item for item in results if item.get("ok") and not item.get("skipped")]
    skipped = [item for item in results if item.get("skipped")]
    print(f"\nCaptured {len(done)} screenshot(s), skipped {len(skipped)}, failed {len(failures)}.")
    for item in failures:
        print(f"  FAIL {item['slug']}: {item.get('error')}")
    return 1 if failures else 0


if __name__ == "__main__":
    sys.exit(main())
