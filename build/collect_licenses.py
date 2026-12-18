#!/usr/bin/env python3
"""Collect license texts and third-party notices for the TCam Windows build.

Runs in the build environment (Windows, Python 3.14, packages from
build/requirements-lock.txt) and writes into an output directory
(default: build/generated/third_party):

    LICENSE.txt               TCam's own license (MIT), copied from the repo root
    THIRD_PARTY_NOTICES.txt   the hand-written THIRD_PARTY_NOTICES.md from the
                              repo root, followed by a generated list of every
                              bundled Python distribution (name, version,
                              license, homepage, license files)
    licenses/                 licenses/<distribution>/...  license files from the
                                                          distribution metadata
                              licenses/Python/           LICENSE.txt of the
                                                          interpreter that is bundled
                              licenses/pyinstaller/      also covers the bootloader
                              everything from the repo's licenses/ folder
                              (FFmpeg, Microsoft WebView2 SDK, ...)

Which distributions are listed:
  * the runtime requirements from requirements.txt and their dependencies
    (environment markers evaluated for this interpreter, or for Windows with
    --windows-markers), and
  * when called from build/TCam.spec: every distribution that owns a file that
    PyInstaller actually bundled (``bundled_files``). This also catches build
    tools that end up in the bundle through hooks (e.g. PyInstaller,
    setuptools, packaging).
  * PyInstaller is always listed, because its bootloader is part of TCam.exe.

Modes:
  strict (default, use it for every release build)
      Exit code 1 if a required runtime distribution is not installed, if a
      listed distribution has neither license files in its metadata nor a
      folder licenses/<name>/ in the repo, if the Python LICENSE.txt cannot be
      found or if a hand-maintained repo file is missing.
  tolerant (--tolerant or environment variable TCAM_LICENSES_TOLERANT=1)
      The same problems are only reported as warnings and noted in the output.
      Meant for local tests on Linux/macOS, where Windows-only packages such
      as pythonnet are not installed. Never ship a build made in this mode.

Usage:
    python build/collect_licenses.py [--output DIR] [--tolerant]
                                     [--windows-markers] [--bundled-files FILE]

Only the Python standard library is used. The output is deterministic for a
given build environment (sorted, no timestamps, no local paths).
"""

from __future__ import annotations

import argparse
import importlib.metadata as metadata
import os
import platform
import re
import shutil
import struct
import sys
import sysconfig
from pathlib import Path, PurePosixPath

ROOT_DIR = Path(__file__).resolve().parent.parent
DEFAULT_OUTPUT = ROOT_DIR / "build" / "generated" / "third_party"
REQUIREMENTS = ROOT_DIR / "requirements.txt"
REPO_LICENSE = ROOT_DIR / "LICENSE"
REPO_NOTICES = ROOT_DIR / "THIRD_PARTY_NOTICES.md"
REPO_LICENSES = ROOT_DIR / "licenses"

# Files of the repo's licenses/ folder that must exist (FFmpeg is GPL-3.0 and
# must always ship with its license text and build information).
REQUIRED_REPO_FILES = (
    "FFmpeg/COPYING.GPLv3.txt",
    "FFmpeg/BUILD_CONFIGURATION.txt",
    "Microsoft.Web.WebView2/LICENSE.txt",
)

# Written into the output directory so that it may be wiped on the next run.
MARKER_FILE = ".tcam-third-party"
TOLERANT_ENV = "TCAM_LICENSES_TOLERANT"
CRLF = "\r\n"

# Metadata of these distributions is missing, ambiguous or the License field
# contains the whole license text, so the summary line is given here. The
# full license texts are still copied from the distributions.
LICENSE_OVERRIDES = {
    "clr-loader": "MIT",
    "proxy-tools": "MIT (package metadata), code derived from Werkzeug (BSD-3-Clause)",
    "pyinstaller": (
        "GPL-2.0-or-later WITH PyInstaller Bootloader Exception; "
        "run-time hooks: Apache-2.0"
    ),
    "pyinstaller-hooks-contrib": "GPL-2.0-or-later; run-time hooks: Apache-2.0",
    "pywebview": "BSD-3-Clause",
}

# Trove classifier -> SPDX identifier (only the ones that are unambiguous).
CLASSIFIER_SPDX = {
    "Apache Software License": "Apache-2.0",
    "BSD License": "BSD",
    "GNU General Public License v2 (GPLv2)": "GPL-2.0",
    "GNU General Public License v3 (GPLv3)": "GPL-3.0",
    "GNU Lesser General Public License v2 or later (LGPLv2+)": "LGPL-2.0-or-later",
    "ISC License (ISCL)": "ISC",
    "MIT License": "MIT",
    "MIT No Attribution License (MIT-0)": "MIT-0",
    "Mozilla Public License 2.0 (MPL 2.0)": "MPL-2.0",
    "Python Software Foundation License": "PSF-2.0",
    "The Unlicense (Unlicense)": "Unlicense",
}

HOMEPAGE_LABELS = ("homepage", "home", "home-page")
SOURCE_LABELS = (
    "repository", "source", "source code", "sources", "code", "github", "documentation",
)

LICENSE_NAME_RE = re.compile(
    r"^(licen[cs]e|copying|notice|copyright|authors)([._-].*)?$", re.IGNORECASE
)
NOT_LICENSE_SUFFIXES = {
    ".py", ".pyc", ".pyi", ".pyd", ".so", ".dll", ".exe", ".js", ".json",
    ".html", ".htm", ".css", ".h", ".c",
}
WINDOWS_RESERVED = {
    "CON", "PRN", "AUX", "NUL",
    *(f"COM{i}" for i in range(1, 10)),
    *(f"LPT{i}" for i in range(1, 10)),
}


class LicenseCollectionError(RuntimeError):
    """Raised in strict mode when the license bundle would be incomplete."""


class Reporter:
    """Collects problems; raises at the end in strict mode."""

    def __init__(self, strict: bool) -> None:
        self.strict = strict
        self.problems: list[str] = []

    def info(self, message: str) -> None:
        print(f"[licenses] {message}", flush=True)

    def problem(self, message: str) -> None:
        self.problems.append(message)
        level = "ERROR" if self.strict else "WARNING"
        print(f"[licenses] {level}: {message}", file=sys.stderr, flush=True)

    def finish(self) -> None:
        if self.strict and self.problems:
            raise LicenseCollectionError(
                f"{len(self.problems)} license problem(s), see above. For local "
                f"tests only: --tolerant or {TOLERANT_ENV}=1."
            )


# --- Requirements and environment markers -----------------------------------


def normalize(name: str) -> str:
    """PEP 503 normalized project name."""
    return re.sub(r"[-_.]+", "-", name).lower()


_REQ_NAME_RE = re.compile(r"^\s*([A-Za-z0-9][A-Za-z0-9._-]*)\s*(?:\[([^\]]*)\])?")


def parse_requirement(text: str) -> tuple[str, frozenset[str], str]:
    """Split 'name[extra]>=1; marker' into (name, extras, marker)."""
    requirement, _, marker = text.partition(";")
    match = _REQ_NAME_RE.match(requirement)
    if not match:
        raise ValueError(f"cannot parse requirement {text!r}")
    extras = frozenset(
        normalize(e) for e in (match.group(2) or "").split(",") if e.strip()
    )
    return match.group(1), extras, marker.strip()


def read_requirements(path: Path, seen: set[Path] | None = None) -> list[str]:
    """Requirement lines of a requirements file (follows -r includes)."""
    seen = seen if seen is not None else set()
    path = path.resolve()
    if path in seen:
        return []
    seen.add(path)
    lines: list[str] = []
    for raw in path.read_text(encoding="utf-8").splitlines():
        line = re.sub(r"(^|\s)#.*$", "", raw).strip()
        if not line:
            continue
        include = re.match(r"^(?:-r|--requirement)[=\s]+(.+)$", line)
        if include:
            lines += read_requirements(path.parent / include.group(1).strip(), seen)
        elif not line.startswith("-"):
            lines.append(line)
    return lines


def marker_environment(windows: bool = False) -> dict[str, str]:
    impl = sys.implementation
    impl_version = f"{impl.version.major}.{impl.version.minor}.{impl.version.micro}"
    if impl.version.releaselevel != "final":
        impl_version += impl.version.releaselevel[0] + str(impl.version.serial)
    env = {
        "implementation_name": impl.name,
        "implementation_version": impl_version,
        "os_name": os.name,
        "platform_machine": platform.machine(),
        "platform_python_implementation": platform.python_implementation(),
        "platform_release": platform.release(),
        "platform_system": platform.system(),
        "platform_version": platform.version(),
        "python_full_version": platform.python_version(),
        "python_version": ".".join(platform.python_version_tuple()[:2]),
        "sys_platform": sys.platform,
    }
    if windows:
        env.update(
            os_name="nt",
            platform_machine="AMD64",
            platform_system="Windows",
            sys_platform="win32",
        )
    return env


_MARKER_TOKEN_RE = re.compile(
    r"\s*(?:(?P<string>'[^']*'|\"[^\"]*\")"
    r"|(?P<op>===|==|!=|<=|>=|~=|<|>|\(|\))"
    r"|(?P<word>[A-Za-z_][A-Za-z0-9_.]*))"
)
_VERSION_VARIABLES = {"python_version", "python_full_version", "implementation_version"}


def _version_tuple(text: str) -> tuple[int, ...]:
    match = re.match(r"\s*v?(\d+(?:\.\d+)*)", text)
    return tuple(int(p) for p in match.group(1).split(".")) if match else ()


def _compare(left: str, op: str, right: str, versions: bool) -> bool:
    if op == "in":
        return left in right
    if op == "not in":
        return left not in right
    if op == "===":
        return left == right
    if versions:
        a, b = _version_tuple(left), _version_tuple(right)
        width = max(len(a), len(b))
        a += (0,) * (width - len(a))
        b += (0,) * (width - len(b))
        if op == "~=":
            prefix = len(_version_tuple(right)) - 1
            return a >= b and a[:prefix] == b[:prefix]
    else:
        a, b = left, right
    if op == "==":
        return a == b
    if op == "!=":
        return a != b
    if op == "<":
        return a < b
    if op == "<=":
        return a <= b
    if op == ">":
        return a > b
    if op == ">=":
        return a >= b
    raise ValueError(f"unsupported marker operator {op!r}")


class _MarkerParser:
    """Tiny PEP 508 marker evaluator: or/and, parentheses, comparisons."""

    def __init__(self, text: str, env: dict[str, str]) -> None:
        self.tokens: list[tuple[str, str]] = []
        pos = 0
        text = text.strip()
        while pos < len(text):
            match = _MARKER_TOKEN_RE.match(text, pos)
            if not match or match.end() == pos:
                raise ValueError(f"cannot parse marker {text!r}")
            kind = match.lastgroup or ""
            self.tokens.append((kind, match.group(kind)))
            pos = match.end()
            while pos < len(text) and text[pos].isspace():
                pos += 1
        self.pos = 0
        self.env = env
        self.text = text

    def _peek(self) -> tuple[str, str] | None:
        return self.tokens[self.pos] if self.pos < len(self.tokens) else None

    def _take(self) -> tuple[str, str]:
        token = self._peek()
        if token is None:
            raise ValueError(f"unexpected end of marker {self.text!r}")
        self.pos += 1
        return token

    def parse(self) -> bool:
        result = self._or()
        if self._peek() is not None:
            raise ValueError(f"trailing tokens in marker {self.text!r}")
        return result

    def _or(self) -> bool:
        result = self._and()
        while self._peek() == ("word", "or"):
            self._take()
            right = self._and()
            result = result or right
        return result

    def _and(self) -> bool:
        result = self._atom()
        while self._peek() == ("word", "and"):
            self._take()
            right = self._atom()
            result = result and right
        return result

    def _value(self) -> tuple[str, str | None]:
        """(value, name of the marker variable or None for a literal)."""
        kind, value = self._take()
        if kind == "string":
            return value[1:-1], None
        if kind == "word" and value in self.env:
            return self.env[value], value
        raise ValueError(f"unknown marker variable {value!r} in {self.text!r}")

    def _atom(self) -> bool:
        if self._peek() == ("op", "("):
            self._take()
            result = self._or()
            if self._take() != ("op", ")"):
                raise ValueError(f"missing ')' in marker {self.text!r}")
            return result
        left, left_var = self._value()
        kind, op = self._take()
        if (kind, op) == ("word", "not"):
            if self._take() != ("word", "in"):
                raise ValueError(f"expected 'not in' in marker {self.text!r}")
            op = "not in"
        elif kind == "word" and op != "in":
            raise ValueError(f"unexpected {op!r} in marker {self.text!r}")
        right, right_var = self._value()
        if "extra" in (left_var, right_var):
            left, right = normalize(left), normalize(right)
        versions = bool({left_var, right_var} & _VERSION_VARIABLES)
        return _compare(left, op, right, versions)


def marker_matches(marker: str, env: dict[str, str], extras: frozenset[str]) -> bool:
    if not marker:
        return True
    return any(
        _MarkerParser(marker, {**env, "extra": extra}).parse()
        for extra in sorted({""} | set(extras))
    )


# --- Installed distributions ------------------------------------------------


def _norm_path(path: os.PathLike[str] | str) -> str:
    return os.path.normcase(os.path.realpath(os.fspath(path)))


def installed_distributions() -> tuple[dict[str, metadata.Distribution], list[metadata.Distribution]]:
    """(first distribution per normalized name in sys.path order, all of them)."""
    first: dict[str, metadata.Distribution] = {}
    every: list[metadata.Distribution] = []
    for dist in metadata.distributions():
        name = dist.metadata["Name"]
        if not name:
            continue
        every.append(dist)
        first.setdefault(normalize(name), dist)
    return first, every


def resolve_runtime(
    requirement_lines: list[str],
    index: dict[str, metadata.Distribution],
    env: dict[str, str],
    report: Reporter,
) -> dict[str, metadata.Distribution]:
    """requirements.txt plus all dependencies that apply to ``env``."""
    found: dict[str, metadata.Distribution] = {}
    extras_done: dict[str, frozenset[str]] = {}
    stack: list[tuple[str, frozenset[str], str]] = []
    for line in requirement_lines:
        name, extras, marker = parse_requirement(line)
        if marker_matches(marker, env, frozenset()):
            stack.append((name, extras, "requirements.txt"))
    while stack:
        name, extras, via = stack.pop()
        key = normalize(name)
        if key in extras_done and extras <= extras_done[key]:
            continue
        extras_done[key] = extras_done.get(key, frozenset()) | extras
        dist = index.get(key)
        if dist is None:
            report.problem(f"required runtime distribution '{name}' is not installed ({via})")
            continue
        found[key] = dist
        for requirement in dist.requires or []:
            dep, dep_extras, marker = parse_requirement(requirement)
            if marker_matches(marker, env, extras_done[key]):
                stack.append((dep, dep_extras, f"{via} -> {dist.metadata['Name']}"))
    return found


def owners_of_files(
    files: list[str], every: list[metadata.Distribution]
) -> tuple[dict[str, metadata.Distribution], list[str]]:
    """Map bundled source files to the distributions that installed them."""
    owner: dict[str, metadata.Distribution] = {}
    for dist in every:
        for record in dist.files or []:
            owner.setdefault(_norm_path(dist.locate_file(record)), dist)
    found: dict[str, metadata.Distribution] = {}
    unowned: list[str] = []
    for path in sorted(set(files)):
        dist = owner.get(_norm_path(path))
        if dist is None:
            unowned.append(path)
        else:
            found.setdefault(normalize(dist.metadata["Name"]), dist)
    return found, unowned


def _is_python_runtime_file(path: str) -> bool:
    prefixes = {
        _norm_path(p)
        for p in (
            sys.base_prefix,
            sys.base_exec_prefix,
            sysconfig.get_path("stdlib"),
            sysconfig.get_path("platstdlib"),
        )
        if p
    }
    norm = _norm_path(path)
    return any(norm == p or norm.startswith(p + os.sep) for p in prefixes)


# --- License metadata -------------------------------------------------------


def license_summary(dist: metadata.Distribution) -> str:
    md = dist.metadata
    key = normalize(md["Name"])
    if key in LICENSE_OVERRIDES:
        return LICENSE_OVERRIDES[key]
    expression = (md.get("License-Expression") or "").strip()
    if expression:
        return expression
    text = (md.get("License") or "").strip()
    if text and text.upper() != "UNKNOWN" and "\n" not in text and len(text) <= 80:
        return text
    spdx = []
    for classifier in md.get_all("Classifier") or []:
        parts = [p.strip() for p in classifier.split("::")]
        if parts[0] == "License" and len(parts) > 1:
            spdx.append(CLASSIFIER_SPDX.get(parts[-1], parts[-1]))
    if spdx:
        return " OR ".join(sorted(set(spdx)))
    if text and text.upper() != "UNKNOWN":
        return text.splitlines()[0].strip()
    return "see license files"


def homepage(dist: metadata.Distribution) -> str:
    md = dist.metadata
    urls: dict[str, str] = {}
    for entry in md.get_all("Project-URL") or []:
        label, _, url = entry.partition(",")
        urls.setdefault(label.strip().lower(), url.strip())
    for label in HOMEPAGE_LABELS:
        if urls.get(label):
            return urls[label]
    if md.get("Home-page") and md["Home-page"].strip().upper() != "UNKNOWN":
        return md["Home-page"].strip()
    for label in SOURCE_LABELS:
        if urls.get(label):
            return urls[label]
    return next(iter(sorted(urls.values())), "")


def _dist_info_prefix(dist: metadata.Distribution) -> str | None:
    """RECORD-relative path of the distribution's own .dist-info folder."""
    for record in dist.files or []:
        parts = PurePosixPath(str(record)).parts
        if len(parts) == 2 and parts[0].endswith(".dist-info") and parts[1] == "METADATA":
            return parts[0]
    return None


def license_files(dist: metadata.Distribution) -> list[tuple[str, Path]]:
    """(relative destination name, source path) of all license files."""
    files = dist.files or []
    info = _dist_info_prefix(dist)
    declared = set()
    for entry in dist.metadata.get_all("License-File") or []:
        declared.add(f"{info}/licenses/{entry}")
        declared.add(f"{info}/{entry}")
    result: dict[str, Path] = {}
    for record in sorted(files, key=str):
        rel = PurePosixPath(str(record))
        name = rel.name
        is_declared = str(rel) in declared
        is_license_name = (
            LICENSE_NAME_RE.match(name) is not None
            and rel.suffix.lower() not in NOT_LICENSE_SUFFIXES
        )
        in_licenses_dir = info is not None and str(rel).startswith(f"{info}/licenses/")
        if not (is_declared or is_license_name or in_licenses_dir):
            continue
        if any(part == "__pycache__" for part in rel.parts):
            continue
        source = Path(dist.locate_file(record))
        if not source.is_file():
            continue
        if info and str(rel).startswith(f"{info}/licenses/"):
            dest = str(rel)[len(info) + len("/licenses/"):]
        elif info and str(rel).startswith(f"{info}/"):
            dest = str(rel)[len(info) + 1:]
        else:
            dest = str(rel)
        dest = safe_relative_path(dest)
        while dest in result and result[dest] != source:
            dest = _with_suffix_counter(dest)
        result[dest] = source
    return sorted(result.items())


def _with_suffix_counter(dest: str) -> str:
    stem, dot, ext = dest.rpartition(".")
    if not dot or "/" in ext:
        return dest + "_2"
    return f"{stem}_2.{ext}"


def safe_component(name: str) -> str:
    """A single path component that is valid on Windows."""
    cleaned = re.sub(r'[<>:"/\\|?*\x00-\x1f]', "_", name).rstrip(" .")
    if not cleaned or cleaned in {".", ".."}:
        cleaned = "_"
    if cleaned.split(".")[0].upper() in WINDOWS_RESERVED:
        cleaned = "_" + cleaned
    return cleaned


def safe_relative_path(path: str) -> str:
    parts = [p for p in re.split(r"[\\/]+", path) if p and p != "."]
    return "/".join(safe_component(p) for p in parts)


# --- Output -----------------------------------------------------------------


def _write_text(path: Path, text: str) -> None:
    """Write CRLF text for Windows users; non-ASCII text gets a UTF-8 BOM so
    that every Notepad version detects the encoding."""
    lines = text.replace("\r\n", "\n").replace("\r", "\n").split("\n")
    content = CRLF.join(line.rstrip() for line in lines).rstrip() + CRLF
    encoding = "utf-8" if content.isascii() else "utf-8-sig"
    path.parent.mkdir(parents=True, exist_ok=True)
    with open(path, "w", encoding=encoding, newline="") as handle:
        handle.write(content)


def _copy_file(source: Path, dest: Path) -> None:
    dest.parent.mkdir(parents=True, exist_ok=True)
    shutil.copyfile(source, dest)


def _prepare_output(output: Path) -> None:
    if output.exists():
        if not output.is_dir():
            raise LicenseCollectionError(f"output path {output} is not a directory")
        if any(output.iterdir()) and not (output / MARKER_FILE).is_file():
            raise LicenseCollectionError(
                f"refusing to overwrite {output}: it is not empty and was not "
                f"created by this script (no {MARKER_FILE})"
            )
        shutil.rmtree(output)
    output.mkdir(parents=True)
    (output / MARKER_FILE).write_text(
        "Generated by build/collect_licenses.py - safe to delete.\n", encoding="utf-8"
    )


def find_python_license() -> Path | None:
    candidates = [
        Path(sys.base_prefix) / "LICENSE.txt",
        Path(sys.base_exec_prefix) / "LICENSE.txt",
        Path(sysconfig.get_path("stdlib")) / "LICENSE.txt",
        Path(sys.base_prefix) / "LICENSE",
    ]
    for candidate in candidates:
        if candidate.is_file():
            return candidate
    return None


def python_description() -> str:
    bits = struct.calcsize("P") * 8
    return (
        f"{platform.python_implementation()} {platform.python_version()} "
        f"({bits} bit, {sys.platform})"
    )


def collect(
    output: os.PathLike[str] | str = DEFAULT_OUTPUT,
    *,
    bundled_files: list[str] | None = None,
    strict: bool | None = None,
    windows_markers: bool = False,
) -> Path:
    """Write LICENSE.txt, THIRD_PARTY_NOTICES.txt and licenses/ to ``output``.

    ``bundled_files``: source paths of everything PyInstaller bundles (from the
    Analysis TOCs). ``strict=None`` means strict unless TCAM_LICENSES_TOLERANT=1.
    Raises LicenseCollectionError in strict mode if anything is missing.
    """
    if strict is None:
        strict = os.environ.get(TOLERANT_ENV, "").strip() not in {"1", "true", "yes"}
    report = Reporter(strict)
    output = Path(output).resolve()
    report.info(f"collecting third-party licenses into {output} ({'strict' if strict else 'TOLERANT'})")
    _prepare_output(output)
    licenses_dir = output / "licenses"
    licenses_dir.mkdir()

    for rel in REQUIRED_REPO_FILES:
        if not (REPO_LICENSES / rel).is_file():
            report.problem(f"repo file licenses/{rel} is missing")
    for path in (REPO_LICENSE, REPO_NOTICES, REQUIREMENTS):
        if not path.is_file():
            report.problem(f"repo file {path.name} is missing")

    # 1. Distributions: runtime requirements + owners of bundled files.
    index, every = installed_distributions()
    env = marker_environment(windows=windows_markers)
    requirement_lines = read_requirements(REQUIREMENTS) if REQUIREMENTS.is_file() else []
    listed = resolve_runtime(requirement_lines, index, env, report)
    if bundled_files is not None:
        owned, unowned = owners_of_files(list(bundled_files), every)
        for key in sorted(set(owned) - set(listed)):
            report.info(f"bundled although not a runtime requirement: {owned[key].metadata['Name']}")
        listed.update(owned)
        other = [p for p in unowned if not _is_python_runtime_file(p)
                 and not _norm_path(p).startswith(_norm_path(ROOT_DIR) + os.sep)]
        if other:
            report.info(f"{len(other)} bundled file(s) belong to no Python distribution "
                        "(system/runtime files, see the notices for Python/Microsoft runtimes):")
            for path in other:
                report.info(f"  {path}")
    if "pyinstaller" in index:
        listed.setdefault("pyinstaller", index["pyinstaller"])
    else:
        report.problem("PyInstaller is not installed - its bootloader license cannot be collected")

    # 2. Hand-maintained files from the repo.
    repo_license_dirs: set[str] = set()
    if REPO_LICENSES.is_dir():
        for source in sorted(REPO_LICENSES.rglob("*")):
            if source.is_file():
                rel = source.relative_to(REPO_LICENSES).as_posix()
                _copy_file(source, licenses_dir / safe_relative_path(rel))
                repo_license_dirs.add(rel.split("/")[0])

    # 3. Python runtime.
    python_license = find_python_license()
    if python_license is None:
        report.problem("LICENSE.txt of the Python installation not found "
                       f"(looked in {sys.base_prefix})")
        _write_text(licenses_dir / "Python" / "LICENSE.txt",
                    "Python LICENSE.txt was not found in the build environment "
                    "(tolerant build, not for release).\nSee https://docs.python.org/3/license.html")
    else:
        _copy_file(python_license, licenses_dir / "Python" / "LICENSE.txt")

    # 4. License files of every listed distribution.
    entries = []
    for key in sorted(listed):
        dist = listed[key]
        folder = safe_component(key)
        for dest, source in license_files(dist):
            target = licenses_dir / folder / dest
            if target.exists():
                report.problem(f"license file collision: licenses/{folder}/{dest}")
                continue
            _copy_file(source, target)
        # Files from the distribution plus any supplement from the repo.
        copied = _files_below(licenses_dir, folder)
        if not copied:
            report.problem(
                f"no license file for {dist.metadata['Name']} {dist.version} - add "
                f"licenses/{folder}/ to the repo"
            )
        entries.append((dist, copied))

    # 5. THIRD_PARTY_NOTICES.txt and LICENSE.txt.
    if REPO_LICENSE.is_file():
        _write_text(output / "LICENSE.txt", REPO_LICENSE.read_text(encoding="utf-8"))
    head = REPO_NOTICES.read_text(encoding="utf-8") if REPO_NOTICES.is_file() else ""
    generated = _generated_list(entries, _files_below(licenses_dir, "Python"), report)
    _write_text(output / "THIRD_PARTY_NOTICES.txt", head.rstrip() + "\n\n\n" + generated)

    report.info(f"{len(entries)} distributions, {sum(len(c) for _, c in entries)} license files")
    report.finish()
    return output


def _files_below(licenses_dir: Path, folder: str) -> list[str]:
    base = licenses_dir / folder
    if not base.is_dir():
        return []
    return sorted(
        "licenses/" + p.relative_to(licenses_dir).as_posix()
        for p in base.rglob("*")
        if p.is_file()
    )


def _generated_list(entries, python_files: list[str], report: Reporter) -> str:
    rule = "=" * 78
    lines = [
        rule,
        "Bundled components (generated by build/collect_licenses.py)",
        rule,
        "",
        "Python runtime: " + python_description(),
        "  License:  PSF-2.0, plus the licenses of the libraries bundled with the",
        "            Windows build of Python (OpenSSL, libffi, bzip2, zstd, Tcl/Tk,",
        "            expat, libmpdec, zlib, ...) and the Microsoft C runtime terms",
        "  Homepage: https://www.python.org/",
        "  Files:    " + ("\n            ".join(python_files) or "(none found)"),
        "",
        "PyInstaller bootloader (part of TCam.exe): see 'pyinstaller' below",
        "  (GPL-2.0-or-later with the Bootloader Exception, which allows",
        "  distributing the bootloader as part of TCam.exe)",
        "",
        "Python packages (name, version, license, homepage, license files):",
        "",
    ]
    if report.problems:
        lines += [
            "!!! INCOMPLETE - built in tolerant mode, not for release:",
            *(f"!!! {problem}" for problem in report.problems),
            "",
        ]
    for dist, files in entries:
        lines.append(f"{dist.metadata['Name']} {dist.version}")
        lines.append(f"  License:  {license_summary(dist)}")
        url = homepage(dist)
        if url:
            lines.append(f"  Homepage: {url}")
        if files:
            lines.append(f"  Files:    {files[0]}")
            lines += [f"            {f}" for f in files[1:]]
        else:
            lines.append("  Files:    (none found)")
        lines.append("")
    return "\n".join(lines)


def install(output: os.PathLike[str] | str, dist_dir: os.PathLike[str] | str) -> None:
    """Copy LICENSE.txt, THIRD_PARTY_NOTICES.txt and licenses/ next to TCam.exe."""
    output, dist_dir = Path(output), Path(dist_dir)
    if not dist_dir.is_dir():
        raise LicenseCollectionError(f"build output folder {dist_dir} does not exist")
    for name in ("LICENSE.txt", "THIRD_PARTY_NOTICES.txt"):
        if not (output / name).is_file():
            raise LicenseCollectionError(f"{output / name} is missing")
        shutil.copyfile(output / name, dist_dir / name)
    if (dist_dir / "licenses").exists():
        shutil.rmtree(dist_dir / "licenses")
    shutil.copytree(output / "licenses", dist_dir / "licenses")


def main(argv: list[str] | None = None) -> int:
    parser = argparse.ArgumentParser(
        description=__doc__, formatter_class=argparse.RawDescriptionHelpFormatter
    )
    parser.add_argument("--output", default=str(DEFAULT_OUTPUT),
                        help="output folder (default: build/generated/third_party)")
    parser.add_argument("--tolerant", action="store_true",
                        help="only warn about missing packages/licenses (local tests only)")
    parser.add_argument("--windows-markers", action="store_true",
                        help="evaluate dependency markers as on Windows x64 (for tests on Linux)")
    parser.add_argument("--bundled-files", metavar="FILE",
                        help="text file with one bundled source path per line")
    args = parser.parse_args(argv)
    bundled = None
    if args.bundled_files:
        text = Path(args.bundled_files).read_text(encoding="utf-8")
        bundled = [line.strip() for line in text.splitlines() if line.strip()]
    try:
        collect(
            args.output,
            bundled_files=bundled,
            strict=False if args.tolerant else None,
            windows_markers=args.windows_markers,
        )
    except LicenseCollectionError as exc:
        print(f"[licenses] FAILED: {exc}", file=sys.stderr)
        return 1
    return 0


if __name__ == "__main__":
    sys.exit(main())
