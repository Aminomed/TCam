"""TCam WebView2 desktop & browser launcher."""

from __future__ import annotations

import os
import sys


def _ensure_std_streams() -> None:
    """Give windowed builds valid stdout/stderr.

    A PyInstaller ``console=False`` build started by double-click has no standard
    handles, so ``sys.stdout``/``sys.stderr`` are ``None``. uvicorn's default
    logging config calls ``sys.stdout.isatty()`` and would crash the server start
    with ``ValueError: Unable to configure formatter 'default'``.
    """
    if sys.stdout is None:
        sys.stdout = open(os.devnull, "w", encoding="utf-8")
    if sys.stderr is None:
        sys.stderr = open(os.devnull, "w", encoding="utf-8")


_ensure_std_streams()

import argparse  # noqa: E402
import logging  # noqa: E402
import shutil  # noqa: E402
import socket  # noqa: E402
import subprocess  # noqa: E402
import threading  # noqa: E402
import time  # noqa: E402
import urllib.request  # noqa: E402
import webbrowser  # noqa: E402
from pathlib import Path  # noqa: E402

log = logging.getLogger("tcam")


def _find_port(preferred: int = 8420) -> int:
    for port in range(preferred, preferred + 30):
        with socket.socket(socket.AF_INET, socket.SOCK_STREAM) as s:
            if s.connect_ex(("127.0.0.1", port)) != 0:
                return port
    return preferred


def _wait_for_server(port: int, timeout_s: float = 6.0) -> bool:
    deadline = time.time() + timeout_s
    while time.time() < deadline:
        with socket.socket(socket.AF_INET, socket.SOCK_STREAM) as s:
            if s.connect_ex(("127.0.0.1", port)) == 0:
                return True
        time.sleep(0.05)
    return False


def _run_tk_folder_picker(initial_dir: str) -> str:
    import tkinter as tk
    from tkinter import filedialog

    root = tk.Tk()
    root.withdraw()
    root.attributes("-topmost", True)
    init = initial_dir if initial_dir and Path(initial_dir).is_dir() else str(Path.home())
    selected = filedialog.askdirectory(initialdir=init, title="TeslaCam-Ordner auswählen")
    root.destroy()
    return selected or ""


def _open_app_window(url: str) -> None:
    """Open TCam in a borderless Chromium app window or system browser fallback."""
    candidates = [
        shutil.which("msedge"),
        r"C:\Program Files (x86)\Microsoft\Edge\Application\msedge.exe",
        r"C:\Program Files\Microsoft\Edge\Application\msedge.exe",
        shutil.which("chrome"),
        r"C:\Program Files\Google\Chrome\Application\chrome.exe",
        r"C:\Program Files (x86)\Google\Chrome\Application\chrome.exe",
    ]
    for exe in candidates:
        if exe and Path(exe).is_file():
            try:
                subprocess.Popen([exe, f"--app={url}", "--window-size=1440,900"])
                return
            except OSError:
                pass
    webbrowser.open(url)


def _build_server(port: int):
    """Create the uvicorn server without uvicorn's colourised console logging.

    ``log_config=None`` keeps uvicorn away from ``sys.stdout.isatty()``; its error
    logger is attached to ``tcam.log`` by ``backend.main``.
    """
    import uvicorn

    from backend.main import app

    config = uvicorn.Config(app, host="127.0.0.1", port=port, log_level="warning", log_config=None)
    return uvicorn.Server(config)


def _check_gui_stack() -> None:
    """Import the WebView2 GUI stack without opening a window.

    The normal start falls back to the browser window if this import fails, so a packaging
    mistake (missing pythonnet/cffi/WebView2 DLLs) would otherwise go unnoticed in the
    smoke test. On Windows this loads pythonnet, clr_loader/cffi and the bundled
    Microsoft.Web.WebView2 assemblies exactly like the real start does.
    """
    import importlib

    importlib.import_module("webview")
    if os.name == "nt":
        importlib.import_module("webview.platforms.edgechromium")


def _run_smoke_test(url: str) -> int:
    """Check core endpoints and the GUI stack; return a process exit code (0 = ok)."""
    try:
        _check_gui_stack()
        log.info("Smoke-Test: GUI-Stack (pywebview%s) geladen", " + WebView2/.NET" if os.name == "nt" else "")
        for ep in ("/api/config", "/api/diagnostics", "/"):
            with urllib.request.urlopen(f"{url}{ep}", timeout=10) as resp:
                if resp.status != 200:
                    raise RuntimeError(f"Unerwarteter HTTP-Status {resp.status} für {ep}")
        log.info("Smoke-Test OK auf %s", url)
        print(f"TCam smoke-test OK on {url}")
        return 0
    except Exception:
        log.exception("Smoke-Test fehlgeschlagen")
        print("TCam smoke-test FAILED", file=sys.stderr)
        return 1


def main() -> None:
    parser = argparse.ArgumentParser(description="TCam – Tesla Dashcam & Sentry Viewer")
    parser.add_argument("--pick-folder", nargs="?", const="", default=None, help="Open folder picker and exit")
    parser.add_argument("--browser", action="store_true", help="Launch in browser app window instead of WebView2")
    parser.add_argument("--smoke-test", action="store_true", help="Start server, check endpoints, and exit cleanly")
    parser.add_argument("--port", type=int, default=8420, help="Preferred localhost port")
    args = parser.parse_args()

    # Folder picker child process: answer quickly without loading the backend (encoder probe etc.)
    if args.pick_folder is not None:
        print(_run_tk_folder_picker(args.pick_folder))
        return

    if not getattr(sys, "frozen", False):
        os.chdir(Path(__file__).resolve().parent)

    from backend.main import set_folder_picker

    port = _find_port(args.port)
    url = f"http://127.0.0.1:{port}"

    server = _build_server(port)
    server_thread = threading.Thread(target=server.run, daemon=True)
    server_thread.start()

    if not _wait_for_server(port, timeout_s=15.0):
        log.error("Server konnte auf Port %s nicht rechtzeitig starten.", port)
        print("TCam server failed to start in time.", file=sys.stderr)
        sys.exit(1)

    if args.smoke_test:
        code = _run_smoke_test(url)
        server.should_exit = True
        server_thread.join(timeout=3.0)
        sys.exit(code)

    if not args.browser:
        try:
            import webview

            webview.settings["ALLOW_DOWNLOADS"] = True
            window = webview.create_window(
                "TCam – Tesla Dashcam & Sentry Viewer",
                url=url,
                width=1440,
                height=900,
                min_size=(1024, 680),
                background_color="#0a0c10",
            )

            def _pick_via_webview(initial_dir: str) -> str:
                dlg_type = getattr(getattr(webview, "FileDialog", None), "FOLDER", None) or getattr(
                    webview, "FOLDER_DIALOG", 20
                )
                init = initial_dir if initial_dir and Path(initial_dir).is_dir() else str(Path.home())
                res = window.create_file_dialog(dlg_type, directory=init)
                if res and len(res) > 0:
                    return str(res[0])
                return ""

            set_folder_picker(_pick_via_webview)
            webview.start(gui="edgechromium")
            log.info("Fenster geschlossen, TCam wird beendet.")
            server.should_exit = True
            server_thread.join(timeout=2.0)
            os._exit(0)
        except Exception as exc:
            log.warning("WebView2 nicht verfügbar (%s), wechsle zum Browser-Fenster.", exc)
            print(f"WebView2 nicht verfügbar ({exc}), wechsle zum Browser-Fenster...")

    print(f"TCam gestartet auf {url}")
    _open_app_window(url)
    try:
        while server_thread.is_alive():
            server_thread.join(timeout=0.5)
    except KeyboardInterrupt:
        server.should_exit = True
        server_thread.join(timeout=2.0)


if __name__ == "__main__":
    try:
        main()
    except SystemExit:
        raise
    except Exception:
        log.exception("Unerwarteter Fehler beim Start von TCam")
        raise
