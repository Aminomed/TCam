"""TeslaCam directory scanner, timeline builder, and event detail cache."""

from __future__ import annotations

import hashlib
import json
import logging
import math
import os
import re
from datetime import datetime, timedelta
from pathlib import Path
from typing import Any

from .mp4_parser import (
    extract_clip_sei,
    extract_clip_seq_bounds,
    parse_clip_header,
)

logger = logging.getLogger("tcam")

CLIP_NAME_RE = re.compile(
    r"^(\d{4}-\d{2}-\d{2}_\d{2}-\d{2}-\d{2})-([a-zA-Z0-9_]+)\.mp4$"
)
EVENT_DIR_RE = re.compile(r"^\d{4}-\d{2}-\d{2}_\d{2}-\d{2}-\d{2}$")
KNOWN_CAMERAS = [
    "front",
    "back",
    "left_repeater",
    "right_repeater",
    "left_pillar",
    "right_pillar",
]
CAMERA_LABELS = {
    "front": "Front",
    "back": "Heck",
    "left_repeater": "Links",
    "right_repeater": "Rechts",
    "left_pillar": "B-Säule L",
    "right_pillar": "B-Säule R",
}
REASON_LABELS = {
    "vehicle_auto_emergency_braking": "Automatische Notbremsung",
    "sentry_aware_object_detection": "Wächter-Modus: Bewegung erkannt",
    "sentry_aware_accel": "Wächter-Modus: Erschütterung",
    "sentry_locked_handle_pulled": "Wächter-Modus: Türgriff gezogen",
    "user_interaction_dashcam_icon_tapped": "Manuell gespeichert (Dashcam)",
    "user_interaction_dashcam_launcher_action_tapped": "Manuell gespeichert (Dashcam)",
    "user_interaction_honk": "Hupe ausgelöst",
    "user_interaction_dashcam_panel_save": "Manuell gespeichert",
    "vehicle_collision": "Kollision erkannt",
}
CACHE_VERSION = 6  # 6: Peak-Erkennung nutzt ay (längs) für Bremsen und ax (quer)

# Tesla event.json "camera" enum mapping with fallback across 4-cam (HW3) / 6-cam (HW4)
TESLA_CAMERA_ID_CANDIDATES: dict[str, tuple[str, ...]] = {
    "0": ("front",),
    "1": ("front",),
    "2": ("front",),
    "3": ("left_pillar", "left_repeater"),
    "4": ("right_pillar", "right_repeater"),
    "5": ("left_repeater", "left_pillar"),
    "6": ("right_repeater", "right_pillar"),
    "7": ("back",),
}


def _resolve_trigger_camera(raw_cam: Any, available_cameras: list[str]) -> str:
    """Resolve Tesla event.json numeric/string camera field to an available clip camera."""
    if raw_cam is None:
        return ""
    key = str(raw_cam).strip()
    if not key:
        return ""
    if key in available_cameras:
        return key
    for cand in TESLA_CAMERA_ID_CANDIDATES.get(key, ()):
        if cand in available_cameras:
            return cand
    return ""


def _parse_clip_dt(ts_str: str) -> datetime | None:
    """Parse YYYY-MM-DD_HH-MM-SS into datetime."""
    try:
        return datetime.strptime(ts_str, "%Y-%m-%d_%H-%M-%S")
    except ValueError:
        return None


def _parse_event_dt(ts_str: str) -> datetime | None:
    """Parse event.json ISO timestamp into naive local datetime."""
    if not ts_str or not isinstance(ts_str, str):
        return None
    clean = ts_str.strip().rstrip("Z")
    try:
        return datetime.fromisoformat(clean)
    except ValueError:
        return None


def _safe_coord(value: Any, limit: float) -> float | None:
    """Convert an event.json coordinate to float; None for empty/invalid/out-of-range values."""
    try:
        num = float(value)
    except (TypeError, ValueError):
        return None
    if not math.isfinite(num) or abs(num) > limit:
        return None
    return num


def _make_event_id(category: str, key: str, label: str = "") -> str:
    """Create a deterministic, URL-safe event identifier."""
    digest = hashlib.sha1(f"{category}::{key}".encode("utf-8")).hexdigest()[:12]
    base = label or Path(key).name
    safe_key = re.sub(r"[^a-zA-Z0-9_-]", "_", base)[:40]
    return f"{safe_key}_{digest}"


def _group_folder_clips(folder: Path) -> dict[str, dict[str, Path]]:
    """Group MP4 clips inside a folder by segment timestamp -> {camera: Path}."""
    segments: dict[str, dict[str, Path]] = {}
    try:
        entries = list(folder.iterdir())
    except OSError:
        return segments

    for entry in entries:
        if not entry.is_file() or entry.suffix.lower() != ".mp4":
            continue
        match = CLIP_NAME_RE.match(entry.name)
        if not match:
            continue
        seg_ts, cam = match.group(1), match.group(2)
        segments.setdefault(seg_ts, {})[cam] = entry
    return dict(sorted(segments.items()))


def _read_event_json(folder: Path) -> dict[str, Any]:
    """Load event.json if present, returning empty dict on failure."""
    ej = folder / "event.json"
    if not ej.is_file():
        return {}
    try:
        with open(ej, "r", encoding="utf-8") as f:
            data = json.load(f)
            return data if isinstance(data, dict) else {}
    except (OSError, ValueError):  # ValueError covers JSONDecodeError and UnicodeDecodeError
        return {}


def _detect_reason_label(reason: str, category: str) -> str:
    """Map Tesla event reason string to a readable German label."""
    if reason in REASON_LABELS:
        return REASON_LABELS[reason]
    if reason:
        if "sentry" in reason:
            return f"Wächter: {reason.replace('sentry_', '').replace('_', ' ').title()}"
        if "emergency" in reason or "braking" in reason:
            return f"Notbremsung ({reason})"
        return reason.replace("_", " ").capitalize()
    if category == "SentryClips":
        return "Wächter-Aufnahme"
    if category == "SavedClips":
        return "Gespeicherter Clip"
    if category == "RecentClips":
        return "Letzte Fahrt"
    return "Dashcam-Aufnahme"


def _build_event_summary(
    event_id: str,
    category: str,
    title: str,
    folder: Path,
    segments: dict[str, dict[str, Path]],
    event_meta: dict[str, Any] | None = None,
) -> dict[str, Any]:
    """Build lightweight event list summary without scanning video samples."""
    meta = event_meta if event_meta is not None else _read_event_json(folder)
    seg_keys = list(segments.keys())
    cameras: list[str] = []
    seen_cams: set[str] = set()
    for cam_map in segments.values():
        for c in cam_map:
            seen_cams.add(c)
    for c in KNOWN_CAMERAS:
        if c in seen_cams:
            cameras.append(c)
    for c in sorted(seen_cams):
        if c not in cameras:
            cameras.append(c)

    thumb_path = folder / "thumb.png"
    has_thumb = thumb_path.is_file()

    ts_iso = meta.get("timestamp", "")
    if not isinstance(ts_iso, str):
        ts_iso = ""
    dt = _parse_event_dt(ts_iso) or (_parse_clip_dt(seg_keys[-1]) if seg_keys else None)
    display_date = dt.strftime("%d.%m.%Y") if dt else title
    display_time = dt.strftime("%H:%M:%S") if dt else ""

    reason = str(meta.get("reason", ""))
    street = str(meta.get("street", ""))
    city = str(meta.get("city", ""))

    # Quick fallback location from first/last front mp4 udta if event.json absent
    if not city and not street and seg_keys:
        sample_map = segments[seg_keys[-1]]
        sample_file = sample_map.get("front") or next(iter(sample_map.values()))
        hdr = parse_clip_header(str(sample_file))
        street, city = hdr.street, hdr.city

    approx_duration = max(0, (len(seg_keys) - 1) * 60) + 45 if seg_keys else 0
    if seg_keys:
        last_map = segments[seg_keys[-1]]
        last_file = last_map.get("front") or next(iter(last_map.values()))
        last_hdr = parse_clip_header(str(last_file))
        approx_duration = max(1, round((len(seg_keys) - 1) * 59.5 + last_hdr.duration))

    return {
        "id": event_id,
        "category": category,
        "title": title,
        "folder": str(folder),
        "display_date": display_date,
        "display_time": display_time,
        "timestamp": ts_iso or (dt.isoformat() if dt else ""),
        "reason": reason,
        "reason_label": _detect_reason_label(reason, category),
        "city": city,
        "street": street,
        "est_lat": _safe_coord(meta.get("est_lat"), 90.0),
        "est_lon": _safe_coord(meta.get("est_lon"), 180.0),
        "trigger_camera": _resolve_trigger_camera(meta.get("camera"), cameras),
        "trigger_camera_raw": str(meta.get("camera", "")),
        "segment_count": len(seg_keys),
        "approx_duration": approx_duration,
        "cameras": cameras,
        "has_thumb": has_thumb,
        "thumb_path": str(thumb_path) if has_thumb else "",
        "_segments": {k: {c: str(p) for c, p in v.items()} for k, v in segments.items()},
        "_sort_key": dt.isoformat() if dt else title,
    }


def _append_summary(events: list[dict[str, Any]], *args: Any, **kwargs: Any) -> None:
    """Build one event summary; a single broken event is skipped instead of failing the whole scan."""
    try:
        events.append(_build_event_summary(*args, **kwargs))
    except Exception as exc:  # corrupt clip / event.json must not hide all other recordings
        title = args[2] if len(args) > 2 else "?"
        logger.warning("Aufnahme '%s' übersprungen: %s: %s", title, type(exc).__name__, exc)


def scan_workspace(root_dir: str) -> list[dict[str, Any]]:
    """Discover all TeslaCam events inside a given root directory."""
    root = Path(root_dir)
    if not root.exists() or not root.is_dir():
        return []

    events: list[dict[str, Any]] = []

    # 1. Check if root_dir itself is a direct event folder (contains *-cam.mp4 directly)
    direct_segs = _group_folder_clips(root)
    if direct_segs:
        meta = _read_event_json(root)
        reason = str(meta.get("reason", ""))
        cat = "SentryClips" if "sentry" in reason else "SavedClips"
        ev_id = _make_event_id("Clip", str(root))
        _append_summary(events, ev_id, cat, root.name, root, direct_segs, event_meta=meta)

    # 2. Check standard TeslaCam subfolders (SavedClips, SentryClips, RecentClips) and direct event subfolders
    try:
        subdirs = sorted([d for d in root.iterdir() if d.is_dir()], key=lambda d: d.name, reverse=True)
    except OSError:
        subdirs = []

    for sub in subdirs:
        if sub.name.startswith(".") or sub.name == "exports":
            continue

        if sub.name in ("SavedClips", "SentryClips"):
            try:
                children = sorted([c for c in sub.iterdir() if c.is_dir()], key=lambda d: d.name, reverse=True)
            except OSError:
                children = []
            for ev_dir in children:
                segs = _group_folder_clips(ev_dir)
                if segs:
                    ev_id = _make_event_id(sub.name, str(ev_dir))
                    _append_summary(events, ev_id, sub.name, ev_dir.name, ev_dir, segs)

        elif sub.name == "RecentClips":
            recent_segs = _group_folder_clips(sub)
            if recent_segs:
                # Group RecentClips into driving sessions separated by > 180s gaps
                sessions: list[dict[str, dict[str, Path]]] = []
                cur_session: dict[str, dict[str, Path]] = {}
                prev_dt: datetime | None = None
                for seg_ts, cam_map in recent_segs.items():
                    cur_dt = _parse_clip_dt(seg_ts)
                    if prev_dt and cur_dt and (cur_dt - prev_dt).total_seconds() > 180:
                        if cur_session:
                            sessions.append(cur_session)
                        cur_session = {}
                    cur_session[seg_ts] = cam_map
                    prev_dt = cur_dt
                if cur_session:
                    sessions.append(cur_session)

                for sess in sessions:
                    first_ts = next(iter(sess))
                    ev_id = _make_event_id("RecentClips", f"{sub}::{first_ts}", label=first_ts)
                    _append_summary(events, ev_id, "RecentClips", first_ts, sub, sess, event_meta={})
        else:
            # Arbitrary event folder directly inside root (like 2026-11-14_16-02-00)
            segs = _group_folder_clips(sub)
            if segs:
                meta = _read_event_json(sub)
                reason = str(meta.get("reason", ""))
                cat = "SentryClips" if "sentry" in reason else "SavedClips"
                ev_id = _make_event_id(cat, str(sub))
                _append_summary(events, ev_id, cat, sub.name, sub, segs, event_meta=meta)

    events.sort(key=lambda e: e.get("_sort_key", ""), reverse=True)
    return events


def _detect_telemetry_peaks(telemetry: list[dict[str, Any]]) -> list[dict[str, Any]]:
    """Detect notable hard-braking and lateral/longitudinal G-force peaks."""
    if not telemetry:
        return []

    # Tesla SEI axes (verified against speed curve of a real AEB event, corr(dv/dt, ay) = -0.93):
    #   ay = longitudinal, positive while braking/decelerating
    #   ax = lateral
    candidates: list[dict[str, Any]] = []
    for item in telemetry:
        ax = float(item.get("ax", 0.0))
        ay = float(item.get("ay", 0.0))
        speed_kmh = float(item.get("speed_mps", 0.0)) * 3.6
        g_lat = abs(ax)
        g_decel = ay if ay > 0 else 0.0

        # Tesla AEB / hard braking (~3.5+ m/s² decel while moving) or sharp swerve (>4.2 m/s²)
        if g_decel >= 3.2 and speed_kmh > 3.0:
            candidates.append({
                "t": item["t"],
                "type": "brake",
                "severity": round(g_decel, 2),
                "label": f"Starkes Bremsen ({g_decel:.1f} m/s²)",
            })
        elif g_lat >= 4.2 and speed_kmh > 5.0:
            candidates.append({
                "t": item["t"],
                "type": "lateral",
                "severity": round(g_lat, 2),
                "label": f"Starke Querbeschleunigung ({g_lat:.1f} m/s²)",
            })

    # Cluster peaks within 5-second windows, keeping highest severity per window
    peaks: list[dict[str, Any]] = []
    for cand in candidates:
        if peaks and (cand["t"] - peaks[-1]["t"]) < 5.0 and cand["type"] == peaks[-1]["type"]:
            if cand["severity"] > peaks[-1]["severity"]:
                peaks[-1] = cand
        else:
            peaks.append(cand)
    return peaks


def _downsample_route(telemetry: list[dict[str, Any]]) -> list[dict[str, Any]]:
    """Extract compact GPS route points with timeline timestamps for minimap."""
    route: list[dict[str, Any]] = []
    last_lat = 0.0
    last_lon = 0.0
    last_t = -10.0
    for item in telemetry:
        lat = float(item.get("lat", 0.0))
        lon = float(item.get("lon", 0.0))
        if abs(lat) < 0.01 and abs(lon) < 0.01:
            continue
        dt = item["t"] - last_t
        dist_deg = math.hypot(lat - last_lat, lon - last_lon)
        if not route or dt >= 0.6 or dist_deg >= 0.00008:
            route.append({
                "t": item["t"],
                "lat": lat,
                "lon": lon,
                "hdg": item.get("hdg", 0.0),
                "speed_kmh": round(item.get("speed_mps", 0.0) * 3.6, 1),
            })
            last_lat = lat
            last_lon = lon
            last_t = item["t"]
    return route


def _compute_cache_fingerprint(segments: dict[str, dict[str, str]]) -> str:
    """Compute cache invalidation fingerprint from segment file sizes and mtimes."""
    h = hashlib.sha1()
    h.update(str(CACHE_VERSION).encode("ascii"))
    for seg_ts in sorted(segments):
        for cam in sorted(segments[seg_ts]):
            p = segments[seg_ts][cam]
            try:
                st = os.stat(p)
                h.update(f"{seg_ts}:{cam}:{st.st_size}:{int(st.st_mtime)}".encode("utf-8"))
            except OSError:
                h.update(f"{seg_ts}:{cam}:missing".encode("utf-8"))
    return h.hexdigest()


def _prune_directory_cache(
    directory: Path,
    pattern: str,
    max_files: int,
    max_bytes: int,
) -> None:
    """Keep cache directory bounded by file count and total size (least recently used evicted first).

    Cache hits refresh the file mtime, so mtime order equals last-use order.
    """
    if not directory.is_dir():
        return
    entries: list[tuple[float, int, Path]] = []
    total_bytes = 0
    for p in directory.glob(pattern):
        try:
            if not p.is_file():
                continue
            st = p.stat()
            entries.append((st.st_mtime, st.st_size, p))
            total_bytes += st.st_size
        except OSError:
            continue
    if len(entries) <= max_files and total_bytes <= max_bytes:
        return
    entries.sort(key=lambda item: item[0])
    count = len(entries)
    for _mtime, sz, p in entries:
        if count <= max_files and total_bytes <= max_bytes:
            break
        try:
            p.unlink(missing_ok=True)
            count -= 1
            total_bytes -= sz
        except OSError:
            pass


def build_event_detail(event_summary: dict[str, Any], cache_dir: Path) -> dict[str, Any]:
    """Parse segment headers, camera offsets, and full SEI telemetry (with disk cache)."""
    cache_dir.mkdir(parents=True, exist_ok=True)
    segments_map: dict[str, dict[str, str]] = event_summary["_segments"]
    fingerprint = _compute_cache_fingerprint(segments_map)
    cache_file = cache_dir / f"{event_summary['id']}.json"

    if cache_file.is_file():
        try:
            with open(cache_file, "r", encoding="utf-8") as f:
                cached = json.load(f)
            if cached.get("fingerprint") == fingerprint:
                try:
                    os.utime(cache_file, None)  # mark as recently used for cache pruning
                except OSError:
                    pass
                return cached["detail"]
        except (OSError, json.JSONDecodeError):
            pass

    seg_keys = sorted(segments_map.keys())
    timeline_cursor = 0.0
    parsed_segments: list[dict[str, Any]] = []
    telemetry: list[dict[str, Any]] = []

    for idx, seg_ts in enumerate(seg_keys):
        cam_paths = segments_map[seg_ts]
        master_cam = "front" if "front" in cam_paths else next(iter(cam_paths))
        cam_headers = {cam: parse_clip_header(path) for cam, path in cam_paths.items()}
        master_hdr = cam_headers[master_cam]
        seg_duration = master_hdr.duration if master_hdr.duration > 0 else 60.0

        # Extract SEI from primary camera (prefer front -> left -> right -> back)
        sei_cam_order = [c for c in ("front", "left_repeater", "right_repeater", "back") if c in cam_paths]
        if not sei_cam_order:
            sei_cam_order = list(cam_paths.keys())

        sei_result = extract_clip_sei(cam_paths[sei_cam_order[0]])
        if not sei_result["frames"] and len(sei_cam_order) > 1:
            for alt_cam in sei_cam_order[1:]:
                alt_sei = extract_clip_sei(cam_paths[alt_cam])
                if alt_sei["frames"]:
                    sei_result = alt_sei
                    break

        master_seq_start = sei_result["seq_start"] if sei_cam_order[0] == master_cam else None
        master_fps = master_hdr.fps or 36.0

        # Compute signed per-camera start offsets (Tesla closes all camera files at the same end tick,
        # while start times vary by ±0.5s due to per-camera H.264 IDR keyframe boundaries).
        cam_infos: dict[str, dict[str, Any]] = {}
        for cam, path in cam_paths.items():
            hdr = cam_headers[cam]
            offset = 0.0
            if cam != master_cam:
                if master_seq_start is not None and cam in ("left_repeater", "right_repeater", "front", "left_pillar", "right_pillar"):
                    c_s0, _ = extract_clip_seq_bounds(path)
                    if c_s0 is not None and abs(master_seq_start - c_s0) < 300:
                        offset = round((master_seq_start - c_s0) / master_fps, 3)
                    elif abs(hdr.duration - seg_duration) <= 4.0:
                        offset = round(hdr.duration - seg_duration, 3)
                elif abs(hdr.duration - seg_duration) <= 4.0:
                    offset = round(hdr.duration - seg_duration, 3)

                if abs(offset) < 0.03:
                    offset = 0.0

            cam_infos[cam] = {
                "path": path,
                "duration": hdr.duration,
                "width": hdr.width,
                "height": hdr.height,
                "fps": hdr.fps,
                "offset": offset,
            }

        wall_dt = _parse_clip_dt(seg_ts)
        # Keep telemetry compact at ~18 Hz (every 2nd frame) for fast UI & smooth HUD
        frames = sei_result["frames"]
        for f_idx, frame in enumerate(frames):
            if f_idx % 2 != 0 and f_idx != len(frames) - 1:
                continue
            t_global = round(timeline_cursor + frame["t"], 3)
            telemetry.append({
                "t": t_global,
                "gear": frame["gear"],
                "speed_mps": frame["speed_mps"],
                "throttle": frame["throttle"],
                "steering": frame["steering"],
                "bl": frame["bl"],
                "br": frame["br"],
                "brake": frame["brake"],
                "ap": frame["ap"],
                "lat": frame["lat"],
                "lon": frame["lon"],
                "hdg": frame["hdg"],
                "ax": frame["ax"],
                "ay": frame["ay"],
                "az": frame.get("az", 0.0),
            })

        parsed_segments.append({
            "index": idx,
            "name": seg_ts,
            "wall_start": wall_dt.isoformat() if wall_dt else "",
            "timeline_start": round(timeline_cursor, 4),
            "timeline_end": round(timeline_cursor + seg_duration, 4),
            "duration": round(seg_duration, 4),
            "street": master_hdr.street,
            "city": master_hdr.city,
            "cameras": cam_infos,
        })
        timeline_cursor += seg_duration

    total_duration = round(timeline_cursor, 3)

    # Locate exact event marker position on unified timeline
    event_offset_sec: float | None = None
    event_dt = _parse_event_dt(event_summary.get("timestamp", ""))
    if event_dt and parsed_segments:
        best_dist = float("inf")
        for seg in parsed_segments:
            w_start = _parse_event_dt(seg["wall_start"])
            if not w_start:
                continue
            rel = (event_dt - w_start).total_seconds()
            if -2.0 <= rel <= seg["duration"] + 5.0:
                clamped = max(0.0, min(seg["duration"], rel))
                event_offset_sec = round(seg["timeline_start"] + clamped, 3)
                break
            dist = abs(rel - seg["duration"] / 2)
            if dist < best_dist:
                best_dist = dist
                clamped = max(0.0, min(seg["duration"], rel))
                event_offset_sec = round(seg["timeline_start"] + clamped, 3)

    if event_offset_sec is None and total_duration > 0:
        event_offset_sec = round(max(0.0, total_duration - 10.0), 3)

    peaks = _detect_telemetry_peaks(telemetry)
    route = _downsample_route(telemetry)

    detail = {
        "id": event_summary["id"],
        "category": event_summary["category"],
        "title": event_summary["title"],
        "folder": event_summary["folder"],
        "display_date": event_summary["display_date"],
        "display_time": event_summary["display_time"],
        "timestamp": event_summary["timestamp"],
        "reason": event_summary["reason"],
        "reason_label": event_summary["reason_label"],
        "city": event_summary["city"],
        "street": event_summary["street"],
        "est_lat": event_summary.get("est_lat"),
        "est_lon": event_summary.get("est_lon"),
        "trigger_camera": event_summary["trigger_camera"],
        "cameras": event_summary["cameras"],
        "camera_labels": CAMERA_LABELS,
        "total_duration": total_duration,
        "event_offset_sec": event_offset_sec,
        "segments": parsed_segments,
        "telemetry": telemetry,
        "route": route,
        "peaks": peaks,
    }

    try:
        with open(cache_file, "w", encoding="utf-8") as f:
            json.dump({"fingerprint": fingerprint, "detail": detail}, f)
        _prune_directory_cache(cache_dir, "*.json", max_files=120, max_bytes=180 * 1024 * 1024)
    except OSError:
        pass

    return detail
