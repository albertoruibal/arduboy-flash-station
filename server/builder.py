from __future__ import annotations

import asyncio
import copy
import hashlib
import json
import os
import re
import shutil
import subprocess
import tempfile
from datetime import datetime, timezone
from pathlib import Path
from urllib.parse import urlparse

from server.ihex import HexError, load_ihex

ROOT = Path(__file__).resolve().parents[1]
LIBRARY = ROOT / "library"
CATALOG = ROOT / "catalog"
TOOLS = ROOT / "tools"
ARDUINO_CLI = TOOLS / "arduino-cli"
SKETCH_ROOT = TOOLS / "ArduinoSketch"
PATCH_ROOT = ROOT / "server" / "patches"

SEEDS_PATH = CATALOG / "seeds.json"
SETTINGS_PATH = LIBRARY / "settings.json"
INDEX_PATH = LIBRARY / "index.json"
FAILURES_PATH = LIBRARY / "build-failures.json"

BOARD_ID = "arduboy-homemade:avr:arduboy-homemade"
MENU_KEYS = ("based_on", "core", "display", "contrast", "boot")
SETTING_KEYS = ("based_on", "display", "contrast")
FIXED_CORE = "arduboy-core"
FIXED_BOOT = "org"
FIXED_OPTIONS = {"core": FIXED_CORE, "boot": FIXED_BOOT}
TARGET_MENU = {
    "based_on": "leonardo",
    "core": FIXED_CORE,
    "display": "sh1106",
    "boot": FIXED_BOOT,
}
ALLOWED_SOURCE_HOSTS = {"github.com", "gitlab.com"}
BUILD_ID_RE = re.compile(r"^[0-9a-f]{16}$")
SLUG_RE = re.compile(r"^[a-z0-9][a-z0-9-]{0,63}$")
ANSI_RE = re.compile(r"\x1b\[[0-9;]*[A-Za-z]")

_board_options_cache: dict | None = None
_toolchain_cache: dict | None = None


class BuildError(Exception):
    def __init__(self, code: str, message: str, log_path: str | None = None):
        self.code = code
        self.message = message
        self.log_path = log_path
        super().__init__(f"{code}: {message}")


class OptionsError(BuildError):
    def __init__(self, message: str):
        super().__init__("INVALID_OPTIONS", message)


def utc_now() -> str:
    return datetime.now(timezone.utc).replace(microsecond=0).isoformat().replace("+00:00", "Z")


def _read_json(path: Path, default):
    try:
        return json.loads(path.read_text(encoding="utf-8"))
    except (FileNotFoundError, OSError, json.JSONDecodeError):
        return default


def _write_json(path: Path, payload) -> None:
    path.parent.mkdir(parents=True, exist_ok=True)
    temporary = path.with_name(path.name + ".tmp")
    temporary.write_text(json.dumps(payload, indent=2, sort_keys=False) + "\n", encoding="utf-8")
    os.replace(temporary, path)


def _tail(lines: list[str], count: int = 40) -> str:
    cleaned = [ANSI_RE.sub("", line).rstrip() for line in lines if line.strip()]
    return "\n".join(cleaned[-count:])


def _toolchain() -> dict:
    global _toolchain_cache
    if _toolchain_cache is not None:
        return copy.deepcopy(_toolchain_cache)
    cli = "unknown"
    cores: dict[str, str] = {}
    try:
        raw = subprocess.check_output(
            [str(ARDUINO_CLI), "version", "--format", "json"],
            text=True,
            timeout=15,
        )
        cli = json.loads(raw).get("VersionString", "unknown")
    except (OSError, subprocess.SubprocessError, json.JSONDecodeError):
        pass
    try:
        raw = subprocess.check_output(
            [str(ARDUINO_CLI), "core", "list", "--format", "json"],
            text=True,
            timeout=30,
        )
        for item in json.loads(raw).get("platforms", []):
            platform_id = item.get("id")
            version = item.get("installed_version")
            if platform_id and version:
                cores[platform_id] = version
    except (OSError, subprocess.SubprocessError, json.JSONDecodeError):
        pass
    _toolchain_cache = {"arduino_cli": cli, "cores": cores}
    return copy.deepcopy(_toolchain_cache)


def get_board_options() -> dict:
    global _board_options_cache
    if _board_options_cache is not None:
        return copy.deepcopy(_board_options_cache)

    try:
        raw = subprocess.check_output(
            [str(ARDUINO_CLI), "board", "details", "-b", BOARD_ID, "--format", "json"],
            text=True,
            timeout=30,
        )
        details = json.loads(raw)
    except (OSError, subprocess.SubprocessError, json.JSONDecodeError) as exc:
        raise BuildError("BUILD_FAILED", f"cannot read board options: {exc}") from exc

    by_key: dict[str, dict] = {}
    for item in details.get("config_options", []):
        key = item.get("option")
        if key not in MENU_KEYS:
            continue
        values = []
        for value in item.get("values", []):
            values.append(
                {
                    "value": value.get("value"),
                    "label": value.get("value_label", value.get("value")),
                    "selected": bool(value.get("selected")),
                }
            )
        selected = next((v["value"] for v in values if v["selected"]), None)
        by_key[key] = {
            "key": key,
            "label": item.get("option_label", key),
            "values": values,
            "default": selected if selected is not None else (values[0]["value"] if values else None),
            "pinned": key not in SETTING_KEYS,
        }

    missing = [key for key in MENU_KEYS if key not in by_key]
    if missing:
        raise BuildError("BUILD_FAILED", f"board options missing: {', '.join(missing)}")

    defaults = {key: by_key[key]["default"] for key in MENU_KEYS}
    for key, fixed in FIXED_OPTIONS.items():
        available = {value["value"] for value in by_key[key]["values"]}
        if fixed not in available:
            raise BuildError("BUILD_FAILED", f"board package has no {fixed} {key} option")
        defaults[key] = fixed
        by_key[key]["default"] = fixed
    _board_options_cache = {
        "fqbn": BOARD_ID,
        "board": details.get("name"),
        "version": details.get("version"),
        "target": dict(TARGET_MENU),
        "defaults": defaults,
        "options": [by_key[key] for key in MENU_KEYS],
        "by_key": by_key,
    }
    return copy.deepcopy(_board_options_cache)


def _allowed_values(key: str) -> set[str]:
    option = get_board_options()["by_key"][key]
    return {value["value"] for value in option["values"]}


def validate_options(payload: dict | None = None, base: dict | None = None) -> dict:
    info = get_board_options()
    defaults = info["defaults"]
    if base is None:
        base = defaults
    if payload is None:
        payload = {}
    if not isinstance(payload, dict):
        raise OptionsError("options must be an object")

    unknown = sorted(set(payload) - set(SETTING_KEYS) - set(FIXED_OPTIONS))
    if unknown:
        raise OptionsError(f"unknown option(s): {', '.join(unknown)}")

    for key, fixed in FIXED_OPTIONS.items():
        if key in payload and payload[key] != fixed:
            raise OptionsError(f"{key} is fixed to {fixed!r}")

    merged: dict[str, str] = {}
    for key in SETTING_KEYS:
        value = payload.get(key, base.get(key, defaults[key]))
        if value not in _allowed_values(key):
            allowed = ", ".join(sorted(_allowed_values(key)))
            raise OptionsError(f"{key}={value!r} is not allowed; allowed: {allowed}")
        merged[key] = value
    merged.update(FIXED_OPTIONS)
    return {key: merged[key] for key in MENU_KEYS}


def target_compatible(options: dict) -> bool:
    return all(options.get(key) == value for key, value in TARGET_MENU.items())


def fqbn_for(options: dict) -> str:
    suffix = ",".join(f"{key}={options[key]}" for key in MENU_KEYS)
    return f"{BOARD_ID}:{suffix}"


def load_settings() -> dict:
    defaults = get_board_options()["defaults"]
    raw = _read_json(SETTINGS_PATH, {})
    if not isinstance(raw, dict):
        raw = {}
    try:
        saved = {key: raw[key] for key in SETTING_KEYS if key in raw}
        options = validate_options(saved, defaults)
    except OptionsError:
        options = dict(defaults)
    updated_at = raw.get("updated_at") if isinstance(raw.get("updated_at"), str) else utc_now()
    persisted = {key: options[key] for key in SETTING_KEYS}
    current = {key: raw.get(key) for key in SETTING_KEYS}
    extra = set(raw) - set(SETTING_KEYS) - {"updated_at"}
    if extra or current != persisted or not SETTINGS_PATH.exists():
        _write_json(SETTINGS_PATH, {**persisted, "updated_at": updated_at})
    return {**options, "updated_at": updated_at}


def save_settings(payload: dict) -> dict:
    current = load_settings()
    options = validate_options(payload, current)
    updated_at = utc_now()
    persisted = {key: options[key] for key in SETTING_KEYS}
    _write_json(SETTINGS_PATH, {**persisted, "updated_at": updated_at})
    return {**options, "updated_at": updated_at}


def reset_settings() -> dict:
    return save_settings(get_board_options()["defaults"])


def load_seeds() -> list[dict]:
    raw = _read_json(SEEDS_PATH, [])
    if not isinstance(raw, list):
        return []
    seeds = []
    seen: set[str] = set()
    for entry in raw:
        if not isinstance(entry, dict):
            continue
        slug = entry.get("slug")
        if not isinstance(slug, str) or not SLUG_RE.match(slug) or slug in seen:
            continue
        source_url = entry.get("source_url")
        commit = entry.get("commit")
        if not isinstance(source_url, str) or not isinstance(commit, str):
            continue
        if not re.fullmatch(r"[0-9a-f]{40}", commit):
            continue
        try:
            repo_name(source_url)
        except BuildError:
            continue
        subdir = entry.get("sketch_subdir", ".")
        if not isinstance(subdir, str) or Path(subdir).is_absolute() or ".." in Path(subdir).parts:
            continue
        commit_date = entry.get("commit_date")
        if not isinstance(commit_date, str):
            commit_date = ""
        seen.add(slug)
        seeds.append(
            {
                "slug": slug,
                "title": entry.get("title", slug),
                "author": entry.get("author", ""),
                "source_url": source_url,
                "commit": commit,
                "commit_date": commit_date,
                "sketch_subdir": subdir,
                "category": entry.get("category", "Other"),
                "license": entry.get("license", "Unknown"),
                "notes": entry.get("notes", ""),
            }
        )
    return seeds


def get_seed(slug: str) -> dict:
    if not isinstance(slug, str) or not SLUG_RE.match(slug):
        raise BuildError("SOURCE_NOT_FOUND", f"invalid slug: {slug!r}")
    for seed in load_seeds():
        if seed["slug"] == slug:
            return seed
    raise BuildError("SOURCE_NOT_FOUND", f"unknown game: {slug}")


def repo_name(source_url: str) -> str:
    parsed = urlparse(source_url)
    if parsed.scheme != "https" or parsed.hostname not in ALLOWED_SOURCE_HOSTS:
        raise BuildError("SOURCE_FETCH_FAILED", f"source host is not allowed: {source_url}")
    name = Path(parsed.path.rstrip("/")).stem
    if not re.fullmatch(r"[A-Za-z0-9._-]{1,100}", name) or name in {".", ".."}:
        raise BuildError("SOURCE_FETCH_FAILED", f"invalid repository name: {source_url}")
    return name


def checkout_dir(seed: dict) -> Path:
    return SKETCH_ROOT / repo_name(seed["source_url"])


def patch_files(slug: str) -> list[Path]:
    directory = PATCH_ROOT / slug
    if not directory.is_dir():
        return []
    return sorted(path for path in directory.glob("*.patch") if path.is_file())


def patch_signature(slug: str) -> str | None:
    files = patch_files(slug)
    if not files:
        return None
    digest = hashlib.sha256()
    for path in files:
        digest.update(path.name.encode("utf-8"))
        digest.update(b"\0")
        digest.update(path.read_bytes())
        digest.update(b"\0")
    return digest.hexdigest()


def build_id_for(seed: dict, options: dict) -> str:
    canonical = {key: options[key] for key in MENU_KEYS}
    payload = {
        "slug": seed["slug"],
        "commit": seed["commit"],
        "options": canonical,
        "toolchain": _toolchain(),
    }
    signature = patch_signature(seed["slug"])
    if signature is not None:
        payload["patches"] = signature
    return hashlib.sha256(json.dumps(payload, sort_keys=True).encode("utf-8")).hexdigest()[:16]


def build_dir_for(slug: str, build_id: str) -> Path:
    return LIBRARY / slug / "builds" / build_id


def _git_head(directory: Path) -> str | None:
    try:
        raw = subprocess.check_output(
            ["git", "-C", str(directory), "rev-parse", "HEAD"],
            text=True,
            timeout=15,
        )
        return raw.strip()
    except (OSError, subprocess.SubprocessError):
        return None


async def _run(
    command: list[str],
    timeout: float,
    on_line=None,
    error_code: str = "BUILD_FAILED",
    cwd: Path | str | None = None,
) -> tuple[int, list[str]]:
    process = await asyncio.create_subprocess_exec(
        *command,
        stdout=asyncio.subprocess.PIPE,
        stderr=asyncio.subprocess.STDOUT,
        cwd=None if cwd is None else str(cwd),
    )
    lines: list[str] = []

    async def consume() -> None:
        assert process.stdout is not None
        while True:
            raw = await process.stdout.readline()
            if not raw:
                break
            line = raw.decode("utf-8", "replace").rstrip()
            lines.append(line)
            if on_line:
                on_line(line)

    try:
        await asyncio.wait_for(consume(), timeout=timeout)
        returncode = await asyncio.wait_for(process.wait(), timeout=15)
    except asyncio.TimeoutError as exc:
        process.kill()
        await process.wait()
        raise BuildError(
            error_code,
            f"command timed out after {timeout:.0f}s: {' '.join(command[:3])}",
        ) from exc
    return returncode, lines


async def _clone(seed: dict, destination: Path, on_line) -> None:
    destination.parent.mkdir(parents=True, exist_ok=True)
    if destination.exists():
        shutil.rmtree(destination)
    on_line(f"Downloading {seed['source_url']}")
    returncode, lines = await _run(
        ["git", "clone", "--depth", "1", "--no-tags", seed["source_url"], str(destination)],
        timeout=300,
        error_code="SOURCE_FETCH_FAILED",
    )
    if returncode != 0:
        shutil.rmtree(destination, ignore_errors=True)
        raise BuildError("SOURCE_FETCH_FAILED", _tail(lines))


def _remove_checkout(directory: Path, on_line) -> None:
    if not directory.exists():
        return
    on_line(f"Removing source checkout {directory.relative_to(ROOT)}")
    try:
        shutil.rmtree(directory)
    except OSError as exc:
        on_line(f"Warning: could not remove source checkout: {exc}")


async def ensure_checkout(seed: dict, on_line) -> Path:
    directory = checkout_dir(seed)
    commit = seed["commit"]

    if not (directory / ".git").exists():
        await _clone(seed, directory, on_line)

    head = _git_head(directory)
    if head != commit:
        on_line(f"Fetching commit {commit[:12]}")
        returncode, lines = await _run(
            ["git", "-C", str(directory), "fetch", "--depth", "1", "--no-tags", "origin", commit],
            timeout=300,
            error_code="SOURCE_FETCH_FAILED",
        )
        if returncode != 0:
            await _clone(seed, directory, on_line)
            returncode, lines = await _run(
                ["git", "-C", str(directory), "fetch", "--depth", "1", "--no-tags", "origin", commit],
                timeout=300,
                error_code="SOURCE_FETCH_FAILED",
            )
            if returncode != 0:
                raise BuildError("SOURCE_FETCH_FAILED", _tail(lines))
        returncode, lines = await _run(
            ["git", "-C", str(directory), "checkout", "--detach", "--force", commit],
            timeout=60,
            error_code="SOURCE_FETCH_FAILED",
        )
        if returncode != 0:
            raise BuildError("SOURCE_FETCH_FAILED", _tail(lines))

    head = _git_head(directory)
    if head != commit:
        raise BuildError(
            "SOURCE_FETCH_FAILED",
            f"checkout is at {head}, expected {commit}",
        )

    sketch = directory if seed["sketch_subdir"] in {".", ""} else directory / seed["sketch_subdir"]
    if not sketch.is_dir():
        raise BuildError("SOURCE_NOT_FOUND", f"sketch directory missing: {seed['sketch_subdir']}")
    inos = sorted(sketch.glob("*.ino"))
    if not inos:
        raise BuildError("SOURCE_NOT_FOUND", f"no .ino file in {seed['sketch_subdir']}")
    return sketch


def _defines_main(path: Path) -> bool:
    try:
        text = path.read_text(encoding="utf-8", errors="ignore")
    except OSError:
        return False
    return bool(re.search(r"\bsetup\s*\(", text) and re.search(r"\bloop\s*\(", text))


def _slug_key(text: str) -> str:
    return re.sub(r"[^a-z0-9]", "", text.lower())


def _main_ino(sketch: Path) -> Path | None:
    inos = sorted(sketch.glob("*.ino"))
    expected = sketch / f"{sketch.name}.ino"
    if expected in inos:
        return expected
    if len(inos) == 1:
        return inos[0]
    defining = [path for path in inos if _defines_main(path)]
    if len(defining) == 1:
        return defining[0]
    if len(defining) > 1:
        folder = _slug_key(sketch.name)
        ranked = sorted(
            defining,
            key=lambda path: (
                0 if _slug_key(path.stem) in folder or folder in _slug_key(path.stem) else 1,
                len(path.stem),
                path.name,
            ),
        )
        return ranked[0]
    return None


_INCLUDE_RE = re.compile(r'#\s*include\s*[<"]([^">]+)[">]')
_SOURCE_SUFFIXES = {".ino", ".h", ".hpp", ".cpp", ".c"}


def _source_files(root: Path) -> list[Path]:
    return [
        path
        for path in root.rglob("*")
        if path.is_file() and path.suffix.lower() in _SOURCE_SUFFIXES
    ]


def _include_index(root: Path) -> tuple[dict[str, Path], dict[str, list[Path]]]:
    by_path: dict[str, Path] = {}
    by_name: dict[str, list[Path]] = {}
    for path in root.rglob("*"):
        if not path.is_file():
            continue
        relative = path.relative_to(root)
        by_path[relative.as_posix().lower()] = relative
        by_name.setdefault(relative.name.lower(), []).append(relative)
    return by_path, by_name


_library_headers_cache: dict[str, str] | None = None


def _library_headers() -> dict[str, str]:
    global _library_headers_cache
    if _library_headers_cache is not None:
        return _library_headers_cache
    roots = [
        TOOLS / ".arduino15" / "user" / "libraries",
        TOOLS / ".arduino15" / "libraries",
    ]
    packages = TOOLS / ".arduino15" / "packages"
    if packages.is_dir():
        roots.extend(packages.glob("*/hardware/*/*/libraries"))
        roots.extend(packages.glob("*/hardware/*/*/cores"))
    names: dict[str, set[str]] = {}
    for root in roots:
        if not root.is_dir():
            continue
        for path in root.rglob("*.h"):
            names.setdefault(path.name.lower(), set()).add(path.name)
    _library_headers_cache = {
        key: next(iter(values)) for key, values in names.items() if len(values) == 1
    }
    return _library_headers_cache


def _include_fixes(
    root: Path, by_path: dict[str, Path], by_name: dict[str, list[Path]]
) -> list[tuple[Path, str, str]]:
    """Find includes whose case/separators only resolve on a case-insensitive host."""
    fixes = []
    library_headers = _library_headers()
    for source in _source_files(root):
        text = source.read_text(encoding="utf-8", errors="ignore")
        for include in _INCLUDE_RE.findall(text):
            normal = include.replace("\\", "/")
            exact = (source.parent / normal).exists() or (root / normal).exists()
            if exact and "\\" not in include:
                continue
            relative = by_path.get(normal.lower())
            if relative is None:
                matches = by_name.get(Path(normal).name.lower(), [])
                if len(matches) == 1:
                    relative = matches[0]
                elif len(matches) > 1:
                    continue
                else:
                    library_name = (
                        library_headers.get(normal.lower()) if "/" not in normal else None
                    )
                    if library_name and library_name != include:
                        fixes.append((source, include, library_name))
                    continue
            if include.startswith("<"):
                replacement = relative.as_posix()
            else:
                replacement = os.path.relpath(root / relative, source.parent).replace(os.sep, "/")
            if replacement != include:
                fixes.append((source, include, replacement))
    return fixes


def _needs_include_fix(root: Path) -> bool:
    by_path, by_name = _include_index(root)
    return bool(_include_fixes(root, by_path, by_name))


def _apply_include_fixes(root: Path, emit) -> None:
    by_path, by_name = _include_index(root)
    by_source: dict[Path, list[tuple[str, str]]] = {}
    for source, include, replacement in _include_fixes(root, by_path, by_name):
        by_source.setdefault(source, []).append((include, replacement))
    for source, changes in by_source.items():
        text = source.read_text(encoding="utf-8", errors="ignore")
        for include, replacement in changes:
            pattern = re.compile(
                r'(#\s*include\s*[<"])' + re.escape(include) + r'([">])'
            )
            text = pattern.sub(lambda match: match.group(1) + replacement + match.group(2), text)
            emit(f"Include fixed {include} -> {replacement}")
        source.write_text(text, encoding="utf-8")


def _find_hex(output_dir: Path, sketch: Path) -> Path | None:
    expected = output_dir / f"{sketch.name}.ino.hex"
    if expected.exists():
        return expected
    candidates = [
        path
        for path in output_dir.glob("*.hex")
        if "with_bootloader" not in path.name
    ]
    if not candidates:
        return None
    return max(candidates, key=lambda path: path.stat().st_size)


async def _compile(seed: dict, sketch: Path, options: dict, build_dir: Path, on_line) -> dict:
    fqbn = fqbn_for(options)
    temporary = Path(tempfile.mkdtemp(prefix=f"arduboy-{seed['slug']}-"))
    build_path = temporary / "build"
    output_dir = temporary / "out"
    build_path.mkdir()
    output_dir.mkdir()
    lines: list[str] = []

    def emit(line: str) -> None:
        lines.append(line)
        on_line(line)

    patches = patch_files(seed["slug"])
    main_ino = _main_ino(sketch)
    stage_name = main_ino.stem if main_ino else sketch.name
    extra_mains = [
        path
        for path in sorted(sketch.glob("*.ino"))
        if path != main_ino and _defines_main(path)
    ]
    needs_fix = _needs_include_fix(sketch)
    if patches or stage_name != sketch.name or needs_fix or extra_mains:
        staged = temporary / stage_name
        shutil.copytree(sketch, staged, ignore=shutil.ignore_patterns(".git"))
        for path in extra_mains:
            (staged / path.name).unlink(missing_ok=True)
        _apply_include_fixes(staged, emit)
        for patch in patches:
            emit(f"Applying compatibility patch {patch.name}")
            returncode, patch_lines = await _run(
                ["git", "apply", "--whitespace=nowarn", str(patch)],
                timeout=60,
                on_line=emit,
                cwd=staged,
            )
            if returncode != 0:
                (build_dir / "build.log").write_text(
                    "\n".join(lines) + "\n",
                    encoding="utf-8",
                )
                raise BuildError(
                    "BUILD_FAILED",
                    f"cannot apply {patch.name}: {_tail(patch_lines)}",
                    str(build_dir / "build.log"),
                )
        sketch = staged

    command = [
        str(ARDUINO_CLI),
        "compile",
        "--fqbn",
        fqbn,
        "--build-path",
        str(build_path),
        "--output-dir",
        str(output_dir),
        "--verbose",
        str(sketch),
    ]

    emit(f"Compiling {seed['slug']} with {fqbn}")
    try:
        try:
            returncode, _ = await _run(command, timeout=900, on_line=emit)
        except BuildError as exc:
            (build_dir / "build.log").write_text(
                "$ " + " ".join(command) + "\n\n" + "\n".join(lines) + "\n",
                encoding="utf-8",
            )
            raise BuildError(exc.code, exc.message, str(build_dir / "build.log")) from exc

        log_text = "$ " + " ".join(command) + "\n\n" + "\n".join(lines) + "\n"
        (build_dir / "build.log").write_text(log_text, encoding="utf-8")
        if returncode != 0:
            raise BuildError("BUILD_FAILED", _tail(lines), str(build_dir / "build.log"))

        hex_source = _find_hex(output_dir, sketch)
        if hex_source is None:
            raise BuildError(
                "BUILD_FAILED", "compiler produced no HEX file", str(build_dir / "build.log")
            )
        shutil.copy2(hex_source, build_dir / "game.hex")
    finally:
        shutil.rmtree(temporary, ignore_errors=True)

    hex_target = build_dir / "game.hex"
    try:
        firmware = load_ihex(hex_target)
    except HexError as exc:
        raise BuildError("BUILD_FAILED", f"{exc.code}: {exc.message}", str(build_dir / "build.log")) from exc

    digest = hashlib.sha256(hex_target.read_bytes()).hexdigest()
    return {
        "hex_path": str(hex_target.relative_to(ROOT)),
        "sha256": digest,
        "size_bytes": hex_target.stat().st_size,
        "program_bytes": firmware.data_bytes,
        "max_address": f"0x{firmware.max_address:04X}",
        "patches": [patch.name for patch in patch_files(seed["slug"])],
    }


def _summary(meta: dict) -> dict:
    return {
        "id": meta.get("options_hash"),
        "options_hash": meta.get("options_hash"),
        "commit": meta.get("commit"),
        "options": meta.get("options"),
        "fqbn": meta.get("fqbn"),
        "target_compatible": meta.get("target_compatible", False),
        "hex_path": meta.get("hex_path"),
        "hex_url": f"/api/games/{meta.get('slug')}/hex?build={meta.get('options_hash')}",
        "sha256": meta.get("sha256"),
        "size_bytes": meta.get("size_bytes"),
        "program_bytes": meta.get("program_bytes"),
        "max_address": meta.get("max_address"),
        "build_ok": meta.get("build_ok", False),
        "build_date": meta.get("build_date"),
        "log_path": meta.get("log_path"),
    }


def _update_current(slug: str, build_id: str, meta: dict) -> None:
    path = LIBRARY / slug / "current.json"
    current = _read_json(path, {})
    if not isinstance(current, dict):
        current = {}
    current[build_id] = _summary(meta)
    _write_json(path, current)


def _record_failure(seed: dict, options: dict, build_id: str, error: BuildError) -> None:
    failures = _read_json(FAILURES_PATH, [])
    if not isinstance(failures, list):
        failures = []
    failures = [
        item
        for item in failures
        if not (isinstance(item, dict) and item.get("slug") == seed["slug"] and item.get("options_hash") == build_id)
    ]
    failures.append(
        {
            "slug": seed["slug"],
            "title": seed["title"],
            "commit": seed["commit"],
            "options": options,
            "options_hash": build_id,
            "code": error.code,
            "reason": error.message,
            "log_path": error.log_path,
            "failed_at": utc_now(),
        }
    )
    _write_json(FAILURES_PATH, failures)
    build_dir = build_dir_for(seed["slug"], build_id)
    build_dir.mkdir(parents=True, exist_ok=True)
    _write_json(
        build_dir / "failure.json",
        {
            "code": error.code,
            "reason": error.message,
            "log_path": error.log_path,
            "failed_at": utc_now(),
            "options": options,
        },
    )


def rebuild_index() -> dict:
    seeds = load_seeds()
    failures = _read_json(FAILURES_PATH, [])
    if not isinstance(failures, list):
        failures = []
    games = []
    for seed in seeds:
        builds = []
        directory = LIBRARY / seed["slug"] / "builds"
        if directory.is_dir():
            for meta_path in sorted(directory.glob("*/meta.json")):
                meta = _read_json(meta_path, None)
                if isinstance(meta, dict) and meta.get("build_ok"):
                    builds.append(_summary(meta))
        builds.sort(key=lambda item: item.get("build_date", ""), reverse=True)
        games.append(
            {
                **seed,
                "builds": builds,
                "latest": builds[0] if builds else None,
                "failures": [
                    item
                    for item in failures
                    if isinstance(item, dict) and item.get("slug") == seed["slug"]
                ],
            }
        )
    index = {"generated_at": utc_now(), "games": games}
    _write_json(INDEX_PATH, index)
    return index


def find_build(build_id: str) -> dict | None:
    if not BUILD_ID_RE.match(build_id):
        return None
    for meta_path in LIBRARY.glob(f"*/builds/{build_id}/meta.json"):
        meta = _read_json(meta_path, None)
        if isinstance(meta, dict):
            return {"status": "success" if meta.get("build_ok") else "failed", "build": _summary(meta)}
    for failure in _read_json(FAILURES_PATH, []):
        if isinstance(failure, dict) and failure.get("options_hash") == build_id:
            return {"status": "failed", "error": failure, "lines": []}
    return None


async def build_game(
    seed: dict,
    options: dict | None = None,
    force: bool = False,
    on_line=None,
) -> dict:
    emit = on_line or (lambda message: None)
    requested = dict(options or {})
    requested.pop("updated_at", None)
    options = validate_options(requested, load_settings())
    build_id = build_id_for(seed, options)
    build_dir = build_dir_for(seed["slug"], build_id)
    meta_path = build_dir / "meta.json"

    if not force and meta_path.exists():
        meta = _read_json(meta_path, None)
        if isinstance(meta, dict) and meta.get("build_ok") and (build_dir / "game.hex").exists():
            emit(f"Using cached build {build_id}")
            return {**meta, "cached": True}

    build_dir.mkdir(parents=True, exist_ok=True)
    try:
        sketch = await ensure_checkout(seed, emit)
        compiled = await _compile(seed, sketch, options, build_dir, emit)
        meta = {
            "slug": seed["slug"],
            "title": seed["title"],
            "author": seed["author"],
            "category": seed["category"],
            "license": seed["license"],
            "commit": seed["commit"],
            "source_url": seed["source_url"],
            "sketch_subdir": seed["sketch_subdir"],
            "options": options,
            "options_hash": build_id,
            "fqbn": fqbn_for(options),
            "target_compatible": target_compatible(options),
            "toolchain": _toolchain(),
            "build_ok": True,
            "build_date": utc_now(),
            "log_path": str((build_dir / "build.log").relative_to(ROOT)),
            **compiled,
        }
        _write_json(meta_path, meta)
        _remove_checkout(checkout_dir(seed), emit)
        _update_current(seed["slug"], build_id, meta)
        rebuild_index()
        emit(f"Build complete: {meta['hex_path']}")
        return {**meta, "cached": False}
    except BuildError as exc:
        log_path = build_dir / "build.log"
        if not log_path.exists():
            log_path.write_text(f"{exc.code}: {exc.message}\n", encoding="utf-8")
        if exc.log_path is None:
            exc.log_path = str(log_path.relative_to(ROOT))
        _record_failure(seed, options, build_id, exc)
        rebuild_index()
        raise


class BuildManager:
    def __init__(self) -> None:
        self.busy = False
        self.jobs: dict[str, dict] = {}

    def start(self, seed: dict, options: dict | None = None, force: bool = False) -> dict:
        options = validate_options(options, load_settings())
        build_id = build_id_for(seed, options)
        if self.busy:
            raise BuildError("BUILD_IN_PROGRESS", "another build is already running")
        self.busy = True
        job = {
            "id": build_id,
            "slug": seed["slug"],
            "title": seed["title"],
            "options": options,
            "status": "running",
            "lines": [],
            "result": None,
            "error": None,
            "created_at": utc_now(),
            "finished_at": None,
        }
        self.jobs[build_id] = job
        asyncio.create_task(self._run(job, seed, options, force))
        return job

    async def _run(self, job: dict, seed: dict, options: dict, force: bool) -> None:
        def collect(line: str) -> None:
            job["lines"].append(line)

        try:
            result = await build_game(seed, options, force, on_line=collect)
            job["result"] = _summary(result)
            job["status"] = "success"
        except BuildError as exc:
            job["error"] = {
                "code": exc.code,
                "message": exc.message,
                "log_path": exc.log_path,
            }
            job["status"] = "failed"
        except Exception as exc:
            job["error"] = {"code": "BUILD_FAILED", "message": str(exc), "log_path": None}
            job["status"] = "failed"
        finally:
            job["finished_at"] = utc_now()
            self.busy = False

    def get(self, build_id: str) -> dict | None:
        return self.jobs.get(build_id)
