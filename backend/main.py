"""FastAPI application server for TCam Tesla Dashcam & Sentry Viewer."""

from __future__ import annotations

import ctypes
from ctypes import wintypes
import hashlib
import json
import logging
from logging.handlers import RotatingFileHandler
import math
import os
import platform
import re
import shutil
import string
import subprocess
import sys
import threading
import time
import urllib.request
from datetime import datetime
from pathlib import Path
from typing import Any, Callable
from urllib.parse import urlparse

from fastapi import FastAPI, HTTPException, Query, Request
from fastapi.responses import FileResponse, JSONResponse, Response
from fastapi.staticfiles import StaticFiles
from pydantic import BaseModel

from . import __version__
from .exporter import (
    BEST_ENCODER,
    FFMPEG_EXE,
    build_telemetry_csv,
    build_telemetry_gpx,
    cancel_export_job,
    get_export_job,
    list_export_jobs,
    start_export_job,
)
from .mp4_parser import parse_clip_header
from .scanner import _prune_directory_cache, build_event_detail, scan_workspace

_SUBPROCESS_FLAGS = subprocess.CREATE_NO_WINDOW if os.name == "nt" else 0

IS_FROZEN = bool(getattr(sys, "frozen", False))
BUNDLE_ROOT = Path(getattr(sys, "_MEIPASS", Path(__file__).resolve().parent.parent))
FRONTEND_DIR = BUNDLE_ROOT / "frontend"


def _resolve_data_dir() -> Path:
    env_dir = os.environ.get("TCAM_DATA_DIR", "").strip()
    if env_dir:
        d = Path(env_dir)
    elif os.name == "nt":
        base = Path(os.environ.get("LOCALAPPDATA") or (Path.home() / "AppData" / "Local"))
        d = base / "TCam"
    else:
        d = Path.home() / ".config" / "tcam"
    d.mkdir(parents=True, exist_ok=True)
    return d


APP_DATA_DIR = _resolve_data_dir()
CACHE_DIR = APP_DATA_DIR / "cache"
CONFIG_FILE = APP_DATA_DIR / "config.json"
LOG_FILE = APP_DATA_DIR / "logs" / "tcam.log"
DEFAULT_EXPORTS_DIR = Path.home() / "Videos" / "TCam"


def _init_logger() -> logging.Logger:
    """Log TCam messages and uvicorn server errors (incl. unhandled API exceptions) to tcam.log."""
    log = logging.getLogger("tcam")
    if log.handlers:
        return log
    log.setLevel(logging.INFO)
    try:
        LOG_FILE.parent.mkdir(parents=True, exist_ok=True)
        handler = RotatingFileHandler(LOG_FILE, maxBytes=512 * 1024, backupCount=2, encoding="utf-8")
        handler.setFormatter(logging.Formatter("%(asctime)s [%(levelname)s] %(name)s: %(message)s"))
        log.addHandler(handler)
        # uvicorn reports unhandled exceptions ("Exception in ASGI application") via uvicorn.error
        uv_err = logging.getLogger("uvicorn.error")
        if handler not in uv_err.handlers:
            uv_err.addHandler(handler)
    except OSError:
        pass
    return log


logger = _init_logger()


def _mask_private_paths(text: str) -> str:
    """Replace the user's home folder / user name in diagnostic text (for public bug reports)."""
    try:
        home = str(Path.home())
        if home and len(home) > 3:
            text = re.sub(re.escape(home), "~", text, flags=re.IGNORECASE)
        user = os.environ.get("USERNAME") or os.environ.get("USER") or ""
        if len(user) >= 3:
            text = re.sub(rf"(?<![A-Za-z0-9]){re.escape(user)}(?![A-Za-z0-9])", "<user>", text, flags=re.IGNORECASE)
    except Exception:
        pass
    return text

DEFAULT_CONFIG: dict[str, Any] = {
    "root_dir": "",
    "exports_dir": str(DEFAULT_EXPORTS_DIR),
    "speed_unit": "kmh",
    "mirror_rear_side": True,
    "show_hud": True,
    "show_minimap": True,
    "use_recycle_bin": True,
    "favorite_dirs": [],
    # Opt-in: only when enabled does TCam contact api.github.com to look for a newer release
    "check_updates": False,
}

GITHUB_REPO = "Aminomed/TCam"
RELEASES_URL = f"https://github.com/{GITHUB_REPO}/releases"
LATEST_RELEASE_API = f"https://api.github.com/repos/{GITHUB_REPO}/releases/latest"
UPDATE_CHECK_TTL_SEC = 6 * 3600

app = FastAPI(title="TCam – Tesla Dashcam & Sentry Viewer", version=__version__)

logger.info(
    "TCam %s gestartet (Python %s, frozen=%s, Encoder=%s, OS=%s)",
    __version__,
    platform.python_version(),
    IS_FROZEN,
    BEST_ENCODER,
    platform.platform(),
)


# Defence in depth against injected markup (e.g. a crafted event.json on a USB stick):
# only TCam's own scripts may run, and the page may only talk to TCam's own server.
# Map tiles are the single external resource (img-src). The Referrer-Policy keeps the
# browser default because the OSM tile usage policy asks web apps not to suppress the Referer.
CONTENT_SECURITY_POLICY = "; ".join(
    [
        "default-src 'self'",
        "script-src 'self'",
        "style-src 'self' 'unsafe-inline'",
        "img-src 'self' data: blob: https://tile.openstreetmap.org",
        "media-src 'self' blob:",
        "connect-src 'self'",
        "font-src 'self' data:",
        "object-src 'none'",
        "base-uri 'none'",
        "frame-ancestors 'none'",
        "form-action 'self'",
    ]
)
SECURITY_HEADERS = {
    "Content-Security-Policy": CONTENT_SECURITY_POLICY,
    "X-Content-Type-Options": "nosniff",
    "Referrer-Policy": "strict-origin-when-cross-origin",
    "X-Frame-Options": "DENY",
}


def _with_security_headers(response):
    for name, value in SECURITY_HEADERS.items():
        response.headers.setdefault(name, value)
    return response


@app.middleware("http")
async def _localhost_security_guard(request: Request, call_next):
    """Restrict access to loopback Host headers, block cross-origin mutating requests, add security headers."""
    raw_host = request.headers.get("host", "")
    host_only = raw_host.rsplit(":", 1)[0].strip("[]").lower() if ":" in raw_host and not raw_host.startswith("[") else raw_host.split("]")[0].lstrip("[").lower()
    if host_only not in ("127.0.0.1", "localhost"):
        return _with_security_headers(JSONResponse({"detail": "Ungültiger Host-Header."}, status_code=403))

    # Fetch-Metadata: API-Aufrufe, die eine fremde Webseite im Browser auslöst, ablehnen.
    # (Die App selbst sendet same-origin bzw. bei direkter Navigation "none".)
    if request.url.path.startswith("/api/") and request.headers.get("sec-fetch-site", "").lower() == "cross-site":
        return _with_security_headers(JSONResponse({"detail": "Fremde Website verweigert."}, status_code=403))

    if request.method in ("POST", "PUT", "DELETE", "PATCH"):
        origin = request.headers.get("origin")
        if origin:
            parsed_host = (urlparse(origin).hostname or "").lower()
            if parsed_host not in ("127.0.0.1", "localhost"):
                return _with_security_headers(JSONResponse({"detail": "Fremde Origin verweigert."}, status_code=403))

    return _with_security_headers(await call_next(request))


_STATE_LOCK = threading.Lock()
_EVENT_INDEX: dict[str, dict[str, Any]] = {}
_THUMB_SEM = threading.Semaphore(2)
_NATIVE_PICKER_FN: Callable[[str], str] | None = None


def set_folder_picker(fn: Callable[[str], str] | None) -> None:
    """Register a native folder picker callback (used by WebView2 desktop shell)."""
    global _NATIVE_PICKER_FN
    _NATIVE_PICKER_FN = fn

_PLACEHOLDER_THUMB_SVG = (
    '<svg xmlns="http://www.w3.org/2000/svg" viewBox="0 0 160 112">'
    '<rect width="160" height="112" fill="#0d1118"/>'
    '<g fill="none" stroke="#475467" stroke-width="3" stroke-linecap="round" stroke-linejoin="round">'
    '<rect x="44" y="34" width="50" height="44" rx="6"/>'
    '<polygon points="94,48 116,36 116,76 94,64"/>'
    "</g></svg>"
)


def _detect_default_teslacam_dir() -> str:
    if os.name != "nt":
        return ""
    try:
        bitmask = ctypes.windll.kernel32.GetLogicalDrives()
        fallback = ""
        for idx, letter in enumerate(string.ascii_uppercase):
            if not (bitmask & (1 << idx)):
                continue
            drive_root = Path(f"{letter}:\\")
            dtype = ctypes.windll.kernel32.GetDriveTypeW(str(drive_root))
            sub = drive_root / "TeslaCam"
            if dtype in (2, 3) and sub.is_dir():
                if dtype == 2:
                    return str(sub)
                if not fallback:
                    fallback = str(sub)
        return fallback
    except Exception:
        return ""


def _load_config() -> dict[str, Any]:
    cfg = dict(DEFAULT_CONFIG)
    legacy_cfg = BUNDLE_ROOT / ".tcam_config.json"
    if not CONFIG_FILE.is_file() and not IS_FROZEN and not os.environ.get("TCAM_DATA_DIR") and legacy_cfg.is_file():
        try:
            shutil.copy2(legacy_cfg, CONFIG_FILE)
        except OSError:
            pass

    if CONFIG_FILE.is_file():
        try:
            with open(CONFIG_FILE, "r", encoding="utf-8") as f:
                loaded = json.load(f)
            if isinstance(loaded, dict):
                cfg.update(loaded)
        except (OSError, json.JSONDecodeError):
            pass
    elif not os.environ.get("TCAM_DATA_DIR"):
        cfg["root_dir"] = _detect_default_teslacam_dir()

    root_str = str(cfg.get("root_dir") or "").strip()
    if root_str:
        root = Path(root_str)
        if not root.exists() or not root.is_dir():
            cfg["root_dir"] = ""
    else:
        cfg["root_dir"] = ""

    if not cfg.get("exports_dir"):
        cfg["exports_dir"] = str(DEFAULT_EXPORTS_DIR)
    return cfg


def _save_config(cfg: dict[str, Any]) -> None:
    try:
        CONFIG_FILE.parent.mkdir(parents=True, exist_ok=True)
        with open(CONFIG_FILE, "w", encoding="utf-8") as f:
            json.dump(cfg, f, indent=2, ensure_ascii=False)
    except OSError:
        pass


def _refresh_events(root_dir: str) -> list[dict[str, Any]]:
    if not root_dir:
        with _STATE_LOCK:
            _EVENT_INDEX.clear()
        return []
    raw_events = scan_workspace(root_dir)
    with _STATE_LOCK:
        _EVENT_INDEX.clear()
        for ev in raw_events:
            _EVENT_INDEX[ev["id"]] = ev
    # Return public summaries without internal _segments map
    return [{k: v for k, v in ev.items() if not k.startswith("_")} for ev in raw_events]


def _is_path_allowed(target: Path, root_dir: str, exports_dir: str | None = None) -> bool:
    """Verify target path resolves inside the configured root_dir or exports dir."""
    try:
        resolved = target.resolve()
        if root_dir:
            root_res = Path(root_dir).resolve()
            if resolved.is_relative_to(root_res):
                return True
        exports_res = Path(exports_dir or DEFAULT_EXPORTS_DIR).resolve()
        return resolved.is_relative_to(exports_res)
    except (OSError, ValueError):
        return False


class ConfigUpdate(BaseModel):
    root_dir: str | None = None
    exports_dir: str | None = None
    speed_unit: str | None = None
    mirror_rear_side: bool | None = None
    show_hud: bool | None = None
    show_minimap: bool | None = None
    use_recycle_bin: bool | None = None
    favorite_dirs: list[str] | None = None
    check_updates: bool | None = None


class BatchDeleteRequest(BaseModel):
    event_ids: list[str]
    recycle: bool | None = None


class ExportRequest(BaseModel):
    event_id: str
    start_sec: float
    end_sec: float
    layout: str = "grid"
    main_camera: str = "front"
    cameras: list[str] | None = None
    mirror_rear_side: bool = True
    include_hud: bool = True
    include_timestamp: bool = True
    include_minimap: bool = False
    speed_unit: str = "kmh"
    quality: str = "balanced"


class OpenFolderRequest(BaseModel):
    path: str | None = None


@app.get("/api/config")
def api_get_config() -> dict[str, Any]:
    cfg = _load_config()
    cfg["encoder"] = BEST_ENCODER
    cfg["version"] = __version__
    return cfg


# ---------------------------------------------------------------------------
# Optional update check (opt-in, see DEFAULT_CONFIG["check_updates"])
# ---------------------------------------------------------------------------
_UPDATE_CACHE: dict[str, Any] = {"result": None, "fetched_at": 0.0}
_UPDATE_LOCK = threading.Lock()


def _parse_version(text: str) -> tuple[int, int, int]:
    """'v1.2.3' / '1.2.3' / '1.2' / '1.2.3-beta+meta' -> (1, 2, 3); invalid -> (0, 0, 0)."""
    m = re.match(r"^\s*v?(\d+)(?:\.(\d+))?(?:\.(\d+))?", str(text or ""))
    if not m:
        return (0, 0, 0)
    return (int(m.group(1)), int(m.group(2) or 0), int(m.group(3) or 0))


def _fetch_latest_release(timeout: float = 5.0) -> dict[str, Any]:
    """Ask GitHub for the newest published release. Raises on any network/HTTP/JSON error."""
    req = urllib.request.Request(
        LATEST_RELEASE_API,
        headers={
            "User-Agent": f"TCam/{__version__} (+https://github.com/{GITHUB_REPO})",
            "Accept": "application/vnd.github+json",
        },
    )
    with urllib.request.urlopen(req, timeout=timeout) as resp:
        data = json.loads(resp.read().decode("utf-8"))
    if not isinstance(data, dict) or not data.get("tag_name"):
        raise ValueError("Unerwartete Antwort von GitHub (kein tag_name).")
    return {"tag_name": str(data["tag_name"]), "html_url": str(data.get("html_url") or RELEASES_URL)}


_RELEASE_TAG_RE = re.compile(r"^v?\d{1,4}(?:\.\d{1,4}){0,2}(?:[-+][0-9A-Za-z.\-]{1,32})?$")


def _sanitize_release(info: dict[str, Any]) -> tuple[str, str]:
    """Validate what GitHub returned: plain version tag, URL only inside this repo."""
    tag = str(info.get("tag_name") or "").strip()
    if not _RELEASE_TAG_RE.match(tag):
        raise ValueError("Unerwartete Versionsangabe von GitHub.")
    url = str(info.get("html_url") or "")
    if not url.startswith(f"https://github.com/{GITHUB_REPO}/"):
        url = RELEASES_URL
    return tag.lstrip("vV"), url


def check_for_update(force: bool = False) -> dict[str, Any]:
    """Return update info. Without opt-in (and without force) no network request is made."""
    enabled = bool(_load_config().get("check_updates"))
    result: dict[str, Any] = {
        "enabled": enabled,
        "current": __version__,
        "latest": None,
        "update_available": False,
        "url": None,
        "checked_at": None,
        "error": None,
    }
    if not enabled and not force:
        return result

    with _UPDATE_LOCK:
        cached = _UPDATE_CACHE.get("result")
        fresh = cached is not None and (time.time() - float(_UPDATE_CACHE.get("fetched_at") or 0.0)) < UPDATE_CHECK_TTL_SEC
        if fresh and not force:
            return {**cached, "enabled": enabled, "current": __version__}
        try:
            latest, url = _sanitize_release(_fetch_latest_release())
            result["latest"] = latest
            result["update_available"] = _parse_version(latest) > _parse_version(__version__)
            result["url"] = url
        except Exception as exc:
            result["error"] = f"Update-Prüfung fehlgeschlagen: {exc}"
            logger.warning("Update-Prüfung fehlgeschlagen: %s", exc)
        result["checked_at"] = datetime.now().isoformat(timespec="seconds")
        if result["error"] is None:
            _UPDATE_CACHE["result"] = dict(result)
            _UPDATE_CACHE["fetched_at"] = time.time()
            if result["update_available"]:
                logger.info("Neue TCam-Version verfügbar: %s (installiert: %s)", result["latest"], __version__)
        return result


@app.get("/api/update-check")
def api_update_check(force: int = 0) -> dict[str, Any]:
    return check_for_update(force=bool(force))


@app.get("/api/diagnostics")
def api_diagnostics() -> dict[str, Any]:
    """Return privacy-safe diagnostic details for bug reports."""
    cfg = _load_config()
    log_tail = ""
    if LOG_FILE.is_file():
        try:
            lines = LOG_FILE.read_text(encoding="utf-8", errors="ignore").splitlines()
            log_tail = "\n".join(lines[-60:])
        except OSError:
            pass
    report = [
        f"TCam Version: {__version__}",
        f"OS: {platform.platform()}",
        f"Python: {platform.python_version()} (frozen={IS_FROZEN})",
        f"Encoder: {BEST_ENCODER}",
        f"Options: hud={cfg.get('show_hud')}, map={cfg.get('show_minimap')}, recycle={cfg.get('use_recycle_bin')}",
    ]
    if log_tail:
        report.append("--- Letzte Log-Einträge ---")
        report.append(log_tail)
    else:
        report.append("(Keine Log-Einträge vorhanden)")
    return {"version": __version__, "text": _mask_private_paths("\n".join(report))}


@app.post("/api/config")
def api_update_config(body: ConfigUpdate) -> dict[str, Any]:
    cfg = _load_config()
    if body.root_dir is not None:
        raw_root = body.root_dir.strip().strip('"')
        if raw_root == "":
            cfg["root_dir"] = ""
        else:
            p = Path(raw_root)
            if not p.exists() or not p.is_dir():
                raise HTTPException(status_code=400, detail=f"Ordner existiert nicht: {body.root_dir}")
            cfg["root_dir"] = str(p.resolve())
    if body.exports_dir is not None:
        exp_raw = body.exports_dir.strip().strip('"')
        if exp_raw:
            cfg["exports_dir"] = str(Path(exp_raw).resolve())
    if body.speed_unit in ("kmh", "mph"):
        cfg["speed_unit"] = body.speed_unit
    if body.mirror_rear_side is not None:
        cfg["mirror_rear_side"] = body.mirror_rear_side
    if body.show_hud is not None:
        cfg["show_hud"] = body.show_hud
    if body.show_minimap is not None:
        cfg["show_minimap"] = body.show_minimap
    if body.use_recycle_bin is not None:
        cfg["use_recycle_bin"] = body.use_recycle_bin
    if body.check_updates is not None:
        cfg["check_updates"] = bool(body.check_updates)
    if body.favorite_dirs is not None:
        cleaned: list[str] = []
        seen: set[str] = set()
        for raw_p in body.favorite_dirs:
            norm = str(raw_p).strip().strip('"')
            if not norm:
                continue
            key = norm.lower()
            if key not in seen:
                seen.add(key)
                cleaned.append(norm)
        cfg["favorite_dirs"] = cleaned
    _save_config(cfg)
    cfg["encoder"] = BEST_ENCODER
    cfg["version"] = __version__
    return cfg


def _has_teslacam_content(folder: Path) -> bool:
    try:
        for entry in folder.iterdir():
            if entry.is_dir() and (
                entry.name in ("SavedClips", "SentryClips", "RecentClips")
                or re.match(r"^\d{4}-\d{2}-\d{2}_\d{2}-\d{2}-\d{2}$", entry.name)
            ):
                return True
            if entry.is_file() and entry.suffix.lower() == ".mp4":
                return True
    except OSError:
        pass
    return False


@app.get("/api/folders/quick-access")
def api_quick_access_folders() -> dict[str, Any]:
    """Return bookmarked favorite folders and detected TeslaCam / USB drives."""
    cfg = _load_config()
    favorites: list[dict[str, Any]] = []
    for raw_p in cfg.get("favorite_dirs", []):
        p = Path(raw_p)
        favorites.append({
            "path": raw_p,
            "label": p.name or raw_p,
            "exists": p.is_dir(),
        })

    detected_drives: list[dict[str, Any]] = []
    seen_paths: set[str] = set()

    if os.name == "nt":
        try:
            bitmask = ctypes.windll.kernel32.GetLogicalDrives()
            for idx, letter in enumerate(string.ascii_uppercase):
                if not (bitmask & (1 << idx)):
                    continue
                drive_root = Path(f"{letter}:\\")
                dtype = ctypes.windll.kernel32.GetDriveTypeW(str(drive_root))
                if dtype not in (2, 3):
                    continue
                teslacam_sub = drive_root / "TeslaCam"
                if teslacam_sub.is_dir():
                    resolved = str(teslacam_sub)
                    if resolved.lower() not in seen_paths:
                        seen_paths.add(resolved.lower())
                        detected_drives.append({
                            "path": resolved,
                            "label": f"TeslaCam ({letter}:)",
                            "kind": "teslacam",
                            "is_removable": dtype == 2,
                        })
                elif dtype == 2 and drive_root.is_dir():
                    has_clips = any((drive_root / sub).is_dir() for sub in ("SavedClips", "SentryClips", "RecentClips"))
                    resolved = str(drive_root)
                    if resolved.lower() not in seen_paths:
                        seen_paths.add(resolved.lower())
                        detected_drives.append({
                            "path": resolved,
                            "label": f"USB-Stick ({letter}:)" + (" • TeslaCam" if has_clips else ""),
                            "kind": "usb",
                            "is_removable": True,
                        })
        except Exception:
            pass

    if not IS_FROZEN and _has_teslacam_content(BUNDLE_ROOT):
        app_str = str(BUNDLE_ROOT.resolve())
        if app_str.lower() not in seen_paths:
            detected_drives.append({
                "path": app_str,
                "label": "Projekt-Beispielordner",
                "kind": "sample",
                "is_removable": False,
            })

    return {
        "current_dir": cfg["root_dir"],
        "favorites": favorites,
        "detected_drives": detected_drives,
    }


@app.post("/api/pick-folder")
def api_pick_folder() -> dict[str, Any]:
    """Open native Windows folder selection dialog via WebView2 callback or safe subprocess."""
    cfg = _load_config()
    initial = cfg.get("root_dir") or str(Path.home())
    try:
        if _NATIVE_PICKER_FN is not None:
            selected = (_NATIVE_PICKER_FN(initial) or "").strip()
        elif IS_FROZEN:
            proc = subprocess.run(
                [sys.executable, "--pick-folder", initial],
                capture_output=True,
                text=True,
                timeout=120,
                creationflags=_SUBPROCESS_FLAGS,
            )
            selected = proc.stdout.strip()
        else:
            script = (
                "import tkinter as tk; from tkinter import filedialog; "
                "root = tk.Tk(); root.withdraw(); root.attributes('-topmost', True); "
                f"sel = filedialog.askdirectory(initialdir={initial!r}, title='TeslaCam-Ordner auswählen'); "
                "print(sel or '')"
            )
            proc = subprocess.run(
                [sys.executable, "-c", script],
                capture_output=True,
                text=True,
                timeout=120,
                creationflags=_SUBPROCESS_FLAGS,
            )
            selected = proc.stdout.strip()

        if not selected:
            return {"cancelled": True, "root_dir": cfg["root_dir"]}
        sel_path = Path(selected)
        if not sel_path.is_dir():
            return {"cancelled": True, "root_dir": cfg["root_dir"]}
        cfg["root_dir"] = str(sel_path.resolve())
        _save_config(cfg)
        return {"cancelled": False, "root_dir": cfg["root_dir"]}
    except Exception as exc:
        logger.exception("Ordnerdialog fehlgeschlagen")
        raise HTTPException(status_code=500, detail=f"Ordnerdialog konnte nicht geöffnet werden: {exc}")


@app.get("/api/events")
def api_list_events() -> dict[str, Any]:
    cfg = _load_config()
    if not cfg["root_dir"]:
        _refresh_events("")
        return {"root_dir": "", "events": []}
    events = _refresh_events(cfg["root_dir"])
    return {"root_dir": cfg["root_dir"], "events": events}


@app.get("/api/events/{event_id}/detail")
def api_event_detail(event_id: str) -> dict[str, Any]:
    with _STATE_LOCK:
        ev = _EVENT_INDEX.get(event_id)
    if not ev:
        cfg = _load_config()
        _refresh_events(cfg["root_dir"])
        with _STATE_LOCK:
            ev = _EVENT_INDEX.get(event_id)
    if not ev:
        raise HTTPException(status_code=404, detail="Event nicht gefunden.")

    detail = build_event_detail(ev, CACHE_DIR)
    # Build playable relative URLs for each camera file
    for seg in detail["segments"]:
        for cam, info in seg["cameras"].items():
            info["url"] = f"/api/video?path={_url_encode_path(info['path'])}"
    return detail


def _url_encode_path(p: str) -> str:
    from urllib.parse import quote
    return quote(p, safe="")


def _pick_thumb_source(ev: dict[str, Any]) -> str:
    segments_map: dict[str, dict[str, str]] = ev.get("_segments", {})
    if not segments_map:
        return ""
    seg_keys = sorted(segments_map.keys())
    target_seg = seg_keys[len(seg_keys) // 2] if ev.get("category") == "RecentClips" else seg_keys[-1]
    cam_map = segments_map.get(target_seg, {})
    if not cam_map:
        return ""
    prio = [ev.get("trigger_camera") or "", "front", "left_repeater", "right_repeater", "back"]
    for cam in prio:
        if cam and cam in cam_map:
            return cam_map[cam]
    return next(iter(cam_map.values()))


@app.get("/api/events/{event_id}/thumb")
def api_event_thumb(event_id: str) -> Response:
    with _STATE_LOCK:
        ev = _EVENT_INDEX.get(event_id)
    if not ev:
        cfg = _load_config()
        _refresh_events(cfg["root_dir"])
        with _STATE_LOCK:
            ev = _EVENT_INDEX.get(event_id)
    if not ev:
        raise HTTPException(status_code=404, detail="Event nicht gefunden.")

    thumb = ev.get("thumb_path", "")
    if thumb and Path(thumb).is_file():
        return FileResponse(thumb, media_type="image/png")

    src_mp4 = _pick_thumb_source(ev)
    if src_mp4 and Path(src_mp4).is_file():
        try:
            st = os.stat(src_mp4)
            key_hash = hashlib.sha1(f"{src_mp4}:{st.st_size}:{int(st.st_mtime)}".encode("utf-8")).hexdigest()[:10]
            thumbs_dir = CACHE_DIR / "thumbs"
            thumbs_dir.mkdir(parents=True, exist_ok=True)
            cached_jpg = thumbs_dir / f"{event_id}_{key_hash}.jpg"

            if not (cached_jpg.is_file() and cached_jpg.stat().st_size > 0):
                if st.st_size > 1024:
                    with _THUMB_SEM:
                        if not (cached_jpg.is_file() and cached_jpg.stat().st_size > 0):
                            hdr = parse_clip_header(src_mp4)
                            if ev.get("category") != "RecentClips" and hdr.duration > 12.0:
                                seek_sec = max(0.2, hdr.duration - 10.0)
                            else:
                                seek_sec = max(0.0, hdr.duration * 0.4)
                            subprocess.run(
                                [
                                    FFMPEG_EXE,
                                    "-y",
                                    "-hide_banner",
                                    "-loglevel",
                                    "error",
                                    "-ss",
                                    f"{seek_sec:.2f}",
                                    "-i",
                                    src_mp4,
                                    "-frames:v",
                                    "1",
                                    "-vf",
                                    "scale=320:-2",
                                    "-q:v",
                                    "4",
                                    str(cached_jpg),
                                ],
                                capture_output=True,
                                timeout=10,
                                creationflags=_SUBPROCESS_FLAGS,
                            )
                            _prune_directory_cache(thumbs_dir, "*.jpg", max_files=400, max_bytes=30 * 1024 * 1024)
            if cached_jpg.is_file() and cached_jpg.stat().st_size > 0:
                try:
                    os.utime(cached_jpg, None)  # recently used -> pruned last
                except OSError:
                    pass
                return FileResponse(cached_jpg, media_type="image/jpeg")
        except Exception as exc:
            logger.warning("Thumbnail-Extraktion fehlgeschlagen: %s", exc)

    return Response(
        content=_PLACEHOLDER_THUMB_SVG,
        media_type="image/svg+xml",
        headers={"Cache-Control": "no-store"},
    )


class _SHFILEOPSTRUCTW(ctypes.Structure):
    _fields_ = [
        ("hwnd", wintypes.HWND),
        ("wFunc", wintypes.UINT),
        ("pFrom", wintypes.LPCWSTR),
        ("pTo", wintypes.LPCWSTR),
        ("fFlags", wintypes.WORD),
        ("fAnyOperationsAborted", wintypes.BOOL),
        ("hNameMappings", wintypes.LPVOID),
        ("lpszProgressTitle", wintypes.LPCWSTR),
    ]


def _move_paths_to_recycle_bin(paths: list[Path], root_dir: str) -> None:
    """Move files or folders into the Windows Recycle Bin safely via SHFileOperationW."""
    existing: list[Path] = []
    for p in paths:
        if not _is_path_allowed(p, root_dir):
            raise HTTPException(status_code=403, detail=f"Löschen außerhalb des Arbeitsordners verweigert: {p}")
        if p.exists():
            existing.append(p.resolve())
    if not existing:
        return

    if os.name != "nt":
        raise HTTPException(status_code=500, detail="Papierkorb wird nur unter Windows unterstützt.")

    joined = "\0".join(str(p) for p in existing) + "\0\0"
    buf = ctypes.create_unicode_buffer(joined)
    FO_DELETE = 3
    FOF_ALLOWUNDO = 0x0040
    FOF_NOCONFIRMATION = 0x0010
    FOF_NOERRORUI = 0x0400
    FOF_SILENT = 0x0004
    flags = FOF_ALLOWUNDO | FOF_NOCONFIRMATION | FOF_NOERRORUI | FOF_SILENT

    last_rc = 0
    for attempt in range(4):
        op = _SHFILEOPSTRUCTW()
        op.hwnd = None
        op.wFunc = FO_DELETE
        op.pFrom = ctypes.cast(buf, wintypes.LPCWSTR)
        op.pTo = None
        op.fFlags = flags
        op.fAnyOperationsAborted = False
        op.hNameMappings = None
        op.lpszProgressTitle = None
        rc = ctypes.windll.shell32.SHFileOperationW(ctypes.byref(op))
        if rc == 0 and not op.fAnyOperationsAborted:
            return
        last_rc = rc
        if attempt < 3:
            time.sleep(0.15)
    raise OSError(f"Papierkorb-Fehlercode {last_rc}")


def _cleanup_event_cache(event_id: str) -> None:
    (CACHE_DIR / f"{event_id}.json").unlink(missing_ok=True)
    thumbs_dir = CACHE_DIR / "thumbs"
    if thumbs_dir.is_dir():
        for thumb_f in thumbs_dir.glob(f"{event_id}_*.jpg"):
            thumb_f.unlink(missing_ok=True)


def _delete_single_event_files(
    ev: dict[str, Any],
    root_dir: str,
    segment_name: str | None,
    use_recycle: bool,
) -> str:
    """Delete or recycle either one segment or a full event, cleaning caches."""
    event_id = ev["id"]
    segments_map: dict[str, dict[str, str]] = ev.get("_segments", {})

    def _safe_unlink(p: Path) -> None:
        if not _is_path_allowed(p, root_dir):
            raise HTTPException(status_code=403, detail=f"Löschen außerhalb des Arbeitsordners verweigert: {p}")
        for attempt in range(4):
            try:
                if p.is_file():
                    p.unlink()
                return
            except OSError:
                if attempt == 3:
                    raise
                time.sleep(0.12)

    if segment_name:
        cam_files = segments_map.get(segment_name)
        if not cam_files:
            raise HTTPException(status_code=404, detail=f"Segment '{segment_name}' nicht gefunden.")
        targets = [Path(fpath) for fpath in cam_files.values()]
        if use_recycle:
            _move_paths_to_recycle_bin(targets, root_dir)
        else:
            for t in targets:
                _safe_unlink(t)
        (CACHE_DIR / f"{event_id}.json").unlink(missing_ok=True)
        return "segment"

    ev_folder = Path(ev["folder"]).resolve()
    root_resolved = Path(root_dir).resolve()

    if use_recycle:
        if ev["category"] != "RecentClips" and ev_folder != root_resolved and _is_path_allowed(ev_folder, root_dir):
            if ev_folder.is_dir():
                _move_paths_to_recycle_bin([ev_folder], root_dir)
        else:
            targets = [Path(fp) for cm in segments_map.values() for fp in cm.values()]
            if ev["category"] != "RecentClips":
                for extra in ("event.json", "thumb.png"):
                    ep = ev_folder / extra
                    if ep.is_file():
                        targets.append(ep)
            _move_paths_to_recycle_bin(targets, root_dir)
    else:
        for cam_files in segments_map.values():
            for fpath in cam_files.values():
                _safe_unlink(Path(fpath))
        if ev["category"] != "RecentClips" and _is_path_allowed(ev_folder, root_dir):
            for extra in ("event.json", "thumb.png"):
                extra_p = ev_folder / extra
                if extra_p.is_file():
                    _safe_unlink(extra_p)
            if ev_folder != root_resolved and ev_folder.is_dir():
                for attempt in range(4):
                    try:
                        if not any(ev_folder.iterdir()):
                            ev_folder.rmdir()
                        else:
                            shutil.rmtree(ev_folder)
                        break
                    except OSError:
                        if attempt == 3:
                            raise
                        time.sleep(0.15)

    _cleanup_event_cache(event_id)
    return "event"


@app.delete("/api/events/{event_id}")
def api_delete_event(
    event_id: str,
    segment_name: str | None = Query(None),
    recycle: bool | None = Query(None),
) -> dict[str, Any]:
    """Delete or recycle an entire event or a single 1-minute segment."""
    cfg = _load_config()
    root_dir = cfg["root_dir"]
    use_recycle = bool(cfg.get("use_recycle_bin", True)) if recycle is None else bool(recycle)

    with _STATE_LOCK:
        ev = _EVENT_INDEX.get(event_id)
    if not ev:
        _refresh_events(root_dir)
        with _STATE_LOCK:
            ev = _EVENT_INDEX.get(event_id)
    if not ev:
        raise HTTPException(status_code=404, detail="Aufnahme nicht gefunden.")

    try:
        kind = _delete_single_event_files(ev, root_dir, segment_name, use_recycle)
    except HTTPException as exc:
        logger.warning("Löschen abgelehnt (%s): %s", ev.get("title", event_id), exc.detail)
        raise
    except OSError as exc:
        logger.error("Löschen fehlgeschlagen (%s, Segment=%s, Papierkorb=%s): %s", ev.get("title", event_id), segment_name, use_recycle, exc)
        raise HTTPException(status_code=500, detail=f"Aufnahme konnte nicht gelöscht werden: {exc}")
    logger.info("Gelöscht: %s (%s, Papierkorb=%s)", ev.get("title", event_id), kind if not segment_name else f"Segment {segment_name}", use_recycle)

    events = _refresh_events(root_dir)
    return {
        "deleted": kind,
        "recycled": use_recycle,
        "event_id": event_id,
        "segment_name": segment_name,
        "events": events,
    }


@app.post("/api/events/batch-delete")
def api_batch_delete_events(body: BatchDeleteRequest) -> dict[str, Any]:
    """Delete or recycle multiple events at once."""
    cfg = _load_config()
    root_dir = cfg["root_dir"]
    use_recycle = bool(cfg.get("use_recycle_bin", True)) if body.recycle is None else bool(body.recycle)

    with _STATE_LOCK:
        missing = any(eid not in _EVENT_INDEX for eid in body.event_ids)
    if missing:
        _refresh_events(root_dir)

    deleted_ids: list[str] = []
    for eid in body.event_ids:
        with _STATE_LOCK:
            ev = _EVENT_INDEX.get(eid)
        if not ev:
            continue
        try:
            _delete_single_event_files(ev, root_dir, None, use_recycle)
            deleted_ids.append(eid)
        except HTTPException as exc:
            logger.warning("Batch-Löschen abgelehnt (%s): %s", ev.get("title", eid), exc.detail)
            raise
        except OSError as exc:
            logger.error("Batch-Löschen fehlgeschlagen bei %s nach %d gelöschten: %s", ev.get("title", eid), len(deleted_ids), exc)
            raise HTTPException(status_code=500, detail=f"Fehler beim Löschen von '{ev.get('title', eid)}': {exc}")

    logger.info("Batch-Löschen: %d Aufnahme(n) entfernt (Papierkorb=%s)", len(deleted_ids), use_recycle)
    events = _refresh_events(root_dir)
    return {
        "deleted_ids": deleted_ids,
        "recycled": use_recycle,
        "events": events,
    }


@app.get("/api/video")
async def api_stream_video(path: str = Query(...)) -> Response:
    """Serve MP4 video files via async Starlette FileResponse with native HTTP 206 Range & caching."""
    cfg = _load_config()
    target = Path(path)
    if target.suffix.lower() != ".mp4" or not target.is_file():
        raise HTTPException(status_code=404, detail="Videodatei nicht gefunden.")
    if not _is_path_allowed(target, cfg["root_dir"]):
        raise HTTPException(status_code=403, detail="Zugriff verweigert.")

    return FileResponse(
        target,
        media_type="video/mp4",
        headers={"Cache-Control": "no-store"},
    )


@app.post("/api/export")
def api_start_export(body: ExportRequest) -> dict[str, Any]:
    if body.layout not in ("single", "grid", "pip"):
        raise HTTPException(status_code=400, detail=f"Unbekanntes Layout: {body.layout}")
    if body.quality not in ("fast_copy", "balanced", "high"):
        raise HTTPException(status_code=400, detail=f"Unbekannte Qualitätsstufe: {body.quality}")
    if not (math.isfinite(body.start_sec) and math.isfinite(body.end_sec)) or body.start_sec < 0:
        raise HTTPException(status_code=400, detail="Ungültige Start- oder Endzeit.")
    if body.end_sec - body.start_sec < 0.2:
        raise HTTPException(status_code=400, detail="Ungültiger Bereich: Die Endzeit muss nach der Startzeit liegen.")

    cfg = _load_config()
    with _STATE_LOCK:
        ev = _EVENT_INDEX.get(body.event_id)
    if not ev:
        _refresh_events(cfg["root_dir"])
        with _STATE_LOCK:
            ev = _EVENT_INDEX.get(body.event_id)
    if not ev:
        raise HTTPException(status_code=404, detail="Event für Export nicht gefunden.")

    detail = build_event_detail(ev, CACHE_DIR)
    total = float(detail.get("total_duration") or 0.0)
    if body.start_sec >= total - 0.2:
        raise HTTPException(status_code=400, detail="Die Startzeit liegt hinter dem Ende der Aufnahme.")
    if body.cameras is not None:
        known = set(detail.get("cameras") or [])
        cams = [c for c in body.cameras if c in known]
        if not cams:
            raise HTTPException(status_code=400, detail="Keine gültige Kamera für den Export ausgewählt.")
        body.cameras = cams
    export_dir = Path(cfg.get("exports_dir") or DEFAULT_EXPORTS_DIR)
    job = start_export_job(detail, export_dir, body.model_dump(), cache_dir=CACHE_DIR)
    logger.info(
        "Export gestartet: %s (%s, %.1f–%.1f s, Qualität=%s, Encoder=%s)",
        job.filename, body.layout, body.start_sec, min(body.end_sec, total), body.quality, job.encoder,
    )
    return {
        "job_id": job.job_id,
        "status": job.status,
        "filename": job.filename,
        "output_path": job.output_path,
        "encoder": job.encoder,
        "event_title": job.event_title,
    }


@app.get("/api/exports")
def api_list_exports() -> dict[str, Any]:
    return {
        "jobs": [
            {
                "job_id": j.job_id,
                "status": j.status,
                "progress": j.progress,
                "message": j.message,
                "output_path": j.output_path,
                "filename": j.filename,
                "error": j.error,
                "encoder": j.encoder,
                "event_title": j.event_title,
            }
            for j in list_export_jobs()
        ]
    }


@app.get("/api/events/{event_id}/telemetry")
def api_export_telemetry(
    event_id: str,
    fmt: str = Query("csv"),
    start_sec: float | None = Query(None),
    end_sec: float | None = Query(None),
) -> Response:
    with _STATE_LOCK:
        ev = _EVENT_INDEX.get(event_id)
    if not ev:
        cfg = _load_config()
        _refresh_events(cfg["root_dir"])
        with _STATE_LOCK:
            ev = _EVENT_INDEX.get(event_id)
    if not ev:
        raise HTTPException(status_code=404, detail="Event nicht gefunden.")

    detail = build_event_detail(ev, CACHE_DIR)
    safe_title = "".join(c if c.isalnum() or c in "-_" else "_" for c in detail.get("title", "TCam"))
    fmt_clean = fmt.strip().lower()
    if fmt_clean == "gpx":
        content = build_telemetry_gpx(detail, start_sec, end_sec)
        return Response(
            content=content,
            media_type="application/gpx+xml",
            headers={"Content-Disposition": f'attachment; filename="TCam_{safe_title}.gpx"'},
        )
    content = build_telemetry_csv(detail, start_sec, end_sec)
    return Response(
        content=content,
        media_type="text/csv; charset=utf-8",
        headers={"Content-Disposition": f'attachment; filename="TCam_{safe_title}.csv"'},
    )


@app.get("/api/export/{job_id}")
def api_export_status(job_id: str) -> dict[str, Any]:
    job = get_export_job(job_id)
    if not job:
        raise HTTPException(status_code=404, detail="Export-Job nicht gefunden.")
    return {
        "job_id": job.job_id,
        "status": job.status,
        "progress": job.progress,
        "message": job.message,
        "output_path": job.output_path,
        "filename": job.filename,
        "error": job.error,
        "encoder": job.encoder,
        "event_title": job.event_title,
    }


@app.post("/api/export/{job_id}/cancel")
def api_export_cancel(job_id: str) -> dict[str, Any]:
    ok = cancel_export_job(job_id)
    if not ok:
        raise HTTPException(status_code=404, detail="Export-Job nicht gefunden.")
    return {"cancelled": True}


@app.get("/api/export/{job_id}/download")
def api_export_download(job_id: str) -> Response:
    job = get_export_job(job_id)
    if not job or job.status != "done" or not Path(job.output_path).is_file():
        raise HTTPException(status_code=404, detail="Exportierte Datei nicht verfügbar.")
    return FileResponse(
        job.output_path,
        media_type="video/mp4",
        filename=job.filename,
    )


@app.post("/api/open-folder")
def api_open_folder(body: OpenFolderRequest) -> dict[str, Any]:
    cfg = _load_config()
    exp_dir = Path(cfg.get("exports_dir") or DEFAULT_EXPORTS_DIR)
    target = Path(body.path) if body.path else exp_dir
    if not _is_path_allowed(target, cfg["root_dir"], str(exp_dir)):
        raise HTTPException(status_code=403, detail="Zugriff außerhalb des erlaubten Ordners verweigert.")
    resolved = target.resolve()
    if resolved.is_file():
        subprocess.Popen(["explorer", "/select,", str(resolved)])
        return {"opened": str(resolved)}
    if resolved.is_dir():
        os.startfile(str(resolved))
        return {"opened": str(resolved)}
    if resolved.is_relative_to(exp_dir.resolve()):
        resolved.mkdir(parents=True, exist_ok=True)
        os.startfile(str(resolved))
        return {"opened": str(resolved)}
    raise HTTPException(status_code=404, detail="Ordner existiert nicht.")


if FRONTEND_DIR.is_dir():
    app.mount("/", StaticFiles(directory=str(FRONTEND_DIR), html=True), name="frontend")
else:
    @app.get("/")
    def _fallback_root():
        return JSONResponse({"status": "TCam backend running; frontend directory missing."})
