"""End-to-end FFmpeg export tests with synthetic TeslaCam clips (no real recordings needed)."""

from __future__ import annotations

import math
import shutil
import sys
import tempfile
import time
import unittest
import uuid
from pathlib import Path
from unittest import mock

sys.path.insert(0, str(Path(__file__).resolve().parent))

from _synthetic import CLIP_SECONDS, HW3_CAMERAS, make_event, probe_video  # noqa: E402  (sets TCAM_DATA_DIR)

from PIL import Image  # noqa: E402

from backend.exporter import EXPORT_FPS, HudOverlayRenderer, cancel_export_job, start_export_job  # noqa: E402
from backend.scanner import build_event_detail, scan_workspace  # noqa: E402

JOB_TIMEOUT_SEC = 120.0
# Re-encoded exports are trimmed frame-exactly; stream copy can only cut at keyframes (GOP = 1/3 s)
REENCODE_TOLERANCE = 0.15
COPY_TOLERANCE = 0.45


def _rgba_pixels(img: Image.Image) -> list[tuple[int, int, int, int]]:
    data = img.convert("RGBA").tobytes()
    return [tuple(data[i:i + 4]) for i in range(0, len(data), 4)]


def _fake_tile(_self, _z: int, _x: int, _y: int) -> Image.Image:
    """Stand-in for a downloaded OSM tile (tests never contact tile.openstreetmap.org)."""
    return Image.new("RGBA", (256, 256), (40, 60, 80, 255))


def _export_request(event_id: str, **fields) -> dict:
    """Build the params dict exactly like POST /api/export does (ExportRequest.model_dump())."""
    from backend.main import ExportRequest

    return ExportRequest(event_id=event_id, **fields).model_dump()


class ExportPipelineTests(unittest.TestCase):
    """Real FFmpeg runs on a 2-segment, 4-camera event with ~2 s of 320x240 / 36 fps video per segment."""

    @classmethod
    def setUpClass(cls) -> None:
        cls.tmp = Path(tempfile.mkdtemp(prefix="tcam_export_test_"))
        cls.cache_dir = cls.tmp / "cache"
        root = cls.tmp / "TeslaCam"
        make_event(root, start="2026-01-02_10-00-00", segments=2)
        events = scan_workspace(str(root))
        if len(events) != 1:
            shutil.rmtree(cls.tmp, ignore_errors=True)
            raise AssertionError(f"Synthetisches Event nicht gefunden: {events!r}")
        cls.detail = build_event_detail(events[0], cls.cache_dir)

    @classmethod
    def tearDownClass(cls) -> None:
        shutil.rmtree(cls.tmp, ignore_errors=True)

    def _run_export(self, detail: dict | None = None, **fields) -> tuple[object, dict]:
        detail = detail or self.detail
        params = _export_request(detail["id"], **fields)
        # Own folder per export: output names only carry a second-resolution time stamp
        out_dir = self.tmp / f"export_{uuid.uuid4().hex[:8]}"
        job = start_export_job(detail, out_dir, params, cache_dir=self.cache_dir)
        deadline = time.monotonic() + JOB_TIMEOUT_SEC
        while job.status in ("queued", "running") and time.monotonic() < deadline:
            time.sleep(0.05)
        if job.status in ("queued", "running"):
            cancel_export_job(job.job_id)
            self.fail(f"Export nicht nach {JOB_TIMEOUT_SEC:.0f} s fertig ({job.message})")
        self.assertEqual(job.status, "done", f"Export fehlgeschlagen: {job.error or job.message}")
        out = Path(job.output_path)
        self.assertTrue(out.is_file(), f"Exportdatei fehlt: {out}")
        self.assertEqual(out.parent, out_dir)
        self.assertGreater(out.stat().st_size, 1000)
        info = probe_video(out)
        self.assertIsNotNone(info["duration"], info["raw"])
        return job, info

    def assertDuration(self, info: dict, expected: float, tolerance: float) -> None:
        self.assertLess(
            abs(info["duration"] - expected),
            tolerance,
            f"Dauer {info['duration']:.3f} s statt {expected:.3f} s (±{tolerance} s)",
        )

    def test_two_exports_in_the_same_second_get_distinct_files(self) -> None:
        """Regression: names carry only %H%M%S, so back-to-back exports must not overwrite each other."""
        out_dir = self.tmp / f"export_same_second_{uuid.uuid4().hex[:8]}"
        params = _export_request(
            self.detail["id"], start_sec=0.2, end_sec=1.0, layout="single", main_camera="front",
            cameras=["front"], quality="fast_copy", include_hud=False, include_timestamp=False,
        )
        jobs = [start_export_job(self.detail, out_dir, params, cache_dir=self.cache_dir) for _ in range(3)]
        self.assertEqual(len({j.output_path for j in jobs}), 3, [j.filename for j in jobs])
        deadline = time.monotonic() + JOB_TIMEOUT_SEC
        while any(j.status in ("queued", "running") for j in jobs) and time.monotonic() < deadline:
            time.sleep(0.05)
        for j in jobs:
            self.assertEqual(j.status, "done", j.error or j.message)
            self.assertTrue(Path(j.output_path).is_file(), j.output_path)

    def test_synthetic_event_has_two_segments_and_four_cameras(self) -> None:
        d = self.detail
        self.assertEqual(d["cameras"], list(HW3_CAMERAS))
        self.assertEqual(len(d["segments"]), 2)
        self.assertAlmostEqual(d["segments"][1]["timeline_start"], CLIP_SECONDS, delta=0.05)
        self.assertAlmostEqual(d["total_duration"], 2 * CLIP_SECONDS, delta=0.1)
        self.assertEqual(d["route"], [])  # no GPS -> no minimap / no OSM tile download
        for seg in d["segments"]:
            self.assertEqual(sorted(seg["cameras"]), sorted(HW3_CAMERAS))
            self.assertAlmostEqual(seg["cameras"]["front"]["fps"], EXPORT_FPS, delta=0.5)

    def test_grid_with_hud_and_timestamp_across_segment_boundary(self) -> None:
        job, info = self._run_export(
            layout="grid",
            start_sec=1.0,
            end_sec=3.0,  # segment boundary at 2.0 s
            include_hud=True,
            include_timestamp=True,
            include_minimap=False,
            quality="balanced",
        )
        self.assertDuration(info, 2.0, REENCODE_TOLERANCE)
        self.assertEqual(info["fps"], EXPORT_FPS)
        self.assertEqual((info["width"], info["height"]), (1280, 960))  # 2x2 tiles of 640x480
        self.assertIn("_grid_", job.filename)

    def test_single_fast_copy_across_segment_boundary(self) -> None:
        _job, info = self._run_export(
            layout="single",
            main_camera="front",
            start_sec=0.5,
            end_sec=3.5,
            mirror_rear_side=False,
            include_hud=False,
            include_timestamp=False,
            include_minimap=False,
            quality="fast_copy",
        )
        self.assertDuration(info, 3.0, COPY_TOLERANCE)
        # Stream copy keeps the source resolution (no re-encode, no scaling)
        self.assertEqual((info["width"], info["height"]), (320, 240))

    def test_single_fast_copy_within_one_segment(self) -> None:
        _job, info = self._run_export(
            layout="single",
            main_camera="left_repeater",
            start_sec=0.4,
            end_sec=1.6,
            mirror_rear_side=False,
            include_hud=False,
            include_timestamp=False,
            include_minimap=False,
            quality="fast_copy",
        )
        self.assertDuration(info, 1.2, COPY_TOLERANCE)
        self.assertEqual((info["width"], info["height"]), (320, 240))

    def test_pip_focus_layout_across_segment_boundary(self) -> None:
        _job, info = self._run_export(
            layout="pip",
            main_camera="back",
            start_sec=1.5,
            end_sec=2.5,
            mirror_rear_side=True,
            include_hud=True,
            include_timestamp=False,
            include_minimap=False,
            quality="high",
        )
        self.assertDuration(info, 1.0, REENCODE_TOLERANCE)
        self.assertEqual(info["fps"], EXPORT_FPS)
        self.assertEqual((info["width"], info["height"]), (1600, 960))  # 1280 main + 320 side column

    def test_minimap_export_with_synthetic_route_stays_offline(self) -> None:
        # Synthetic GPS route + fake map tiles: the minimap code path runs without contacting OSM
        total = float(self.detail["total_duration"])
        route = [
            {"t": round(total * i / 9, 3), "lat": 50.0 + 0.0002 * i, "lon": 8.0 + 0.0003 * i, "hdg": 45.0, "speed_kmh": 30.0}
            for i in range(10)
        ]
        detail_with_gps = {**self.detail, "route": route}
        with mock.patch.object(HudOverlayRenderer, "_load_dark_osm_tile", _fake_tile), mock.patch(
            "urllib.request.urlopen", side_effect=AssertionError("network access in test")
        ) as urlopen:
            _job, info = self._run_export(
                detail=detail_with_gps,
                layout="single",
                main_camera="front",
                start_sec=0.5,
                end_sec=2.5,
                include_hud=True,
                include_timestamp=True,
                include_minimap=True,
                quality="balanced",
            )
        urlopen.assert_not_called()
        self.assertDuration(info, 2.0, REENCODE_TOLERANCE)
        self.assertEqual(info["fps"], EXPORT_FPS)

    def test_osm_attribution_is_drawn_only_when_tiles_are_used(self) -> None:
        route = [{"t": float(i), "lat": 50.0 + 0.0003 * i, "lon": 8.0 + 0.0004 * i, "hdg": 0.0, "speed_kmh": 20.0} for i in range(5)]
        detail_with_gps = {**self.detail, "route": route}

        def render(tile_loader):
            with mock.patch.object(HudOverlayRenderer, "_load_dark_osm_tile", tile_loader):
                return HudOverlayRenderer(
                    1280, 960, detail_with_gps, 0.0, include_hud=False, include_timestamp=False,
                    speed_unit="kmh", include_minimap=True, cache_dir=self.cache_dir,
                )

        with_tiles = render(_fake_tile)
        without_tiles = render(lambda *_args: None)  # offline: no tiles, no credit
        self.assertIs(with_tiles.map_attribution_drawn, True)
        self.assertIs(without_tiles.map_attribution_drawn, False)

        # Look at the real pixels: put the moving position arrow right on top of the credit box.
        # The credit must still be readable, i.e. composited AFTER the dynamic overlay.
        ax, ay = with_tiles._map_attrib_pos
        aw, ah = with_tiles._map_attrib_img.size
        box = (ax, ay, ax + aw, ay + ah)
        self.assertTrue(
            with_tiles._map_box[0] <= ax and ax + aw <= with_tiles._map_box[2]
            and with_tiles._map_box[1] <= ay and ay + ah <= with_tiles._map_box[3],
            "Quellenangabe liegt nicht im Kartenbereich",
        )
        centre = (ax + aw / 2.0, ay + ah / 2.0)

        def frame_crop(renderer):
            with mock.patch.object(renderer, "_to_map_xy", lambda _lat, _lon: centre):
                raw = renderer.render_frame_bytes(2.0)
            return Image.frombytes("RGBA", (renderer.width, renderer.height), raw).crop(box)

        crop = frame_crop(with_tiles)
        bright = sum(1 for r, g, b, _a in _rgba_pixels(crop) if min(r, g, b) > 180)
        self.assertGreater(bright, 15, "Quellenangabe im Export nicht lesbar (Text fehlt oder verdeckt)")
        attrib = with_tiles._map_attrib_img
        for (r, g, b, a), (fr, fg, fb, _fa) in zip(_rgba_pixels(attrib), _rgba_pixels(crop)):
            if a == 255:  # fully opaque text pixels must survive unchanged
                self.assertEqual((fr, fg, fb), (r, g, b), "Positionsmarker überdeckt die Quellenangabe")

        # Without tiles the corner shows no credit text (only the dark map body / arrow)
        self.assertIsNone(without_tiles._map_attrib_img)

    def test_single_reencode_clamps_end_to_recording(self) -> None:
        total = float(self.detail["total_duration"])
        _job, info = self._run_export(
            layout="single",
            main_camera="back",
            start_sec=total - 1.0,
            end_sec=total + 30.0,  # beyond the end -> clamped to the recording length
            mirror_rear_side=True,
            include_hud=False,
            include_timestamp=True,
            include_minimap=False,
            quality="balanced",
        )
        self.assertDuration(info, 1.0, REENCODE_TOLERANCE)
        self.assertEqual(info["fps"], EXPORT_FPS)


class ExportApiValidationTests(unittest.TestCase):
    """POST /api/export validation, called in-process (no server, no network)."""

    @classmethod
    def setUpClass(cls) -> None:
        from backend import main

        cls.main = main
        cls.tmp = Path(tempfile.mkdtemp(prefix="tcam_export_api_"))
        cls.root = cls.tmp / "TeslaCam"
        make_event(cls.root, start="2026-01-02_10-00-00", segments=2)

    @classmethod
    def tearDownClass(cls) -> None:
        cls.main._refresh_events("")  # drop the synthetic event from the in-process index
        shutil.rmtree(cls.tmp, ignore_errors=True)

    def setUp(self) -> None:
        cfg = {**self.main.DEFAULT_CONFIG, "root_dir": str(self.root), "exports_dir": str(self.tmp / "exports")}
        patcher = mock.patch.object(self.main, "_load_config", side_effect=lambda: dict(cfg))
        patcher.start()
        self.addCleanup(patcher.stop)

    def _status_of(self, **fields) -> int:
        from fastapi import HTTPException

        body = self.main.ExportRequest(**{"event_id": "does-not-exist", **fields})
        with self.assertRaises(HTTPException) as cm:
            self.main.api_start_export(body)
        return cm.exception.status_code

    def test_invalid_ranges_are_rejected_with_400(self) -> None:
        cases = [
            (40.0, 20.0),  # end before start
            (10.0, 10.0),  # empty range
            (10.0, 10.1),  # shorter than 0.2 s
            (-1.0, 5.0),  # negative start
            (math.nan, 5.0),
            (0.0, math.inf),
        ]
        for start, end in cases:
            with self.subTest(start=start, end=end):
                self.assertEqual(self._status_of(start_sec=start, end_sec=end), 400)

    def test_unknown_layout_and_quality_are_rejected(self) -> None:
        self.assertEqual(self._status_of(start_sec=0, end_sec=2, layout="mosaic"), 400)
        self.assertEqual(self._status_of(start_sec=0, end_sec=2, quality="ultra"), 400)

    def test_unknown_event_is_404(self) -> None:
        self.assertEqual(self._status_of(start_sec=0, end_sec=2), 404)

    def test_start_behind_recording_end_and_unknown_cameras_are_rejected(self) -> None:
        event_id = self.main.api_list_events()["events"][0]["id"]
        self.assertEqual(self._status_of(event_id=event_id, start_sec=2 * CLIP_SECONDS + 5, end_sec=99), 400)
        self.assertEqual(self._status_of(event_id=event_id, start_sec=0, end_sec=2, cameras=["dashboard"]), 400)

    def test_api_export_roundtrip(self) -> None:
        event_id = self.main.api_list_events()["events"][0]["id"]
        res = self.main.api_start_export(
            self.main.ExportRequest(
                event_id=event_id,
                start_sec=0.5,
                end_sec=1.5,
                layout="single",
                main_camera="front",
                include_hud=False,
                include_timestamp=False,
                mirror_rear_side=False,
                quality="fast_copy",
            )
        )
        self.assertIn(res["status"], ("queued", "running", "done"))
        deadline = time.monotonic() + JOB_TIMEOUT_SEC
        status = self.main.api_export_status(res["job_id"])
        while status["status"] in ("queued", "running") and time.monotonic() < deadline:
            time.sleep(0.05)
            status = self.main.api_export_status(res["job_id"])
        self.assertEqual(status["status"], "done", status.get("error"))
        out = Path(status["output_path"])
        self.assertTrue(out.is_file())
        self.assertTrue(out.resolve().is_relative_to((self.tmp / "exports").resolve()))
        self.assertLess(abs(probe_video(out)["duration"] - 1.0), COPY_TOLERANCE)


if __name__ == "__main__":
    unittest.main()
