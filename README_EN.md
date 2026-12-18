# TCam – Local Tesla Dashcam & Sentry Viewer (Windows)

🇩🇪 [Deutsche README](README.md) • 📦 [Download (GitHub Releases)](https://github.com/Aminomed/TCam/releases)

**TCam** is a fast, fully local Windows desktop app (WebView2) styled after Tesla's in-car Dashcam viewer for reviewing, analyzing, trimming, and exporting TeslaCam footage (`SavedClips`, `SentryClips`, `RecentClips`) including embedded H.264 SEI vehicle telemetry.

> **100% Local & Private:** All videos and telemetry stay strictly on your PC. No cloud uploads, no tracking, no account required. TCam only goes online for GPS minimap tiles (turn the map off with `M`) and – only if you enable it or click "Jetzt nach Updates suchen" (check now) yourself – for the update check. See [Privacy](#privacy).

![TCam Preview](docs/preview.png)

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
- From v1.0.1 on you can also verify each download with `gh attestation verify <ZIP> --repo Aminomed/TCam` – see the [Code signing policy](CODE_SIGNING_POLICY.md).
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

## FAQ

**TCam does not start / the window stays blank.**
TCam uses the Microsoft **WebView2** runtime (preinstalled on Windows 11, usually present on Windows 10 via Microsoft Edge). If it is missing, TCam automatically falls back to an Edge/Chrome app window; you can force this with `TCam.exe --browser`, or install Microsoft's "WebView2 Runtime (Evergreen)".

**Windows shows "Windows protected your PC".**
That is SmartScreen's warning for unsigned programs (see above). Verify the download via `SHA256SUMS.txt` or the GitHub build attestation ([Code signing policy](CODE_SIGNING_POLICY.md)).

**Does TCam work offline? What about the map?**
Yes. Offline, the minimap shows a plain grid instead of map tiles; everything else works. Press `M` to hide the map – TCam then makes **no** requests to the tile server. Exports with a burned-in minimap only fetch tiles when you enable that option.

**Which cars are supported?**
Every Tesla with a TeslaCam folder. Thoroughly tested with **HW3 (4 cameras)**. **HW4 with 6 cameras** (incl. pillar cameras) is supported but has seen little real-world footage yet – feedback is very welcome.

**Which video encoder is used for exports?**
TCam tries `NVENC` (NVIDIA) → `AMF` (AMD) → `QSV` (Intel) → `libx264` (CPU). The active one is listed under `?` → **Diagnose kopieren**. NVIDIA and Intel GPUs are not widely tested yet – please report failed exports.

**How do I hear about new versions?**
Enable "Beim Start nach Updates suchen" (check for updates on start) in the `?` dialog (off by default), or watch the repository on GitHub: **Watch → Custom → Releases**.

**Where do I report bugs?**
Open an [issue](https://github.com/Aminomed/TCam/issues), ideally with the text from `?` → **Diagnose kopieren** (user paths are anonymised). Please report security issues privately as described in [SECURITY.md](SECURITY.md).

**How do I uninstall TCam?**
Delete the TCam folder and, if you like, `%LOCALAPPDATA%\TCam\` (settings, cache, log). Your exports in `%USERPROFILE%\Videos\TCam\` stay until you delete them.

---

## Privacy

TCam sends **no** recordings, telemetry or location data to any project server and contains no tracking. It only accesses the network in two cases:

- **Map tiles** from `tile.openstreetmap.org` while the GPS map is visible (or for exports with a minimap). Like any web map, the tile server sees your IP address and the displayed map area, i.e. roughly where the recording was made. The [OSM Foundation privacy policy](https://osmfoundation.org/wiki/Privacy_Policy) applies. Turn it off with `M`.
- **Update check** against `api.github.com` – only if you enable it in the `?` dialog or click "Jetzt nach Updates suchen" (check now) there yourself. Only the request itself is sent (with the TCam version in the User-Agent).

---

## License & Disclaimer

TCam itself is released under the [MIT License](LICENSE). The release ZIP also bundles third-party software, including **FFmpeg** (GPL-3.0), the Python runtime and the Microsoft WebView2 libraries. All licenses and source information are listed in [THIRD_PARTY_NOTICES.md](THIRD_PARTY_NOTICES.md) and inside the ZIP next to `TCam.exe` (`THIRD_PARTY_NOTICES.txt`, `licenses\` folder).

Security: [SECURITY.md](SECURITY.md) • Code signing & build provenance: [Code signing policy](CODE_SIGNING_POLICY.md)

*Independent open-source community project. Not affiliated with or endorsed by Tesla, Inc. Map tiles: © OpenStreetMap contributors.*
