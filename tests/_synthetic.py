"""Synthetic TeslaCam fixtures and a local test server for TCam tests.

Everything here is generated on the fly (FFmpeg lavfi test pattern, invented metadata);
no real dashcam recordings are ever used or stored in the repository.
"""

from __future__ import annotations

import atexit
import http.client
import json
import os
import re
import shutil
import socket
import subprocess
import sys
import tempfile
import time
from datetime import datetime, timedelta
from pathlib import Path
from typing import Any

import imageio_ffmpeg

ROOT = Path(__file__).resolve().parent.parent
if str(ROOT) not in sys.path:
    sys.path.insert(0, str(ROOT))

# Keep in-process imports of backend.main away from the real %LOCALAPPDATA%\TCam (same as test_core.py)
if "backend.main" not in sys.modules:
    _TEST_DATA_DIR = tempfile.mkdtemp(prefix="tcam_test_data_")
    os.environ["TCAM_DATA_DIR"] = _TEST_DATA_DIR
    atexit.register(shutil.rmtree, _TEST_DATA_DIR, True)

FFMPEG_EXE = imageio_ffmpeg.get_ffmpeg_exe()
_SUBPROCESS_FLAGS = subprocess.CREATE_NO_WINDOW if os.name == "nt" else 0

HW3_CAMERAS = ("front", "back", "left_repeater", "right_repeater")
CLIP_FPS = 36
CLIP_SECONDS = 2.0
CLIP_SIZE = "320x240"

_BASE_CLIP_DIR: Path | None = None


def free_port() -> int:
    with socket.socket(socket.AF_INET, socket.SOCK_STREAM) as s:
        s.bind(("127.0.0.1", 0))
        return s.getsockname()[1]


def _cleanup_base_clip_dir() -> None:
    if _BASE_CLIP_DIR is not None:
        shutil.rmtree(_BASE_CLIP_DIR, ignore_errors=True)


def make_clip(path: Path, seconds: float = CLIP_SECONDS, size: str = CLIP_SIZE, fps: int = CLIP_FPS) -> Path:
    """Encode a tiny H.264 test-pattern MP4 (short GOP so stream-copy cuts stay accurate)."""
    path.parent.mkdir(parents=True, exist_ok=True)
    gop = max(1, fps // 3)
    subprocess.run(
        [
            FFMPEG_EXE, "-y", "-hide_banner", "-loglevel", "error",
            "-f", "lavfi", "-i", f"testsrc2=size={size}:rate={fps}:duration={seconds}",
            "-c:v", "libx264", "-preset", "ultrafast", "-pix_fmt", "yuv420p",
            "-g", str(gop), "-keyint_min", str(gop), "-sc_threshold", "0",
            "-an", str(path),
        ],
        check=True,
        capture_output=True,
        timeout=60,
        creationflags=_SUBPROCESS_FLAGS,
    )
    return path


def _base_clip() -> Path:
    """Encode the test pattern once per process; event folders get byte copies of it."""
    global _BASE_CLIP_DIR
    if _BASE_CLIP_DIR is None:
        _BASE_CLIP_DIR = Path(tempfile.mkdtemp(prefix="tcam_base_clip_"))
        atexit.register(_cleanup_base_clip_dir)
    clip = _BASE_CLIP_DIR / "base.mp4"
    if not clip.is_file():
        make_clip(clip)
    return clip


def make_event(
    root: Path,
    category: str = "SavedClips",
    start: str = "2026-01-02_10-00-00",
    segments: int = 2,
    cameras: tuple[str, ...] = HW3_CAMERAS,
    event_json: dict[str, Any] | None = None,
) -> Path:
    """Create `<root>/<category>/<start>/` with Tesla-style one-minute segment names and event.json."""
    folder = root / category / start
    folder.mkdir(parents=True, exist_ok=True)
    base = _base_clip()
    t0 = datetime.strptime(start, "%Y-%m-%d_%H-%M-%S")
    for seg_idx in range(segments):
        seg_name = (t0 + timedelta(minutes=seg_idx)).strftime("%Y-%m-%d_%H-%M-%S")
        for cam in cameras:
            shutil.copyfile(base, folder / f"{seg_name}-{cam}.mp4")
    meta = {
        "timestamp": (t0 + timedelta(seconds=1)).isoformat(),
        "reason": "user_interaction_dashcam_icon_tapped",
        "camera": "0",
    }
    if event_json is not None:
        meta = {**meta, **event_json}
    (folder / "event.json").write_text(json.dumps(meta), encoding="utf-8")
    return folder


_DURATION_RE = re.compile(r"Duration:\s*(\d+):(\d+):(\d+(?:\.\d+)?)")
_FPS_RE = re.compile(r"Video:.*?(\d+(?:\.\d+)?)\s*fps")
_SIZE_RE = re.compile(r"Video:.*?(?<![0-9A-Za-z])(\d{2,5})x(\d{2,5})(?![0-9A-Za-z])")  # not "0x31637661"


def probe_video(path: Path) -> dict[str, Any]:
    """Read duration / fps / size of an MP4 from `ffmpeg -i` stderr (no ffprobe in imageio-ffmpeg)."""
    proc = subprocess.run(
        [FFMPEG_EXE, "-hide_banner", "-i", str(path)],
        capture_output=True,
        timeout=30,
        creationflags=_SUBPROCESS_FLAGS,
    )
    text = proc.stderr.decode("utf-8", errors="ignore")
    info: dict[str, Any] = {"raw": text, "duration": None, "fps": None, "width": None, "height": None}
    m = _DURATION_RE.search(text)
    if m:
        info["duration"] = int(m.group(1)) * 3600 + int(m.group(2)) * 60 + float(m.group(3))
    video_line = next((ln for ln in text.splitlines() if "Video:" in ln), "")
    m = _FPS_RE.search(video_line)
    if m:
        info["fps"] = float(m.group(1))
    m = _SIZE_RE.search(video_line)
    if m:
        info["width"], info["height"] = int(m.group(1)), int(m.group(2))
    return info


class LocalServer:
    """Runs `uvicorn backend.main:app` on a free loopback port with an isolated data dir."""

    def __init__(self, data_dir: str) -> None:
        self.data_dir = data_dir
        self.port = free_port()
        self.base_url = f"http://127.0.0.1:{self.port}"
        self.proc: subprocess.Popen | None = None

    def start(self, timeout: float = 20.0) -> None:
        env = dict(os.environ)
        env["TCAM_DATA_DIR"] = self.data_dir
        self.proc = subprocess.Popen(
            [sys.executable, "-m", "uvicorn", "backend.main:app", "--host", "127.0.0.1", "--port", str(self.port)],
            cwd=str(ROOT),
            env=env,
            stdout=subprocess.DEVNULL,
            stderr=subprocess.DEVNULL,
        )
        deadline = time.monotonic() + timeout
        while time.monotonic() < deadline:
            if self.proc.poll() is not None:
                break
            try:
                status, _headers, _body = self.request("GET", "/api/config", timeout=2)
                if status == 200:
                    return
            except OSError:
                pass
            time.sleep(0.2)
        self.stop()
        raise RuntimeError("Uvicorn test server did not become ready")

    def stop(self) -> None:
        if self.proc is None:
            return
        self.proc.terminate()
        try:
            self.proc.wait(timeout=5)
        except Exception:
            self.proc.kill()
            self.proc.wait(timeout=5)
        self.proc = None

    def request(
        self,
        method: str,
        path: str,
        body: Any = None,
        headers: dict[str, str] | None = None,
        timeout: float = 10,
    ) -> tuple[int, dict[str, str], bytes]:
        hdrs = {"Host": f"127.0.0.1:{self.port}"}
        data = None
        if body is not None:
            data = json.dumps(body).encode("utf-8")
            hdrs["Content-Type"] = "application/json"
            hdrs["Origin"] = self.base_url
        hdrs.update(headers or {})
        conn = http.client.HTTPConnection("127.0.0.1", self.port, timeout=timeout)
        try:
            conn.request(method, path, body=data, headers=hdrs)
            resp = conn.getresponse()
            payload = resp.read()
            # Header names are case-insensitive; normalise to lower case for lookups
            return resp.status, {k.lower(): v for k, v in resp.getheaders()}, payload
        finally:
            conn.close()

    def json(self, method: str, path: str, body: Any = None) -> tuple[int, Any]:
        status, _headers, payload = self.request(method, path, body)
        try:
            return status, json.loads(payload.decode("utf-8"))
        except ValueError:
            return status, None
