"""Automated core tests for TCam parser, scanner, exporter, and API security."""

from __future__ import annotations

import atexit
import http.client
import json
import os
import shutil
import socket
import struct
import subprocess
import sys
import tempfile
import time
import unittest
import xml.etree.ElementTree as ET
from pathlib import Path

ROOT = Path(__file__).resolve().parent.parent
if str(ROOT) not in sys.path:
    sys.path.insert(0, str(ROOT))

# Keep in-process imports of backend.main away from the real %LOCALAPPDATA%\TCam
_TEST_DATA_DIR = tempfile.mkdtemp(prefix="tcam_test_data_")
os.environ["TCAM_DATA_DIR"] = _TEST_DATA_DIR
atexit.register(shutil.rmtree, _TEST_DATA_DIR, True)

from backend.exporter import _build_enc_args, build_telemetry_csv, build_telemetry_gpx
from backend import __version__
from backend.mp4_parser import (
    _compute_sample_offsets_and_times,
    _decode_tesla_sei_protobuf,
    extract_clip_sei,
    extract_clip_seq_bounds,
    parse_clip_header,
)
from backend.scanner import (
    _detect_telemetry_peaks,
    _prune_directory_cache,
    _resolve_trigger_camera,
    scan_workspace,
)


def _free_port() -> int:
    with socket.socket(socket.AF_INET, socket.SOCK_STREAM) as s:
        s.bind(("127.0.0.1", 0))
        return s.getsockname()[1]


class Mp4ParserHardeningTests(unittest.TestCase):
    def test_empty_and_corrupt_mp4_do_not_crash(self) -> None:
        with tempfile.TemporaryDirectory() as tmp:
            tmp_p = Path(tmp)
            empty_mp4 = tmp_p / "empty.mp4"
            empty_mp4.write_bytes(b"")
            hdr = parse_clip_header(str(empty_mp4))
            self.assertEqual(hdr.duration, 0.0)
            self.assertEqual(extract_clip_sei(str(empty_mp4))["frames"], [])
            self.assertEqual(extract_clip_seq_bounds(str(empty_mp4)), (None, None))

            # Truncated moov atom claiming huge size
            trunc_mp4 = tmp_p / "trunc.mp4"
            trunc_mp4.write_bytes(struct.pack(">I4s", 5000, b"moov") + b"\x00" * 20)
            hdr2 = parse_clip_header(str(trunc_mp4))
            self.assertEqual(hdr2.duration, 0.0)

    def test_corrupt_stsz_count_is_clamped_safely(self) -> None:
        # Build minimal moov -> trak -> mdia -> minf -> stbl -> stsz claiming 999999 samples
        stsz_payload = struct.pack(">III", 0, 0, 999999) + struct.pack(">II", 100, 120)
        stsz_box = struct.pack(">I4s", 8 + len(stsz_payload), b"stsz") + stsz_payload
        stco_payload = struct.pack(">II", 0, 1) + struct.pack(">I", 1024)
        stco_box = struct.pack(">I4s", 8 + len(stco_payload), b"stco") + stco_payload
        stbl_box = struct.pack(">I4s", 8 + len(stsz_box) + len(stco_box), b"stbl") + stsz_box + stco_box
        minf_box = struct.pack(">I4s", 8 + len(stbl_box), b"minf") + stbl_box
        mdia_box = struct.pack(">I4s", 8 + len(minf_box), b"mdia") + minf_box
        trak_box = struct.pack(">I4s", 8 + len(mdia_box), b"trak") + mdia_box
        moov_box = struct.pack(">I4s", 8 + len(trak_box), b"moov") + trak_box

        spans, _pts, _dur = _compute_sample_offsets_and_times(moov_box)
        self.assertEqual(len(spans), 2)

    def test_tesla_sei_protobuf_decoding(self) -> None:
        def varint(v: int) -> bytes:
            out = b""
            while True:
                b = v & 0x7F
                v >>= 7
                if v:
                    out += bytes([b | 0x80])
                else:
                    return out + bytes([b])

        def f_varint(num: int, v: int) -> bytes:
            return varint(num << 3 | 0) + varint(v)

        def f_float(num: int, v: float) -> bytes:
            return varint(num << 3 | 5) + struct.pack("<f", v)

        def f_double(num: int, v: float) -> bytes:
            return varint(num << 3 | 1) + struct.pack("<d", v)

        payload = (
            f_varint(1, 1) + f_varint(2, 1) + f_varint(3, 4242) + f_float(4, 24.5) + f_float(5, 12.5)
            + f_float(6, -3.25) + f_varint(7, 1) + f_varint(9, 1) + f_varint(10, 2)
            + f_double(11, 50.1957) + f_double(12, 8.52422) + f_double(13, 238.5)
            + f_double(14, 0.3) + f_double(15, 6.1) + f_double(16, -0.2) + b"\x80"
        )
        tel = _decode_tesla_sei_protobuf(payload)
        self.assertIsNotNone(tel)
        self.assertEqual(tel["gear"], 1)
        self.assertEqual(tel["seq"], 4242)
        self.assertAlmostEqual(tel["speed_mps"], 24.5, places=2)
        self.assertEqual((tel["bl"], tel["br"], tel["brake"], tel["ap"]), (1, 0, 1, 2))
        self.assertAlmostEqual(tel["lat"], 50.1957, places=4)
        self.assertAlmostEqual(tel["hdg"], 238.5, places=1)
        self.assertAlmostEqual(tel["ay"], 6.1, places=2)


class ScannerTests(unittest.TestCase):
    def test_trigger_camera_hw3_and_hw4(self) -> None:
        hw3 = ["front", "back", "left_repeater", "right_repeater"]
        hw4 = ["front", "back", "left_repeater", "right_repeater", "left_pillar", "right_pillar"]
        self.assertEqual(_resolve_trigger_camera("0", hw3), "front")
        self.assertEqual(_resolve_trigger_camera("5", hw3), "left_repeater")
        self.assertEqual(_resolve_trigger_camera("6", hw3), "right_repeater")
        self.assertEqual(_resolve_trigger_camera("3", hw3), "left_repeater")
        self.assertEqual(_resolve_trigger_camera("3", hw4), "left_pillar")
        self.assertEqual(_resolve_trigger_camera("4", hw4), "right_pillar")
        self.assertEqual(_resolve_trigger_camera("7", hw4), "back")

    def test_peaks_use_ay_for_braking_and_ax_for_lateral(self) -> None:
        # Real AEB event: ay ~ +6 m/s² while speed drops, ax stays ~0.3 (lateral)
        brake_tel = [
            {"t": 10.0 + i * 0.1, "speed_mps": 13.0 - i * 0.6, "ax": 0.3, "ay": 6.0} for i in range(10)
        ]
        peaks = _detect_telemetry_peaks(brake_tel)
        self.assertEqual([p["type"] for p in peaks], ["brake"])
        self.assertAlmostEqual(peaks[0]["severity"], 6.0, places=1)

        swerve_tel = [{"t": 30.0, "speed_mps": 20.0, "ax": -5.0, "ay": 0.2}]
        self.assertEqual([p["type"] for p in _detect_telemetry_peaks(swerve_tel)], ["lateral"])

        accel_tel = [{"t": 50.0, "speed_mps": 15.0, "ax": 0.1, "ay": -4.0}]
        self.assertEqual(_detect_telemetry_peaks(accel_tel), [])

    def test_scan_survives_broken_event_json(self) -> None:
        with tempfile.TemporaryDirectory() as tmp:
            root = Path(tmp)
            good = root / "SavedClips" / "2026-01-02_10-00-00"
            bad = root / "SentryClips" / "2026-01-01_10-00-00"
            weird = root / "SentryClips" / "2026-01-01_11-00-00"
            for folder in (good, bad, weird):
                folder.mkdir(parents=True)
                (folder / f"{folder.name}-front.mp4").write_bytes(b"\x00" * 64)
            (good / "event.json").write_text(json.dumps({"timestamp": "2026-01-02T10:00:30", "est_lat": "50.1", "est_lon": "8.5"}))
            (bad / "event.json").write_text(json.dumps({"timestamp": 12345, "est_lat": "n/a", "est_lon": "999", "camera": "7"}))
            (weird / "event.json").write_bytes(b"\xff\xfe not json")
            events = scan_workspace(str(root))
            self.assertEqual(len(events), 3)
            by_title = {e["title"]: e for e in events}
            self.assertEqual(by_title["2026-01-02_10-00-00"]["est_lat"], 50.1)
            self.assertIsNone(by_title["2026-01-01_10-00-00"]["est_lat"])
            self.assertIsNone(by_title["2026-01-01_10-00-00"]["est_lon"])

    def test_prune_directory_cache(self) -> None:
        with tempfile.TemporaryDirectory() as tmp:
            d = Path(tmp)
            for idx in range(5):
                f = d / f"ev_{idx}.json"
                f.write_bytes(b"x" * 100)
                os.utime(f, (1000 + idx, 1000 + idx))
            _prune_directory_cache(d, "*.json", max_files=2, max_bytes=10000)
            remaining = sorted(p.name for p in d.glob("*.json"))
            self.assertEqual(remaining, ["ev_3.json", "ev_4.json"])


class ExporterTests(unittest.TestCase):
    def test_qsv_encoder_args(self) -> None:
        bal = _build_enc_args("h264_qsv", "balanced")
        hi = _build_enc_args("h264_qsv", "high")
        self.assertIn("-global_quality", bal)
        self.assertEqual(bal[bal.index("-global_quality") + 1], "23")
        self.assertEqual(hi[hi.index("-global_quality") + 1], "18")

    def test_csv_and_gpx_export(self) -> None:
        detail = {
            "title": "2026-01-01_12-00-00",
            "reason_label": "Testfahrt",
            "total_duration": 10.0,
            "est_lat": None,
            "est_lon": None,
            "segments": [{"timeline_start": 0.0, "timeline_end": 10.0, "wall_start": "2026-01-01T12:00:00"}],
            "telemetry": [
                {
                    "t": 1.0, "gear": 1, "speed_mps": 10.0, "throttle": 25.0,
                    "steering": -5.0, "bl": 0, "br": 0, "brake": 0, "ap": 2,
                    "lat": 50.1109, "lon": 8.6821, "hdg": 90.0, "ax": 0.5, "ay": -0.2, "az": 9.81,
                }
            ],
        }
        csv_txt = build_telemetry_csv(detail)
        self.assertTrue(csv_txt.startswith("\ufefftime_offset_s,timestamp,speed_kmh"))
        self.assertIn("36.00", csv_txt)

        gpx_txt = build_telemetry_gpx(detail)
        root = ET.fromstring(gpx_txt)
        self.assertTrue(root.tag.endswith("gpx"))
        self.assertIn("50.110900", gpx_txt)


class SecurityAndDiagnosticsApiTests(unittest.TestCase):
    def test_localhost_guard_and_diagnostics(self) -> None:
        port = _free_port()
        with tempfile.TemporaryDirectory() as data_dir:
            env = dict(os.environ)
            env["TCAM_DATA_DIR"] = data_dir
            proc = subprocess.Popen(
                [sys.executable, "-m", "uvicorn", "backend.main:app", "--host", "127.0.0.1", "--port", str(port)],
                cwd=str(ROOT),
                env=env,
                stdout=subprocess.DEVNULL,
                stderr=subprocess.DEVNULL,
            )
            try:
                ready = False
                for _ in range(40):
                    try:
                        conn = http.client.HTTPConnection("127.0.0.1", port, timeout=2)
                        conn.request("GET", "/api/config", headers={"Host": f"127.0.0.1:{port}"})
                        r = conn.getresponse()
                        r.read()
                        conn.close()
                        if r.status == 200:
                            ready = True
                            break
                    except Exception:
                        time.sleep(0.2)
                self.assertTrue(ready, "Uvicorn test server did not become ready")

                # Invalid Host -> 403
                conn = http.client.HTTPConnection("127.0.0.1", port, timeout=5)
                conn.request("GET", "/api/config", headers={"Host": f"evil.example:{port}"})
                self.assertEqual(conn.getresponse().status, 403)
                conn.close()

                # Foreign Origin on POST -> 403
                conn = http.client.HTTPConnection("127.0.0.1", port, timeout=5)
                conn.request(
                    "POST",
                    "/api/config",
                    body=b'{"speed_unit":"mph"}',
                    headers={
                        "Host": f"127.0.0.1:{port}",
                        "Origin": "https://evil.example",
                        "Content-Type": "application/json",
                    },
                )
                self.assertEqual(conn.getresponse().status, 403)
                conn.close()

                # Diagnostics endpoint -> 200 with version & report text
                conn = http.client.HTTPConnection("127.0.0.1", port, timeout=5)
                conn.request("GET", "/api/diagnostics", headers={"Host": f"127.0.0.1:{port}"})
                resp = conn.getresponse()
                body = json.loads(resp.read().decode("utf-8"))
                conn.close()
                self.assertEqual(resp.status, 200)
                self.assertIn("TCam Version:", body["text"])
                self.assertIn("gestartet", body["text"])  # startup line is logged to tcam.log

                # Export with end before start -> 400 instead of a silent 5 s video
                conn = http.client.HTTPConnection("127.0.0.1", port, timeout=5)
                conn.request(
                    "POST",
                    "/api/export",
                    body=json.dumps({"event_id": "x", "start_sec": 40, "end_sec": 20}).encode("utf-8"),
                    headers={"Host": f"127.0.0.1:{port}", "Content-Type": "application/json"},
                )
                self.assertEqual(conn.getresponse().status, 400)
                conn.close()
            finally:
                proc.terminate()
                try:
                    proc.wait(timeout=5)
                except Exception:
                    proc.kill()


class WindowedStartTests(unittest.TestCase):
    def test_server_config_works_without_std_streams(self) -> None:
        """A double-clicked windowed EXE has sys.stdout/stderr = None; uvicorn must still start."""
        import run

        saved_out, saved_err = sys.stdout, sys.stderr
        try:
            sys.stdout, sys.stderr = None, None
            run._ensure_std_streams()
            self.assertIsNotNone(sys.stdout)
            self.assertIsNotNone(sys.stderr)
            sys.stdout, sys.stderr = None, None
            server = run._build_server(_free_port())  # raised ValueError before the fix
            self.assertIsNotNone(server)
        finally:
            for stream in (sys.stdout, sys.stderr):
                if stream not in (None, saved_out, saved_err):
                    stream.close()
            sys.stdout, sys.stderr = saved_out, saved_err


class DiagnosticsPrivacyTests(unittest.TestCase):
    def test_home_folder_is_masked(self) -> None:
        from backend.main import _mask_private_paths

        home = str(Path.home())
        masked = _mask_private_paths(f"Fehler in {home}{os.sep}Videos{os.sep}TCam")
        self.assertNotIn(home, masked)
        self.assertIn("~", masked)


class VersionConsistencyTests(unittest.TestCase):
    def test_version_matches_exe_resource_and_changelog(self) -> None:
        parts = [int(p) for p in __version__.split(".")]
        while len(parts) < 4:
            parts.append(0)
        tuple_txt = "(" + ", ".join(str(p) for p in parts) + ")"
        dotted = ".".join(str(p) for p in parts)
        info = (ROOT / "build" / "version_info.txt").read_text(encoding="utf-8")
        self.assertIn(f"filevers={tuple_txt}", info)
        self.assertIn(f"prodvers={tuple_txt}", info)
        self.assertIn(f"u'FileVersion', u'{dotted}'", info)
        self.assertIn(f"u'ProductVersion', u'{dotted}'", info)
        changelog = (ROOT / "CHANGELOG.md").read_text(encoding="utf-8")
        self.assertIn(f"## [{__version__}]", changelog)


if __name__ == "__main__":
    unittest.main()
