"""Check that the bundled FFmpeg matches the hand-written license notes.

Prints the FFmpeg version (e.g. ``9.0.2``) on success, exits with code 1 otherwise.
Used by CI (catches Dependabot bumps of imageio-ffmpeg early) and by the release
workflow (which attaches the matching FFmpeg source archive).

    python build/check_ffmpeg_notice.py
"""

from __future__ import annotations

import re
import sys
from pathlib import Path

ROOT = Path(__file__).resolve().parent.parent
BUILD_CONFIGURATION = ROOT / "licenses" / "FFmpeg" / "BUILD_CONFIGURATION.txt"


def ffmpeg_version(raw: str) -> str:
    """'9.0.2-essentials_build-www.gyan.dev' -> '9.0.2', 'n9.0.2-17-gabc' -> '9.0.2'."""
    ver = raw.strip().split("-")[0].lstrip("nN")
    if not re.fullmatch(r"\d+\.\d+(?:\.\d+)?", ver):
        raise ValueError(f"Unerwartete FFmpeg-Version: {raw!r}")
    return ver


def main() -> int:
    import imageio_ffmpeg

    try:
        ver = ffmpeg_version(imageio_ffmpeg.get_ffmpeg_version())
    except ValueError as exc:
        print(f"FEHLER: {exc}", file=sys.stderr)
        return 1
    notes = BUILD_CONFIGURATION.read_text(encoding="utf-8")
    if f"FFmpeg {ver}," not in notes:
        print(
            f"FEHLER: FFmpeg {ver} passt nicht zu licenses/FFmpeg/BUILD_CONFIGURATION.txt - "
            "Lizenzhinweise (THIRD_PARTY_NOTICES.md, licenses/FFmpeg) aktualisieren.",
            file=sys.stderr,
        )
        return 1
    print(ver)
    return 0


if __name__ == "__main__":
    sys.exit(main())
