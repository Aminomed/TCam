# Third-Party Notices – TCam

**Deutsch:** TCam selbst steht unter der MIT-Lizenz (Datei `LICENSE` im Repository bzw. `LICENSE.txt` neben `TCam.exe`). Das Windows-Portable-Paket enthält zusätzlich Software Dritter, die unter eigenen Lizenzen steht – insbesondere FFmpeg unter der GNU GPL v3. Diese Datei nennt die mitgelieferten Komponenten, ihre Lizenzen und für FFmpeg, wo der vollständige Quellcode erhältlich ist. Die vollständigen Lizenztexte liegen im Ordner `licenses/` neben `TCam.exe`; die Liste aller mitgelieferten Python-Pakete wird beim Build automatisch erzeugt und steht am Ende von `THIRD_PARTY_NOTICES.txt`.

**Keine Rechtsberatung:** Diese Übersicht wurde sorgfältig, aber ohne juristische Prüfung erstellt.

**English:** TCam itself is licensed under the MIT License. The Windows portable package also contains third-party software under its own licenses, most notably FFmpeg under the GNU GPL v3. This file lists these components, their licenses and, for FFmpeg, where to obtain the complete source code. Full license texts are in the `licenses/` folder next to `TCam.exe`. The list of all bundled Python packages is generated during the build and appended to `THIRD_PARTY_NOTICES.txt`. This is not legal advice.


## Overview

- **TCam** – MIT License, Copyright (c) 2026 TCam Contributors – `LICENSE.txt`
- **FFmpeg 9.0.2** (`ffmpeg.exe`, separate program) – GPL-3.0-or-later – `licenses/FFmpeg/`
- **Python 3.14 runtime** (CPython, Windows build) – PSF License 2.0 plus the licenses of the libraries that are part of the Windows build of Python (OpenSSL, libffi, bzip2, zstd, Tcl/Tk, expat, libmpdec, zlib, mimalloc, ...) – `licenses/Python/`
- **Microsoft Visual C++ Runtime / Universal C Runtime** (`VCRUNTIME140*.dll`, `ucrtbase.dll`, `api-ms-win-*.dll`) – Microsoft redistributable code, see the section "Additional Conditions for this Windows binary build" in `licenses/Python/LICENSE.txt`
- **PyInstaller bootloader** (part of `TCam.exe`) – GPL-2.0-or-later with the PyInstaller Bootloader Exception – `licenses/pyinstaller/`
- **Microsoft WebView2 SDK 1.0.3856.49** (`Microsoft.Web.WebView2.Core.dll`, `Microsoft.Web.WebView2.WinForms.dll`, `WebView2Loader.dll`, shipped with pywebview) – Microsoft license (BSD-style) – `licenses/Microsoft.Web.WebView2/LICENSE.txt`
- **Python packages** (FastAPI, Starlette, Pydantic, Uvicorn, Pillow, imageio-ffmpeg, pywebview, pythonnet, ...) – mostly MIT/BSD/Apache-2.0 – see the generated list at the end of `THIRD_PARTY_NOTICES.txt` and `licenses/<package>/`
- **OpenStreetMap** map data and tiles (loaded at runtime, not part of the download) – © OpenStreetMap contributors, ODbL 1.0


## FFmpeg

- File: `_internal/imageio_ffmpeg/binaries/ffmpeg-win-x86_64-v9.0.2.exe`, shipped inside the Python package imageio-ffmpeg 0.8.1. SHA-256: `3256173f3f8bffd7df12227c68adf68025edb1832273a9530688a7bb1ed8edec`
- Version: FFmpeg 9.0.2, version string `9.0.2-essentials_build-www.gyan.dev` (64-bit static Windows build, "release essentials" variant)
- Build provider: Gyan Doshi, https://www.gyan.dev/ffmpeg/builds/ – taken from the GitHub mirror https://github.com/GyanD/codexffmpeg/releases/download/9.0.2/ffmpeg-9.0.2-essentials_build.zip (SHA-256 `60f467265b1e312373dbcd92200c2618a74850f98d3d078e94296bb3fa2047ba`; its `bin/ffmpeg.exe` is byte-identical to the file above). imageio-ffmpeg 0.8.1 pins exactly this archive: https://github.com/imageio/imageio-ffmpeg/blob/v0.8.1/tools/ffmpeg-sources.json
- License: **GPL-3.0-or-later.** The build is configured with `--enable-gpl --enable-version3` and statically links GPL libraries such as libx264, libx265, libxvid, libvidstab, librubberband and AviSynth+. FFmpeg's own code is LGPL-2.1-or-later with optional GPL parts; in this configuration the binary as a whole is licensed under the GNU GPL version 3.
- Files: `licenses/FFmpeg/COPYING.GPLv3.txt` (license text), `licenses/FFmpeg/LICENSE.md` (FFmpeg's license overview), `licenses/FFmpeg/BUILD_CONFIGURATION.txt` (complete configure line, list and versions of the external libraries, hashes)
- How TCam uses FFmpeg: TCam starts `ffmpeg.exe` as a separate program (subprocess) to read and export videos. FFmpeg is not linked into TCam. TCam's own code remains under the MIT License; the GPL applies to FFmpeg.

### Corresponding Source

- **Download next to the program (from TCam v1.0.1):** every GitHub release of TCam carries the FFmpeg source archive of the bundled version (`FFmpeg-<version>-source.tar.gz`, tag `n<version>` of https://github.com/FFmpeg/FFmpeg) as an additional release asset, next to the Windows ZIP; its SHA-256 is listed in `SHA256SUMS.txt`. / **Ab TCam v1.0.1** hängt an jedem GitHub-Release zusätzlich das Quellcode-Archiv der mitgelieferten FFmpeg-Version (`FFmpeg-<Version>-source.tar.gz`) direkt neben dem Windows-ZIP.
- FFmpeg 9.0.2 source code: git tag `n9.0.2` = commit `946fcce07b6dcd0331c8cc609192aeff5e1924f8`, https://github.com/FFmpeg/FFmpeg/tree/n9.0.2 (the build's README names https://github.com/FFmpeg/FFmpeg/commit/946fcce07b), official downloads at https://ffmpeg.org/download.html
- External libraries: the configure line and the library versions published by the build provider are listed in `licenses/FFmpeg/BUILD_CONFIGURATION.txt`; the source code of these libraries is available from the respective upstream projects.

### Written offer / Schriftliches Angebot

**Deutsch:** Für mindestens drei Jahre nach der letzten TCam-Veröffentlichung, die diese FFmpeg-Datei enthält, erhält jede Person, die das Programm erhalten hat, auf Anfrage den vollständigen korrespondierenden Quellcode dieser FFmpeg-Datei (FFmpeg-Quellcode der exakten Version, Quellcode der eingebundenen externen Bibliotheken in den verwendeten Versionen sowie die Build-Konfiguration) kostenlos zum Download. Anfragen bitte als Issue unter https://github.com/Aminomed/TCam/issues stellen. Dieses Angebot gilt ebenso für alle anderen im Paket enthaltenen Komponenten unter der GPL (zum Beispiel PyInstaller).

**English:** For at least three years after the last TCam release that contains this FFmpeg binary, anyone who received it can request the complete Corresponding Source of this FFmpeg binary (FFmpeg source code of the exact version, the source code of the external libraries in the versions used, and the build configuration), provided free of charge as a download. Please open an issue at https://github.com/Aminomed/TCam/issues. This offer also covers every other GPL-licensed component contained in the package (for example PyInstaller).


## Python runtime

TCam bundles the CPython interpreter and standard library (`python314.dll`, `base_library.zip`, `*.pyd`) together with the libraries of the official Windows build of Python (for example `libcrypto-3.dll` and `libssl-3.dll` from OpenSSL, `libffi-8.dll`, `zlib1.dll`, `tcl90.dll`, `tcl9tk90.dll`, `libtommath.dll`). `licenses/Python/LICENSE.txt` is the license file of the Python installation used for the build (PSF License plus the licenses of OpenSSL, libffi, bzip2, zstd and Tcl/Tk, and the conditions for the Microsoft C runtime). `licenses/Python/INCORPORATED_SOFTWARE.rst` is "Licenses and Acknowledgements for Incorporated Software" from the CPython 3.14 documentation (`Doc/license.rst`, tag v3.14.10), see also https://docs.python.org/3.14/license.html


## PyInstaller

TCam is packaged with PyInstaller. Its bootloader is part of `TCam.exe` and is licensed under the GPL-2.0-or-later with the Bootloader Exception, which allows distributing it as part of TCam. PyInstaller's run-time hooks are licensed under the Apache License 2.0. Details: `licenses/pyinstaller/COPYING.txt`, source code: https://github.com/pyinstaller/pyinstaller


## Microsoft WebView2 SDK

pywebview ships the WebView2 SDK files `Microsoft.Web.WebView2.Core.dll`, `Microsoft.Web.WebView2.WinForms.dll` and `WebView2Loader.dll` (version 1.0.3856.49, NuGet package Microsoft.Web.WebView2), Copyright (C) Microsoft Corporation. License: `licenses/Microsoft.Web.WebView2/LICENSE.txt` (from pywebview 6.2.1, `webview/lib/Microsoft.Web.WebView2.LICENSE.md`). The Microsoft Edge WebView2 Runtime itself is not included; it is part of current Windows versions or installed by Microsoft under its own license terms.


## Pillow and the libraries bundled with it

The Windows wheel of Pillow includes brotli, FreeType, HarfBuzz, Little CMS, libavif (with its codec libraries), libjpeg-turbo, libpng, libwebp, OpenJPEG, LibTIFF, XZ and zlib-ng. Their license texts are part of `licenses/pillow/LICENSE`.


## Required acknowledgements

- This software is based in part on the work of the Independent JPEG Group. (libjpeg-turbo in Pillow; parts of FFmpeg)
- Portions of this software are copyright © 2026 The FreeType Project (www.freetype.org). All rights reserved. (FreeType 2.14.3 in Pillow and FFmpeg)


## OpenStreetMap

Map tiles and map data © OpenStreetMap contributors. The data is available under the Open Database License (ODbL) 1.0: https://www.openstreetmap.org/copyright. TCam loads map tiles at runtime from tile.openstreetmap.org; they are not part of the download. Videos exported with the mini map contain the text "© OpenStreetMap contributors".


## Trademarks

Tesla is a trademark of Tesla, Inc. Microsoft, Windows and WebView2 are trademarks of the Microsoft group of companies. TCam is not affiliated with or endorsed by these companies or by the projects listed above.
