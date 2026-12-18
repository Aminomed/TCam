# -*- mode: python ; coding: utf-8 -*-

from pathlib import Path
from PyInstaller.utils.hooks import collect_all, collect_data_files, collect_submodules

SPEC_DIR = Path(SPECPATH).resolve()
ROOT_DIR = SPEC_DIR.parent

datas = [
    (str(ROOT_DIR / "frontend"), "frontend"),
]
binaries = []
hiddenimports = [
    "backend",
    "backend.main",
    "backend.scanner",
    "backend.exporter",
    "backend.mp4_parser",
    "uvicorn.logging",
    "uvicorn.loops",
    "uvicorn.loops.auto",
    "uvicorn.protocols",
    "uvicorn.protocols.http",
    "uvicorn.protocols.http.auto",
    "uvicorn.protocols.websockets",
    "uvicorn.protocols.websockets.auto",
    "uvicorn.lifespan",
    "uvicorn.lifespan.on",
    "tkinter",
    "tkinter.filedialog",
]

for pkg in ("imageio_ffmpeg", "webview", "pythonnet", "clr_loader"):
    d, b, h = collect_all(pkg)
    datas += d
    binaries += b
    hiddenimports += h

# collect_all() also returns the PyInstaller hook modules that pywebview/pythonnet ship
# (webview.__pyinstaller.*, pythonnet._pyinstaller.*). They import PyInstaller itself and
# would drag the build tooling (PyInstaller, setuptools, altgraph, pefile, ...) into the app.
# They are only needed at build time.
hiddenimports = [m for m in hiddenimports if ".__pyinstaller" not in m and "._pyinstaller" not in m]

# Build-only packages that must never be bundled. cffi only needs setuptools for compiling
# extensions; clr_loader uses cffi in ABI mode (ffi.dlopen), so nothing at runtime imports them.
BUILD_ONLY_EXCLUDES = ["PyInstaller", "setuptools", "pkg_resources", "_distutils_hack"]

a = Analysis(
    [str(ROOT_DIR / "run.py")],
    pathex=[str(ROOT_DIR)],
    binaries=binaries,
    datas=datas,
    hiddenimports=hiddenimports,
    hookspath=[],
    hooksconfig={},
    runtime_hooks=[],
    excludes=BUILD_ONLY_EXCLUDES,
    noarchive=False,
    optimize=0,
)

pyz = PYZ(a.pure)

exe = EXE(
    pyz,
    a.scripts,
    [],
    exclude_binaries=True,
    name="TCam",
    debug=False,
    bootloader_ignore_signals=False,
    strip=False,
    upx=False,
    console=False,
    disable_windowed_traceback=False,
    argv_emulation=False,
    target_arch=None,
    codesign_identity=None,
    entitlements_file=None,
    icon=str(ROOT_DIR / "assets" / "tcam.ico"),
    version=str(SPEC_DIR / "version_info.txt"),
)

coll = COLLECT(
    exe,
    a.binaries,
    a.datas,
    strip=False,
    upx=False,
    upx_exclude=[],
    name="TCam",
)

# --- Third-party licenses ----------------------------------------------------
# PyInstaller builds every target in its constructor, so dist/TCam/ is complete
# at this point. Collect the license texts of everything that was bundled
# (build/collect_licenses.py) and put LICENSE.txt, THIRD_PARTY_NOTICES.txt and
# licenses/ next to TCam.exe. Strict: a missing license fails the build.
# TCAM_LICENSES_TOLERANT=1 turns errors into warnings - local experiments only.
import importlib.util
import os
import sys

_collector_spec = importlib.util.spec_from_file_location(
    "tcam_collect_licenses", SPEC_DIR / "collect_licenses.py"
)
collect_licenses = importlib.util.module_from_spec(_collector_spec)
sys.modules[_collector_spec.name] = collect_licenses
_collector_spec.loader.exec_module(collect_licenses)

bundled_sources = [
    src
    for toc in (a.scripts, a.pure, a.binaries, a.datas)
    for _dest, src, _typecode in toc
    if isinstance(src, str) and os.path.isfile(src)
]
license_output = collect_licenses.collect(
    SPEC_DIR / "generated" / "third_party",
    bundled_files=bundled_sources,
)
collect_licenses.install(license_output, Path(DISTPATH) / "TCam")
