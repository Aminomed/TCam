"""FFmpeg video trimmer, multi-camera compositor, and burned-in Tesla HUD exporter."""

from __future__ import annotations

import bisect
import csv
import io
import logging
import math
import os
import shutil
import subprocess
import tempfile
import threading
import time
import urllib.request
import uuid
from dataclasses import dataclass, field
from datetime import datetime, timedelta
from pathlib import Path
from typing import Any
from xml.sax.saxutils import escape as xml_escape

import imageio_ffmpeg
from PIL import Image, ImageDraw, ImageEnhance, ImageFont, ImageOps

from . import __version__
from .scanner import _prune_directory_cache

logger = logging.getLogger("tcam")

FFMPEG_EXE = imageio_ffmpeg.get_ffmpeg_exe()
_SUBPROCESS_FLAGS = subprocess.CREATE_NO_WINDOW if os.name == "nt" else 0

CAMERA_LABELS_UPPER = {
    "front": "FRONT",
    "back": "HECK",
    "left_repeater": "LINKS",
    "right_repeater": "RECHTS",
    "left_pillar": "B-SÄULE L",
    "right_pillar": "B-SÄULE R",
}
GEAR_MAP = {0: "P", 1: "D", 2: "R", 3: "N"}

OSM_ATTRIBUTION_TEXT = "© OpenStreetMap contributors"

# Tesla cameras record at ~36 fps; exporting at the source rate keeps every frame for frame-by-frame review
EXPORT_FPS = 36


def _detect_best_encoder() -> str:
    """Probe hardware H.264 encoders (AMF/NVENC/QSV) and fallback to libx264."""
    for enc in ("h264_nvenc", "h264_amf", "h264_qsv"):
        try:
            proc = subprocess.run(
                [
                    FFMPEG_EXE,
                    "-hide_banner",
                    "-loglevel",
                    "error",
                    "-f",
                    "lavfi",
                    "-i",
                    "color=c=black:s=256x256:d=0.1",
                    "-c:v",
                    enc,
                    "-f",
                    "null",
                    "-",
                ],
                capture_output=True,
                timeout=8,
                creationflags=_SUBPROCESS_FLAGS,
            )
            if proc.returncode == 0:
                return enc
        except Exception:
            continue
    return "libx264"


BEST_ENCODER = _detect_best_encoder()


@dataclass
class ExportJob:
    """Tracks background video export progress and result."""

    job_id: str
    status: str = "queued"  # queued | running | done | error | cancelled
    progress: float = 0.0
    message: str = "Wird vorbereitet..."
    output_path: str = ""
    filename: str = ""
    error: str = ""
    encoder: str = BEST_ENCODER
    event_title: str = ""
    created_at: float = field(default_factory=time.time)
    cancelled: bool = False
    _proc: subprocess.Popen | None = field(default=None, repr=False)


_JOBS: dict[str, ExportJob] = {}
_JOBS_LOCK = threading.Lock()


def get_export_job(job_id: str) -> ExportJob | None:
    """Lookup an export job by ID."""
    with _JOBS_LOCK:
        return _JOBS.get(job_id)


def list_export_jobs(limit: int = 10) -> list[ExportJob]:
    """Return the most recent export jobs sorted newest-first."""
    with _JOBS_LOCK:
        jobs = sorted(_JOBS.values(), key=lambda j: j.created_at, reverse=True)
        return jobs[:limit]


def cancel_export_job(job_id: str) -> bool:
    """Cancel a running export job."""
    with _JOBS_LOCK:
        job = _JOBS.get(job_id)
        if not job:
            return False
        job.cancelled = True
        if job._proc and job._proc.poll() is None:
            try:
                job._proc.terminate()
            except OSError:
                pass
        job.status = "cancelled"
        job.message = "Abgebrochen"
        return True


def _load_font(size: int, bold: bool = False) -> ImageFont.FreeTypeFont | ImageFont.ImageFont:
    """Load crisp Windows system sans-serif font with fallback."""
    candidates = (
        ["segoeuib.ttf", "arialbd.ttf", "calibrib.ttf"]
        if bold
        else ["segoeui.ttf", "arial.ttf", "calibri.ttf"]
    )
    win_fonts = Path(os.environ.get("WINDIR", r"C:\Windows")) / "Fonts"
    for name in candidates:
        p = win_fonts / name
        if p.is_file():
            try:
                return ImageFont.truetype(str(p), size)
            except OSError:
                pass
    try:
        return ImageFont.load_default(size)  # Pillow >= 10.1: scalable fallback instead of tiny bitmap font
    except TypeError:
        return ImageFont.load_default()


def _create_steering_wheel_sprite(size: int = 128) -> Image.Image:
    """Draw a high-resolution antialiased Tesla steering wheel icon."""
    scale = 4
    s = size * scale
    img = Image.new("RGBA", (s, s), (0, 0, 0, 0))
    d = ImageDraw.Draw(img)
    cx = cy = s // 2
    r_outer = int(s * 0.42)
    stroke = max(4, int(s * 0.08))

    # Outer rim
    d.ellipse(
        (cx - r_outer, cy - r_outer, cx + r_outer, cy + r_outer),
        outline=(235, 240, 248, 245),
        width=stroke,
    )
    # Center hub
    r_hub = int(s * 0.14)
    d.ellipse(
        (cx - r_hub, cy - r_hub, cx + r_hub, cy + r_hub),
        fill=(220, 226, 236, 245),
    )
    # Horizontal left/right spokes and vertical bottom spoke (Tesla Yoke/Wheel feel)
    spoke_w = max(4, int(s * 0.09))
    d.line((cx - r_outer + 6, cy - 2, cx - r_hub + 4, cy - 2), fill=(235, 240, 248, 245), width=spoke_w)
    d.line((cx + r_hub - 4, cy - 2, cx + r_outer - 6, cy - 2), fill=(235, 240, 248, 245), width=spoke_w)
    d.line((cx, cy + r_hub - 4, cx, cy + r_outer - 6), fill=(235, 240, 248, 245), width=spoke_w)
    # Top alignment notch so rotation is immediately clear
    d.line((cx, cy - r_outer - 2, cx, cy - r_outer + int(s * 0.10)), fill=(62, 130, 247, 255), width=max(4, int(s * 0.06)))

    return img.resize((size, size), Image.Resampling.LANCZOS)


class HudOverlayRenderer:
    """Renders frame-synced Tesla HUD & timestamp overlays as RGBA bytes."""

    def __init__(
        self,
        width: int,
        height: int,
        detail: dict[str, Any],
        start_sec: float,
        include_hud: bool,
        include_timestamp: bool,
        speed_unit: str,
        tile_badges: list[tuple] | None = None,
        include_minimap: bool = False,
        cache_dir: Path | None = None,
    ) -> None:
        self.width = width
        self.height = height
        self.detail = detail
        self.start_sec = start_sec
        self.include_hud = include_hud
        self.include_timestamp = include_timestamp
        self.speed_unit = speed_unit
        self.tile_badges = tile_badges or []
        self.include_minimap = bool(include_minimap)
        self.cache_dir = cache_dir

        self.telemetry = detail.get("telemetry", [])
        self.tel_times = [item["t"] for item in self.telemetry]
        self.segments = detail.get("segments", [])
        self.route = detail.get("route", [])
        self.route_times = [item["t"] for item in self.route]
        self.peaks = detail.get("peaks", [])
        self.event_offset = detail.get("event_offset_sec")

        self.font_speed = _load_font(34, bold=True)
        self.font_unit = _load_font(12, bold=True)
        self.font_gear = _load_font(18, bold=True)
        self.font_meta = _load_font(15, bold=True)
        self.font_badge = _load_font(13, bold=True)
        self.font_map = _load_font(11, bold=True)
        self.font_attrib = _load_font(10)
        self.wheel_sprite = _create_steering_wheel_sprite(44)

        # Pre-render static background (camera badges + optional GPS minimap base) once
        self.static_layer = Image.new("RGBA", (width, height), (0, 0, 0, 0))
        if self.tile_badges:
            sd = ImageDraw.Draw(self.static_layer)
            for badge in self.tile_badges:
                bx, by, label = badge[0], badge[1], badge[2]
                align_right = len(badge) > 3 and badge[3] == "right"
                bbox = sd.textbbox((0, 0), label, font=self.font_badge)
                tw = bbox[2] - bbox[0]
                th = bbox[3] - bbox[1]
                pad_x, pad_y = 9, 5
                if align_right:
                    # bx is the right edge: keeps labels of right-hand tiles clear of the centred HUD pill
                    bx = bx - (tw + pad_x * 2)
                sd.rounded_rectangle(
                    (bx, by, bx + tw + pad_x * 2, by + th + pad_y * 2),
                    radius=7,
                    fill=(12, 14, 18, 175),
                    outline=(255, 255, 255, 40),
                    width=1,
                )
                sd.text((bx + pad_x, by + pad_y - 1), label, font=self.font_badge, fill=(232, 238, 246, 235))

        self._map_enabled = self.include_minimap and len(self.route) >= 2
        self.map_attribution_drawn = False
        self._map_attrib_img: Image.Image | None = None
        self._map_attrib_pos = (0, 0)
        self._map_box = (0, 0, 0, 0)
        self._map_body = (0, 0, 0, 0)
        self._map_zoom = 14
        self._map_cx = 0.0
        self._map_cy = 0.0
        if self._map_enabled:
            self._init_static_minimap()

    def _lookup_telemetry(self, t_global: float) -> dict[str, Any] | None:
        if not self.tel_times:
            return None
        idx = bisect.bisect_left(self.tel_times, t_global)
        if idx == 0:
            chosen = self.telemetry[0]
        elif idx >= len(self.telemetry):
            chosen = self.telemetry[-1]
        else:
            prev_item = self.telemetry[idx - 1]
            next_item = self.telemetry[idx]
            chosen = prev_item if abs(t_global - prev_item["t"]) <= abs(next_item["t"] - t_global) else next_item
        if abs(chosen["t"] - t_global) > 1.2:
            return None
        return chosen

    def _lookup_wall_and_location(self, t_global: float) -> tuple[str, str]:
        for seg in self.segments:
            if seg["timeline_start"] - 0.05 <= t_global <= seg["timeline_end"] + 0.05:
                rel = max(0.0, t_global - seg["timeline_start"])
                ts_txt = ""
                if seg.get("wall_start"):
                    try:
                        dt = datetime.fromisoformat(seg["wall_start"]) + timedelta(seconds=rel)
                        ts_txt = dt.strftime("%d.%m.%Y  %H:%M:%S")
                    except ValueError:
                        pass
                loc_parts = [p for p in (seg.get("street"), seg.get("city")) if p]
                return ts_txt, ", ".join(loc_parts)
        return "", ""

    @staticmethod
    def _lon_to_world_x(lon: float, z: int) -> float:
        return ((lon + 180.0) / 360.0) * (2**z)

    @staticmethod
    def _lat_to_world_y(lat: float, z: int) -> float:
        clamped = max(-85.0, min(85.0, lat))
        rad = math.radians(clamped)
        return ((1.0 - math.log(math.tan(rad) + 1.0 / math.cos(rad)) / math.pi) / 2.0) * (2**z)

    def _to_map_xy(self, lat: float, lon: float) -> tuple[float, float]:
        bx0, by0, bx1, by1 = self._map_body
        bw = bx1 - bx0
        bh = by1 - by0
        wx = self._lon_to_world_x(lon, self._map_zoom)
        wy = self._lat_to_world_y(lat, self._map_zoom)
        return (bx0 + bw / 2.0 + (wx - self._map_cx) * 256.0, by0 + bh / 2.0 + (wy - self._map_cy) * 256.0)

    def _find_route_point_at(self, t_global: float) -> dict[str, Any] | None:
        if not self.route_times:
            return None
        idx = bisect.bisect_left(self.route_times, t_global)
        if idx == 0:
            return self.route[0]
        if idx >= len(self.route):
            return self.route[-1]
        prev_pt = self.route[idx - 1]
        curr_pt = self.route[idx]
        return prev_pt if abs(t_global - prev_pt["t"]) < abs(curr_pt["t"] - t_global) else curr_pt

    def _load_dark_osm_tile(self, z: int, x: int, y: int) -> Image.Image | None:
        tile_dir = (self.cache_dir or Path(tempfile.gettempdir())) / "osm_tiles"
        tile_path = tile_dir / f"{z}_{x}_{y}.png"
        if tile_path.is_file():
            try:
                os.utime(tile_path, None)  # recently used -> pruned last
            except OSError:
                pass
        else:
            try:
                tile_dir.mkdir(parents=True, exist_ok=True)
                req = urllib.request.Request(
                    f"https://tile.openstreetmap.org/{z}/{x}/{y}.png",
                    headers={"User-Agent": f"TCam/{__version__} (+https://github.com/Aminomed/TCam)"},
                )
                with urllib.request.urlopen(req, timeout=1.8) as resp:
                    tile_path.write_bytes(resp.read())
                _prune_directory_cache(tile_dir, "*.png", max_files=400, max_bytes=40 * 1024 * 1024)
            except Exception:
                return None
        try:
            with Image.open(tile_path) as im:
                rgb = ImageOps.invert(im.convert("RGB"))
                rgb = ImageEnhance.Color(rgb).enhance(0.42)
                rgb = ImageEnhance.Brightness(rgb).enhance(0.76)
                rgb = ImageEnhance.Contrast(rgb).enhance(1.08)
                return rgb.convert("RGBA")
        except Exception:
            return None

    def _init_static_minimap(self) -> None:
        map_w, map_h = 228, 160
        is_pip = self.height == 960 and self.width > 1280
        map_x = (1280 - map_w - 18) if is_pip else (self.width - map_w - 18)
        map_y = self.height - map_h - 18
        header_h = 24
        self._map_box = (map_x, map_y, map_x + map_w, map_y + map_h)
        bx0, by0, bx1, by1 = map_x + 2, map_y + header_h, map_x + map_w - 2, map_y + map_h - 2
        self._map_body = (bx0, by0, bx1, by1)
        bw, bh = bx1 - bx0, by1 - by0

        lats = [pt["lat"] for pt in self.route]
        lons = [pt["lon"] for pt in self.route]
        min_lat, max_lat = min(lats), max(lats)
        min_lon, max_lon = min(lons), max(lons)

        fit_w = max(24, bw - 32)
        fit_h = max(24, bh - 28)
        best_z = 15
        for z in range(17, 9, -1):
            dx = (self._lon_to_world_x(max_lon, z) - self._lon_to_world_x(min_lon, z)) * 256.0
            dy = (self._lat_to_world_y(min_lat, z) - self._lat_to_world_y(max_lat, z)) * 256.0
            if dx <= fit_w and dy <= fit_h:
                best_z = z
                break

        self._map_zoom = best_z
        self._map_cx = self._lon_to_world_x((min_lon + max_lon) / 2.0, best_z)
        self._map_cy = self._lat_to_world_y((min_lat + max_lat) / 2.0, best_z)

        sd = ImageDraw.Draw(self.static_layer)
        sd.rounded_rectangle(
            self._map_box,
            radius=12,
            fill=(16, 20, 28, 228),
            outline=(255, 255, 255, 45),
            width=1,
        )
        sd.text((map_x + 10, map_y + 5), "GPS ROUTE", font=self.font_map, fill=(235, 240, 248, 240))

        # Body canvas clipped inside the rounded widget
        body_img = Image.new("RGBA", (bw, bh), (13, 17, 24, 245))
        bd = ImageDraw.Draw(body_img)

        min_tx = math.floor(self._map_cx - bw / 512.0)
        max_tx = math.floor(self._map_cx + bw / 512.0)
        min_ty = math.floor(self._map_cy - bh / 512.0)
        max_ty = math.floor(self._map_cy + bh / 512.0)
        max_n = 2**best_z

        any_tile = False
        for tx in range(min_tx, max_tx + 1):
            for ty in range(min_ty, max_ty + 1):
                if ty < 0 or ty >= max_n:
                    continue
                wx = ((tx % max_n) + max_n) % max_n
                tile = self._load_dark_osm_tile(best_z, wx, ty)
                if tile is not None:
                    dx = int(round(bw / 2.0 + (tx - self._map_cx) * 256.0))
                    dy = int(round(bh / 2.0 + (ty - self._map_cy) * 256.0))
                    body_img.alpha_composite(tile, (dx, dy))
                    any_tile = True

        if not any_tile:
            for gx in range(20, bw, 28):
                bd.line((gx, 0, gx, bh), fill=(255, 255, 255, 14), width=1)
            for gy in range(20, bh, 28):
                bd.line((0, gy, bw, gy), fill=(255, 255, 255, 14), width=1)

        # Pale full route polyline
        rel_pts = []
        for pt in self.route:
            px, py = self._to_map_xy(pt["lat"], pt["lon"])
            rel_pts.append((px - bx0, py - by0))
        if len(rel_pts) >= 2:
            bd.line(rel_pts, fill=(96, 165, 250, 96), width=4, joint="curve")

        # Peak markers
        for pk in self.peaks:
            rp = self._find_route_point_at(pk["t"])
            if not rp:
                continue
            px, py = self._to_map_xy(rp["lat"], rp["lon"])
            rx, ry = px - bx0, py - by0
            col = (251, 146, 60, 240) if pk.get("type") == "brake" else (250, 204, 21, 240)
            bd.ellipse((rx - 3.5, ry - 3.5, rx + 3.5, ry + 3.5), fill=col)

        # Event marker pin
        if self.event_offset is not None:
            ev_pt = self._find_route_point_at(float(self.event_offset))
            if ev_pt:
                ex, ey = self._to_map_xy(ev_pt["lat"], ev_pt["lon"])
                rx, ry = ex - bx0, ey - by0
                bd.ellipse((rx - 6.5, ry - 6.5, rx + 6.5, ry + 6.5), fill=(227, 25, 55, 95))
                bd.ellipse((rx - 4, ry - 4, rx + 4, ry + 4), fill=(227, 25, 55, 255), outline=(255, 255, 255, 255), width=1)

        if any_tile:
            # OSM tile usage policy: attribution must be visible on the map itself (bottom-right).
            # Pre-rendered once and composited LAST in every frame (after route/arrow overlay),
            # so the moving position marker can never cover it.
            attrib = OSM_ATTRIBUTION_TEXT
            probe = ImageDraw.Draw(Image.new("RGBA", (1, 1)))
            tb = probe.textbbox((0, 0), attrib, font=self.font_attrib)
            tw, th = tb[2] - tb[0], tb[3] - tb[1]
            aw, ah = tw + 8, th + 6
            attrib_img = Image.new("RGBA", (aw, ah), (9, 11, 16, 200))
            ImageDraw.Draw(attrib_img).text((4 - tb[0], 3 - tb[1]), attrib, font=self.font_attrib, fill=(214, 221, 230, 255))
            self._map_attrib_img = attrib_img
            self._map_attrib_pos = (bx1 - aw - 1, by1 - ah - 1)
        self.map_attribution_drawn = any_tile

        self.static_layer.alpha_composite(body_img, (bx0, by0))
        sd.line((bx0, by0, bx1, by0), fill=(255, 255, 255, 24), width=1)

    def _draw_dynamic_minimap(self, img: Image.Image, d: ImageDraw.ImageDraw, t_global: float) -> None:
        if not self._map_enabled:
            return
        bx0, by0, bx1, by1 = self._map_body
        bw, bh = bx1 - bx0, by1 - by0
        overlay = Image.new("RGBA", (bw, bh), (0, 0, 0, 0))
        od = ImageDraw.Draw(overlay)

        driven_pts = []
        for pt in self.route:
            if pt["t"] > t_global + 0.5:
                break
            px, py = self._to_map_xy(pt["lat"], pt["lon"])
            driven_pts.append((px - bx0, py - by0))
        if len(driven_pts) >= 2:
            od.line(driven_pts, fill=(62, 130, 247, 245), width=3, joint="curve")

        cur_pt = self._find_route_point_at(t_global)
        if cur_pt:
            vx, vy = self._to_map_xy(cur_pt["lat"], cur_pt["lon"])
            rx, ry = vx - bx0, vy - by0
            rad = math.radians(float(cur_pt.get("hdg") or 0.0))
            cos_r, sin_r = math.cos(rad), math.sin(rad)
            arrow_local = [(0.0, -8.0), (6.0, 7.0), (0.0, 4.0), (-6.0, 7.0)]
            poly = [(rx + lx * cos_r - ly * sin_r, ry + lx * sin_r + ly * cos_r) for lx, ly in arrow_local]
            od.polygon(poly, fill=(255, 255, 255, 255), outline=(62, 106, 225, 255), width=2)

            sp_kmh = float(cur_pt.get("speed_kmh") or 0.0)
            sp_val = round(sp_kmh * 0.621371) if self.speed_unit == "mph" else round(sp_kmh)
            sp_txt = f"{sp_val} {'mph' if self.speed_unit == 'mph' else 'km/h'}"
            sb = d.textbbox((0, 0), sp_txt, font=self.font_map)
            mx0, my0, mx1, _ = self._map_box
            d.text((mx1 - (sb[2] - sb[0]) - 10, my0 + 5), sp_txt, font=self.font_map, fill=(176, 196, 224, 240))

        img.alpha_composite(overlay, (bx0, by0))
        if self._map_attrib_img is not None:
            img.alpha_composite(self._map_attrib_img, self._map_attrib_pos)

    def render_frame_bytes(self, rel_t: float) -> bytes:
        """Render one RGBA frame at relative export timestamp rel_t."""
        t_global = self.start_sec + rel_t
        img = self.static_layer.copy()
        d = ImageDraw.Draw(img)

        if self.include_hud:
            tel = self._lookup_telemetry(t_global)
            pill_w, pill_h = 376, 74
            px0 = (self.width - pill_w) // 2
            py0 = 16
            px1, py1 = px0 + pill_w, py0 + pill_h

            # Frosted dark Tesla pill
            d.rounded_rectangle(
                (px0, py0, px1, py1),
                radius=22,
                fill=(15, 18, 24, 212),
                outline=(255, 255, 255, 48),
                width=1,
            )

            gear_code = tel["gear"] if tel else 0
            gear_char = GEAR_MAP.get(gear_code, "P")
            speed_mps = tel["speed_mps"] if tel else 0.0
            speed_val = round(speed_mps * (2.23694 if self.speed_unit == "mph" else 3.6))
            unit_lbl = "mph" if self.speed_unit == "mph" else "km/h"
            steering = tel["steering"] if tel else 0.0
            throttle = tel["throttle"] if tel else 0.0
            brake = bool(tel and tel["brake"])
            bl = bool(tel and tel["bl"])
            br = bool(tel and tel["br"])
            ap = tel["ap"] if tel else 0

            # Gear badge (left)
            gx, gy = px0 + 18, py0 + 17
            gear_bg = (46, 108, 229, 235) if gear_code == 1 else ((220, 62, 62, 230) if gear_code == 2 else (52, 58, 70, 220))
            d.rounded_rectangle((gx, gy, gx + 34, gy + 34), radius=10, fill=gear_bg)
            gb = d.textbbox((0, 0), gear_char, font=self.font_gear)
            d.text(
                (gx + 17 - (gb[2] - gb[0]) // 2, gy + 15 - (gb[3] - gb[1]) // 2 - 2),
                gear_char,
                font=self.font_gear,
                fill=(255, 255, 255, 250),
            )

            # Autopilot dot/arc indicator below gear
            if ap > 0:
                d.ellipse((gx + 13, gy + 40, gx + 21, gy + 48), fill=(56, 152, 255, 250))

            # Blinkers (flash at ~2 Hz)
            blink_on = (int(t_global * 2.4) % 2) == 0
            bl_color = (34, 211, 102, 250) if (bl and blink_on) else (90, 98, 114, 100)
            br_color = (34, 211, 102, 250) if (br and blink_on) else (90, 98, 114, 100)

            # Left arrow
            lx, ly = px0 + 82, py0 + 36
            d.polygon([(lx - 12, ly), (lx, ly - 10), (lx, ly - 4), (lx + 10, ly - 4), (lx + 10, ly + 4), (lx, ly + 4), (lx, ly + 10)], fill=bl_color)
            # Right arrow
            rx, ry = px1 - 82, py0 + 36
            d.polygon([(rx + 12, ry), (rx, ry - 10), (rx, ry - 4), (rx - 10, ry - 4), (rx - 10, ry + 4), (rx, ry + 4), (rx, ry + 10)], fill=br_color)

            # Center Speedometer
            cx = px0 + pill_w // 2
            sp_str = str(speed_val)
            sb = d.textbbox((0, 0), sp_str, font=self.font_speed)
            d.text((cx - (sb[2] - sb[0]) // 2, py0 + 5), sp_str, font=self.font_speed, fill=(248, 250, 252, 255))
            ub = d.textbbox((0, 0), unit_lbl, font=self.font_unit)
            d.text((cx - (ub[2] - ub[0]) // 2, py0 + 44), unit_lbl, font=self.font_unit, fill=(165, 176, 194, 230))

            # Pedal / Brake bar under speed
            bar_w = 104
            bx0, by0 = cx - bar_w // 2, py0 + 62
            d.rounded_rectangle((bx0, by0, bx0 + bar_w, by0 + 5), radius=2, fill=(255, 255, 255, 35))
            if brake:
                d.rounded_rectangle((bx0, by0, bx0 + bar_w, by0 + 5), radius=2, fill=(239, 68, 68, 245))
            elif throttle > 0.5:
                fill_w = max(4, int(bar_w * (throttle / 100.0)))
                d.rounded_rectangle((bx0, by0, bx0 + fill_w, by0 + 5), radius=2, fill=(34, 197, 94, 240))

            # Rotating Steering Wheel (right)
            rotated_wheel = self.wheel_sprite.rotate(-steering, resample=Image.Resampling.BICUBIC)
            img.alpha_composite(rotated_wheel, (px1 - 60, py0 + 15))

        if self.include_timestamp:
            ts_txt, loc_txt = self._lookup_wall_and_location(t_global)
            bar_text = "   •   ".join([part for part in (ts_txt, loc_txt) if part])
            if bar_text:
                tb = d.textbbox((0, 0), bar_text, font=self.font_meta)
                tw = tb[2] - tb[0]
                th = tb[3] - tb[1]
                bx0, by0 = 18, self.height - th - 28
                d.rounded_rectangle(
                    (bx0, by0, bx0 + tw + 24, by0 + th + 14),
                    radius=10,
                    fill=(14, 16, 22, 200),
                    outline=(255, 255, 255, 36),
                    width=1,
                )
                d.text((bx0 + 12, by0 + 6), bar_text, font=self.font_meta, fill=(238, 242, 248, 245))

        if self._map_enabled:
            self._draw_dynamic_minimap(img, d, t_global)

        return img.tobytes()


def _collect_segment_slices(
    detail: dict[str, Any],
    cameras: list[str],
    start_sec: float,
    end_sec: float,
) -> dict[str, list[tuple[str | None, float, float, float, float]]]:
    """Return {cam: [(path_or_none, local_start, slice_dur, pad_start, pad_end), ...]} overlapping [start_sec, end_sec]."""
    slices: dict[str, list[tuple[str | None, float, float, float, float]]] = {c: [] for c in cameras}
    for seg in detail.get("segments", []):
        ov_start = max(start_sec, seg["timeline_start"])
        ov_end = min(end_sec, seg["timeline_end"])
        seg_ov_dur = ov_end - ov_start
        if seg_ov_dur <= 0.04:
            continue
        for cam in cameras:
            c_info = seg["cameras"].get(cam)
            if not c_info:
                slices[cam].append((None, 0.0, round(seg_ov_dur, 3), 0.0, 0.0))
                continue
            raw_local = (ov_start - seg["timeline_start"]) + float(c_info.get("offset", 0.0))
            pad_start = max(0.0, -raw_local)
            local_start = max(0.0, raw_local)
            target_vid_dur = max(0.0, seg_ov_dur - pad_start)
            avail_dur = max(0.0, float(c_info.get("duration", seg_ov_dur)) - local_start)
            slice_dur = min(target_vid_dur, avail_dur)
            pad_end = max(0.0, seg_ov_dur - (pad_start + slice_dur))
            if slice_dur > 0.04:
                slices[cam].append(
                    (
                        c_info["path"],
                        round(local_start, 3),
                        round(slice_dur, 3),
                        round(pad_start, 3),
                        round(pad_end, 3),
                    )
                )
            else:
                slices[cam].append((None, 0.0, round(seg_ov_dur, 3), 0.0, 0.0))
    return slices


def _run_ffmpeg_with_progress(
    cmd: list[str],
    job: ExportJob,
    total_duration: float,
    stdin_pipe: bool = False,
    hud_renderer: HudOverlayRenderer | None = None,
    hud_fps: int = 15,
) -> None:
    """Execute FFmpeg and parse `-progress pipe:1` output into job.progress."""
    proc = subprocess.Popen(
        cmd,
        stdin=subprocess.PIPE if stdin_pipe else None,
        stdout=subprocess.PIPE,
        stderr=subprocess.PIPE,
        bufsize=0,
        creationflags=_SUBPROCESS_FLAGS,
    )
    job._proc = proc

    stderr_chunks: list[bytes] = []

    def _drain_stderr():
        if proc.stderr:
            while True:
                chunk = proc.stderr.read(4096)
                if not chunk:
                    break
                stderr_chunks.append(chunk)

    t_err = threading.Thread(target=_drain_stderr, daemon=True)
    t_err.start()

    t_pipe = None
    if stdin_pipe and hud_renderer and proc.stdin:
        def _feed_hud():
            total_hud_frames = max(1, int(math.ceil(total_duration * hud_fps)) + 2)
            try:
                for f_idx in range(total_hud_frames):
                    if job.cancelled or proc.poll() is not None:
                        break
                    frame_bytes = hud_renderer.render_frame_bytes(f_idx / hud_fps)
                    proc.stdin.write(frame_bytes)
                proc.stdin.close()
            except OSError:
                pass

        t_pipe = threading.Thread(target=_feed_hud, daemon=True)
        t_pipe.start()

    if proc.stdout:
        while True:
            raw_line = proc.stdout.readline()
            if not raw_line:
                break
            line = raw_line.decode("utf-8", errors="ignore").strip()
            if line.startswith("out_time_us="):
                try:
                    us = int(line.split("=", 1)[1])
                    pct = min(98.0, max(2.0, (us / 1_000_000.0) / max(0.1, total_duration) * 100.0))
                    job.progress = round(pct, 1)
                    job.message = f"Video wird gerendert ({job.progress:.0f}%)..."
                except ValueError:
                    pass

    ret = proc.wait()
    if t_pipe:
        t_pipe.join(timeout=2)
    t_err.join(timeout=2)

    if job.cancelled:
        raise RuntimeError("Export vom Benutzer abgebrochen.")
    if ret != 0:
        err_text = b"".join(stderr_chunks).decode("utf-8", errors="ignore")[-800:]
        raise RuntimeError(f"FFmpeg Fehler (Code {ret}): {err_text}")


def start_export_job(
    detail: dict[str, Any],
    export_dir: Path,
    params: dict[str, Any],
    cache_dir: Path | None = None,
) -> ExportJob:
    """Create and launch an asynchronous MP4 export job."""
    export_dir.mkdir(parents=True, exist_ok=True)
    job_id = uuid.uuid4().hex[:10]

    layout = params.get("layout", "grid")  # single | grid | pip
    main_cam = params.get("main_camera", "front")
    req_cameras: list[str] = params.get("cameras") or detail.get("cameras", ["front"])
    start_sec = max(0.0, float(params.get("start_sec", 0.0)))
    end_sec = min(float(detail.get("total_duration", 60.0)), float(params.get("end_sec", 60.0)))
    if end_sec <= start_sec + 0.2:
        end_sec = min(float(detail.get("total_duration", 60.0)), start_sec + 5.0)

    mirror_rear_side = bool(params.get("mirror_rear_side", False))
    include_hud = bool(params.get("include_hud", True))
    include_timestamp = bool(params.get("include_timestamp", True))
    include_minimap = bool(params.get("include_minimap", False))
    speed_unit = params.get("speed_unit", "kmh")
    quality = params.get("quality", "balanced")  # fast_copy | balanced | high

    safe_title = "".join(c if c.isalnum() or c in "-_" else "_" for c in detail.get("title", "TCam"))
    ts_tag = datetime.now().strftime("%H%M%S")

    event_title = detail.get("reason_label") or detail.get("title", "TCam")
    with _JOBS_LOCK:
        # Unique file name: two exports of the same event/layout within one second must not
        # overwrite each other (existing files and still-running jobs are both taken into account).
        taken = {Path(j.output_path).name.lower() for j in _JOBS.values()}
        out_name = f"TCam_{safe_title}_{layout}_{ts_tag}.mp4"
        n = 2
        while out_name.lower() in taken or (export_dir / out_name).exists():
            out_name = f"TCam_{safe_title}_{layout}_{ts_tag}_{n}.mp4"
            n += 1
        out_path = export_dir / out_name
        job = ExportJob(job_id=job_id, output_path=str(out_path), filename=out_name, event_title=event_title)
        _JOBS[job_id] = job

    def _worker():
        tmp_dir = Path(tempfile.mkdtemp(prefix="tcam_exp_"))
        try:
            job.status = "running"
            job.progress = 2.0
            job.message = "Segmente werden vorbereitet..."
            total_dur = end_sec - start_sec

            if layout == "single":
                cameras = [main_cam if main_cam in req_cameras else req_cameras[0]]
            elif layout == "pip":
                ordered = [main_cam] if main_cam in req_cameras else []
                for c in req_cameras:
                    if c not in ordered:
                        ordered.append(c)
                cameras = ordered[:6]
            else:
                cameras = req_cameras[:6]

            slices = _collect_segment_slices(detail, cameras, start_sec, end_sec)
            active_cams = [
                c for c in cameras
                if any(s[0] is not None for s in slices.get(c, []))
            ]
            if not active_cams:
                raise RuntimeError("Keine Videosegmente im gewählten Zeitraum gefunden.")

            # Fast stream-copy path: single unmirrored camera without HUD/timestamp/minimap
            can_fast_copy = (
                layout == "single"
                and quality == "fast_copy"
                and not include_hud
                and not include_timestamp
                and not include_minimap
                and not (mirror_rear_side and active_cams[0] in ("back", "left_repeater", "right_repeater"))
            )

            if can_fast_copy:
                cam = active_cams[0]
                cam_slices = [s for s in slices[cam] if s[0] is not None]
                job.message = "Verlustfreier Schnell-Export läuft..."
                if len(cam_slices) == 1:
                    src_p, l_start, s_dur, _ps, _pe = cam_slices[0]
                    cmd = [
                        FFMPEG_EXE, "-y", "-hide_banner", "-loglevel", "error",
                        "-progress", "pipe:1",
                        "-ss", f"{l_start:.3f}", "-i", str(src_p), "-t", f"{s_dur:.3f}",
                        "-c", "copy", "-movflags", "+faststart", str(out_path),
                    ]
                    _run_ffmpeg_with_progress(cmd, job, total_dur)
                else:
                    part_files: list[Path] = []
                    for i, (src_p, l_start, s_dur, _ps, _pe) in enumerate(cam_slices):
                        part = tmp_dir / f"part_{i}.mp4"
                        subprocess.run(
                            [
                                FFMPEG_EXE, "-y", "-hide_banner", "-loglevel", "error",
                                "-ss", f"{l_start:.3f}", "-i", str(src_p), "-t", f"{s_dur:.3f}",
                                "-c", "copy", str(part),
                            ],
                            check=True,
                            creationflags=_SUBPROCESS_FLAGS,
                        )
                        part_files.append(part)
                        job.progress = round(10.0 + 75.0 * (i + 1) / len(cam_slices), 1)
                    concat_txt = tmp_dir / "concat.txt"
                    concat_txt.write_text(
                        "\n".join(f"file '{p.as_posix()}'" for p in part_files),
                        encoding="utf-8",
                    )
                    subprocess.run(
                        [
                            FFMPEG_EXE, "-y", "-hide_banner", "-loglevel", "error",
                            "-f", "concat", "-safe", "0", "-i", str(concat_txt),
                            "-c", "copy", "-movflags", "+faststart", str(out_path),
                        ],
                        check=True,
                        creationflags=_SUBPROCESS_FLAGS,
                    )
                job.progress = 100.0
                job.status = "done"
                job.message = "Export abgeschlossen (Verlustfrei)"
                logger.info("Export fertig (verlustfrei): %s", job.filename)
                return

            # Full composition + optional burned-in Tesla HUD
            if layout == "single":
                out_w, out_h = (1280, 960)
                tile_specs = [(0, 0, 1280, 960, active_cams[0])]
                tile_badges: list[tuple] = []
            elif layout == "pip":
                sec_cams = active_cams[1:6]
                if len(sec_cams) <= 3:
                    sec_w, sec_h = 320, 240
                else:
                    sec_h = (960 // len(sec_cams)) & ~1
                    sec_w = (int(sec_h * 4 / 3)) & ~1
                out_w, out_h = (1280 + sec_w, 960)
                tile_specs = [(0, 0, 1280, 960, active_cams[0])]
                sec_y_start = (960 - len(sec_cams) * sec_h) // 2
                tile_badges = [(14, 14, CAMERA_LABELS_UPPER.get(active_cams[0], active_cams[0].upper()))]
                for idx, sc in enumerate(sec_cams):
                    ty = sec_y_start + idx * sec_h
                    tile_specs.append((1280, ty, sec_w, sec_h, sc))
                    tile_badges.append((1290, ty + 10, CAMERA_LABELS_UPPER.get(sc, sc.upper())))
            else:
                # Grid 2x2 or 3x2
                cols = 2 if len(active_cams) <= 4 else 3
                rows = 1 if len(active_cams) == 1 else (2 if len(active_cams) <= 4 or cols == 3 else 3)
                tile_w, tile_h = 640, 480
                out_w, out_h = cols * tile_w, rows * tile_h
                tile_specs = []
                tile_badges = []
                for idx, cam in enumerate(active_cams):
                    tx = (idx % cols) * tile_w
                    ty = (idx // cols) * tile_h
                    tile_specs.append((tx, ty, tile_w, tile_h, cam))
                    badge_label = CAMERA_LABELS_UPPER.get(cam, cam.upper())
                    if cols > 1 and idx % cols == cols - 1:
                        # Right column: right-aligned label (like the live UI), not hidden under the HUD pill
                        tile_badges.append((tx + tile_w - 12, ty + 12, badge_label, "right"))
                    else:
                        tile_badges.append((tx + 12, ty + 12, badge_label))

            # Build FFmpeg inputs & filter_complex
            input_args: list[str] = []
            filter_parts: list[str] = []
            in_idx = 0
            cam_streams: dict[str, str] = {}

            for _tx, _ty, tw, th, cam in tile_specs:
                cam_slices = slices[cam]
                seg_labels: list[str] = []
                do_flip = mirror_rear_side and cam in ("back", "left_repeater", "right_repeater")
                flip_f = ",hflip" if do_flip else ""

                for s_i, (src_p, l_start, s_dur, pad_s, pad_e) in enumerate(cam_slices):
                    lbl = f"v_{cam}_{s_i}"
                    if src_p is None:
                        filter_parts.append(
                            f"color=c=#0a0c10:s={tw}x{th}:r={EXPORT_FPS}:d={s_dur:.3f},setpts=PTS-STARTPTS[{lbl}]"
                        )
                    else:
                        input_args.extend(["-ss", f"{l_start:.3f}", "-t", f"{s_dur:.3f}", "-i", src_p])
                        tpad_opts: list[str] = []
                        if pad_s > 0.005:
                            tpad_opts.append(f"start_duration={pad_s:.3f}:start_mode=clone")
                        if pad_e > 0.005:
                            tpad_opts.append(f"stop_duration={pad_e:.3f}:stop_mode=clone")
                        tpad_f = f",tpad={':'.join(tpad_opts)},setpts=PTS-STARTPTS" if tpad_opts else ""
                        filter_parts.append(
                            f"[{in_idx}:v]fps={EXPORT_FPS},scale={tw}:{th}:force_original_aspect_ratio=decrease,"
                            f"pad={tw}:{th}:(ow-iw)/2:(oh-ih)/2:color=#0a0c10{flip_f},setpts=PTS-STARTPTS{tpad_f}[{lbl}]"
                        )
                        in_idx += 1
                    seg_labels.append(f"[{lbl}]")

                cam_lbl = f"cam_{cam}"
                if len(seg_labels) == 1:
                    cam_streams[cam] = seg_labels[0]
                else:
                    filter_parts.append(
                        f"{''.join(seg_labels)}concat=n={len(seg_labels)}:v=1:a=0[{cam_lbl}]"
                    )
                    cam_streams[cam] = f"[{cam_lbl}]"

            # Compose tiles onto background canvas
            base_lbl = "canvas0"
            filter_parts.append(f"color=c=#090b10:s={out_w}x{out_h}:r={EXPORT_FPS}:d={total_dur + 1:.3f}[{base_lbl}]")
            cur_canvas = f"[{base_lbl}]"

            for step_i, (tx, ty, _tw, _th, cam) in enumerate(tile_specs):
                next_lbl = f"comp{step_i}"
                stream_lbl = cam_streams[cam]
                filter_parts.append(
                    f"{cur_canvas}{stream_lbl}overlay=x={tx}:y={ty}:shortest=0:eof_action=pass[{next_lbl}]"
                )
                cur_canvas = f"[{next_lbl}]"

            # Trim exact target duration before HUD overlay
            filter_parts.append(f"{cur_canvas}trim=duration={total_dur:.3f},setpts=PTS-STARTPTS[base_vid]")
            final_video_lbl = "[base_vid]"

            use_overlay_pipe = include_hud or include_timestamp or include_minimap or bool(tile_badges)
            hud_fps = 15
            hud_renderer = None
            if use_overlay_pipe:
                hud_idx = in_idx
                input_args.extend([
                    "-f", "rawvideo",
                    "-pix_fmt", "rgba",
                    "-s", f"{out_w}x{out_h}",
                    "-r", str(hud_fps),
                    "-i", "pipe:0",
                ])
                filter_parts.append(
                    f"[base_vid][{hud_idx}:v]overlay=0:0:shortest=1:eof_action=repeat,format=yuv420p[outv]"
                )
                final_video_lbl = "[outv]"
                hud_renderer = HudOverlayRenderer(
                    width=out_w,
                    height=out_h,
                    detail=detail,
                    start_sec=start_sec,
                    include_hud=include_hud,
                    include_timestamp=include_timestamp,
                    speed_unit=speed_unit,
                    tile_badges=tile_badges,
                    include_minimap=include_minimap,
                    cache_dir=cache_dir,
                )
            else:
                filter_parts.append("[base_vid]format=yuv420p[outv]")
                final_video_lbl = "[outv]"

            enc = BEST_ENCODER

            def _build_cmd(codec: str) -> list[str]:
                return [
                    FFMPEG_EXE,
                    "-y",
                    "-hide_banner",
                    "-loglevel",
                    "error",
                    "-progress",
                    "pipe:1",
                    *input_args,
                    "-filter_complex",
                    ";".join(filter_parts),
                    "-map",
                    final_video_lbl,
                    *_build_enc_args(codec, quality),
                    "-movflags",
                    "+faststart",
                    str(out_path),
                ]

            try:
                _run_ffmpeg_with_progress(
                    _build_cmd(enc),
                    job,
                    total_dur,
                    stdin_pipe=use_overlay_pipe,
                    hud_renderer=hud_renderer,
                    hud_fps=hud_fps,
                )
            except Exception as hw_exc:
                if enc == "libx264" or job.cancelled:
                    raise
                logger.warning("Hardware-Encoder %s fehlgeschlagen, Neuversuch mit libx264: %s", enc, hw_exc)
                job.encoder = "libx264"
                job.message = "Hardware-Encoder nicht verfügbar, wechsle zu x264..."
                _run_ffmpeg_with_progress(
                    _build_cmd("libx264"),
                    job,
                    total_dur,
                    stdin_pipe=use_overlay_pipe,
                    hud_renderer=hud_renderer,
                    hud_fps=hud_fps,
                )
            job.progress = 100.0
            job.status = "done"
            job.message = "Export erfolgreich abgeschlossen!"
            logger.info("Export fertig: %s (Encoder=%s)", job.filename, job.encoder)
        except Exception as exc:
            if job.cancelled:
                logger.info("Export abgebrochen: %s", job.filename)
            else:
                job.status = "error"
                job.error = str(exc)
                job.message = f"Fehler: {exc}"
                logger.error("Export fehlgeschlagen: %s – %s", job.filename, exc)
        finally:
            shutil.rmtree(tmp_dir, ignore_errors=True)

    threading.Thread(target=_worker, daemon=True).start()
    return job


def _build_enc_args(codec: str, quality: str = "balanced") -> list[str]:
    """Build FFmpeg video encoder CLI arguments with quality tuning for NVENC/AMF/QSV/x264."""
    if codec == "libx264":
        return ["-c:v", "libx264", "-preset", "fast", "-crf", "16" if quality == "high" else "21"]
    if codec == "h264_amf":
        qp = "18" if quality == "high" else "25"
        return [
            "-c:v", "h264_amf",
            "-quality", "quality" if quality == "high" else "balanced",
            "-rc", "cqp", "-qp_i", qp, "-qp_p", qp,
        ]
    if codec == "h264_nvenc":
        return ["-c:v", "h264_nvenc", "-preset", "p5", "-cq", "18" if quality == "high" else "23"]
    if codec == "h264_qsv":
        gq = "18" if quality == "high" else "23"
        return ["-c:v", "h264_qsv", "-preset", "medium", "-global_quality", gq]
    return ["-c:v", codec]


AP_MAP = {0: "off", 1: "TACC", 2: "Autosteer", 3: "FSD"}


def _wall_iso_at(segments: list[dict[str, Any]], t_global: float) -> str:
    """Resolve unified timeline offset to an ISO-8601 UTC-formatted timestamp string."""
    for seg in segments:
        if seg["timeline_start"] - 0.05 <= t_global <= seg["timeline_end"] + 0.05:
            ws = seg.get("wall_start")
            if ws:
                try:
                    dt = datetime.fromisoformat(ws) + timedelta(seconds=max(0.0, t_global - seg["timeline_start"]))
                    return dt.strftime("%Y-%m-%dT%H:%M:%S.") + f"{dt.microsecond // 1000:03d}Z"
                except ValueError:
                    pass
            break
    return ""


def _filter_telemetry_range(
    detail: dict[str, Any],
    start_sec: float | None,
    end_sec: float | None,
) -> list[dict[str, Any]]:
    total = float(detail.get("total_duration", 0.0) or 0.0)
    s_val = max(0.0, float(start_sec)) if start_sec is not None else 0.0
    e_val = min(total, float(end_sec)) if (end_sec is not None and total > 0) else (float(end_sec) if end_sec is not None else total)
    if e_val < s_val:
        e_val = s_val
    return [
        item for item in detail.get("telemetry", [])
        if s_val - 0.05 <= float(item.get("t", 0.0)) <= e_val + 0.05
    ]


def build_telemetry_csv(
    detail: dict[str, Any],
    start_sec: float | None = None,
    end_sec: float | None = None,
) -> str:
    """Export frame-level SEI telemetry as Excel-compatible UTF-8 BOM CSV."""
    rows = _filter_telemetry_range(detail, start_sec, end_sec)
    segments = detail.get("segments", [])
    buf = io.StringIO()
    buf.write("\ufeff")
    writer = csv.writer(buf, lineterminator="\n")
    writer.writerow([
        "time_offset_s",
        "timestamp",
        "speed_kmh",
        "speed_mph",
        "speed_mps",
        "gear",
        "autopilot",
        "throttle_pct",
        "brake",
        "steering_deg",
        "blinker_left",
        "blinker_right",
        "lat",
        "lon",
        "heading_deg",
        "accel_x_mps2",
        "accel_y_mps2",
        "accel_z_mps2",
        "g_total",
    ])
    for item in rows:
        t_val = float(item.get("t", 0.0))
        spd_mps = float(item.get("speed_mps", 0.0))
        ax = float(item.get("ax", 0.0))
        ay = float(item.get("ay", 0.0))
        az = float(item.get("az", 0.0))
        g_total = round(math.hypot(ax, ay) / 9.80665, 3)
        writer.writerow([
            f"{t_val:.3f}",
            _wall_iso_at(segments, t_val),
            f"{spd_mps * 3.6:.2f}",
            f"{spd_mps * 2.23694:.2f}",
            f"{spd_mps:.3f}",
            GEAR_MAP.get(item.get("gear", 0), "P"),
            AP_MAP.get(item.get("ap", 0), "off"),
            f"{float(item.get('throttle', 0.0)):.1f}",
            1 if item.get("brake") else 0,
            f"{float(item.get('steering', 0.0)):.1f}",
            1 if item.get("bl") else 0,
            1 if item.get("br") else 0,
            f"{float(item.get('lat', 0.0)):.6f}",
            f"{float(item.get('lon', 0.0)):.6f}",
            f"{float(item.get('hdg', 0.0)):.1f}",
            f"{ax:.3f}",
            f"{ay:.3f}",
            f"{az:.3f}",
            f"{g_total:.3f}",
        ])
    return buf.getvalue()


def build_telemetry_gpx(
    detail: dict[str, Any],
    start_sec: float | None = None,
    end_sec: float | None = None,
) -> str:
    """Export GPS route & vehicle metadata as valid GPX 1.1 XML."""
    rows = _filter_telemetry_range(detail, start_sec, end_sec)
    segments = detail.get("segments", [])
    title = xml_escape(detail.get("reason_label") or detail.get("title") or "TCam Track")
    gps_rows = [r for r in rows if abs(float(r.get("lat", 0.0))) >= 0.01 or abs(float(r.get("lon", 0.0))) >= 0.01]

    lines = [
        '<?xml version="1.0" encoding="UTF-8"?>',
        '<gpx version="1.1" creator="TCam TeslaCam Viewer" xmlns="http://www.topografix.com/GPX/1/1" xmlns:tcam="https://tcam.local/gpx/1">',
        "  <metadata>",
        f"    <name>{title}</name>",
        "  </metadata>",
    ]

    if gps_rows:
        lines.append("  <trk>")
        lines.append(f"    <name>{title}</name>")
        lines.append("    <trkseg>")
        for item in gps_rows:
            t_val = float(item.get("t", 0.0))
            lat = float(item["lat"])
            lon = float(item["lon"])
            ts_iso = _wall_iso_at(segments, t_val)
            sp_kmh = float(item.get("speed_mps", 0.0)) * 3.6
            hdg = float(item.get("hdg", 0.0))
            gear = xml_escape(GEAR_MAP.get(item.get("gear", 0), "P"))
            ap = xml_escape(AP_MAP.get(item.get("ap", 0), "off"))
            brk = 1 if item.get("brake") else 0
            lines.append(f'      <trkpt lat="{lat:.6f}" lon="{lon:.6f}">')
            if ts_iso:
                lines.append(f"        <time>{xml_escape(ts_iso)}</time>")
            lines.append("        <extensions>")
            lines.append(f"          <tcam:speed_kmh>{sp_kmh:.2f}</tcam:speed_kmh>")
            lines.append(f"          <tcam:heading>{hdg:.1f}</tcam:heading>")
            lines.append(f"          <tcam:gear>{gear}</tcam:gear>")
            lines.append(f"          <tcam:autopilot>{ap}</tcam:autopilot>")
            lines.append(f"          <tcam:brake>{brk}</tcam:brake>")
            lines.append("        </extensions>")
            lines.append("      </trkpt>")
        lines.append("    </trkseg>")
        lines.append("  </trk>")
    elif detail.get("est_lat") is not None and detail.get("est_lon") is not None:
        elat = float(detail["est_lat"])
        elon = float(detail["est_lon"])
        lines.append(f'  <wpt lat="{elat:.6f}" lon="{elon:.6f}">')
        lines.append(f"    <name>{title}</name>")
        lines.append("  </wpt>")

    lines.append("</gpx>")
    return "\n".join(lines) + "\n"
