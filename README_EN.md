# TCam – Local Tesla Dashcam & Sentry Viewer (Windows)

🇩🇪 [Deutsche README](README.md) • 📦 [Download (GitHub Releases)](https://github.com/Aminomed/TCam/releases)

**TCam** is a fast, fully local Windows desktop app (WebView2) styled after Tesla's in-car Dashcam viewer for reviewing, analyzing, trimming, and exporting TeslaCam footage (`SavedClips`, `SentryClips`, `RecentClips`) including embedded H.264 SEI vehicle telemetry.

> **100% Local & Private:** All videos and telemetry stay strictly on your PC. No cloud uploads, no tracking, no account required (only the optional GPS minimap fetches OpenStreetMap tiles).

<!-- Screenshot placeholder: Add an anonymized screenshot at docs/preview.png
![TCam Preview](docs/preview.png)
-->

---

## Features

- **In-Car Layouts:** `Single`, `2×2` / `3×2` `Grid` (HW3 4-cam & HW4 6-cam), and `Focus` (large main camera + side cameras). **Sentry events** automatically focus the triggering camera.
- **Synchronized Multi-Camera Playback:** Signed per-segment camera start-offset compensation, seamless dual-buffer 1-minute segment transitions, frame stepping (`,`/`.`), and `0.25×`–`4×` playback speed.
- **Live Tesla HUD:** Speed (`km/h` / `mph`), gear (`P/D/R/N`), Autopilot state, turn signals, steering wheel angle, accelerator/brake bar, and G-forces parsed directly from H.264 SEI protobuf data.
- **Inspection Tools:** Up to `6×` digital zoom & pan (mouse wheel + drag), brightness/contrast **Night Boost**, PNG snapshot capture (preserving zoom/filters), timeline event/G-force markers, and interactive GPS minimap.
- **Video & Data Export:**
  - MP4 trimmer with `In`/`Out` markers and loop preview, supporting lossless `fast_copy`, hardware encoders (`NVENC` / `AMF` / `QSV`), or `libx264` – with optional burned-in HUD, timestamp, street name, and GPS minimap.
  - Background export tray so you can keep reviewing clips while rendering.
  - **CSV** (Excel-compatible UTF-8 BOM) and **GPX 1.1** telemetry exports.
- **Fast Clip Management:** Search by street/city/reason/date, sorting, auto-generated thumbnails for driving clips, USB drive detection & folder bookmarks, and safe **Windows Recycle Bin** deletion with a 5-second undo toast (`Ctrl+Z`).

---

## Quick Start (Portable ZIP, No Python Required)

1. Download **`TCam-v...-Windows-Portable.zip`** from [**Releases**](https://github.com/Aminomed/TCam/releases) and extract it to any folder (e.g. `C:\Tools\TCam`).
2. Run **`TCam.exe`**. Closing the window cleanly terminates the local backend server.

### Windows SmartScreen Note
Because this free open-source project does not pay for a commercial code-signing certificate, Windows 10/11 may show a SmartScreen warning on first launch (*"More info" → "Run anyway"*).
- Official ZIP releases are built transparently via **GitHub Actions** directly from this public source code (with `SHA256SUMS.txt`).
- Alternatively, you can run TCam directly from Python source:

```powershell
python -m venv .venv
.\.venv\Scripts\Activate.ps1
pip install -r requirements.txt
python run.py
```

---

## Local Storage Paths

- **Settings, Cache & Logs:** `%LOCALAPPDATA%\TCam\` (log file: `logs\tcam.log`; in the app: `?` → **Diagnose kopieren** for bug reports)
- **Video Exports:** `%USERPROFILE%\Videos\TCam\` (never writes onto your Tesla USB drive)

---

## License & Disclaimer

Released under the [MIT License](LICENSE).

*Independent open-source community project. Not affiliated with or endorsed by Tesla, Inc. Map tiles: © OpenStreetMap contributors.*
