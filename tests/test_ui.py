"""Browser smoke test for the TCam web UI (Playwright), incl. an XSS regression check.

Browser selection: env var TCAM_UI_BROWSER (path to a Chromium-based executable) first,
otherwise the installed Microsoft Edge (channel "msedge"), Google Chrome (channel "chrome")
or Playwright's bundled Chromium. Without Playwright or a usable browser the tests are
skipped, unless TCAM_UI_REQUIRE_BROWSER=1 (set in CI) turns that into a failure.
"""

from __future__ import annotations

import os
import shutil
import sys
import tempfile
import unittest
from pathlib import Path

sys.path.insert(0, str(Path(__file__).resolve().parent))

from _synthetic import LocalServer, make_event  # noqa: E402

try:
    from playwright.sync_api import Error as PlaywrightError
    from playwright.sync_api import sync_playwright
except ImportError:  # optional dev dependency (requirements-dev.txt)
    sync_playwright = None
    PlaywrightError = Exception

XSS_PAYLOAD = '<img src=x onerror="window.__xss=1">'
# reason_label turns "_" into " " ("window.  xss=1" -> sets window.xss), so both globals are checked
XSS_FLAGS_JS = "() => ({ __xss: typeof window.__xss, xss: typeof window.xss })"
NO_XSS = {"__xss": "undefined", "xss": "undefined"}

NORMAL_START = "2026-01-03_09-00-00"  # newest -> opened automatically after load
EVIL_START = "2026-01-02_10-00-00"
EVIL_CARD_DATE = "02.01.2026"

UI_TIMEOUT_MS = 20_000


def _require_browser() -> bool:
    return os.environ.get("TCAM_UI_REQUIRE_BROWSER", "").strip() in ("1", "true", "yes")


def _launch_browser(pw):
    """Return (name, browser) for the first usable Chromium-based browser."""
    args: list[str] = []
    if sys.platform.startswith("linux") and hasattr(os, "geteuid") and os.geteuid() == 0:
        args.append("--no-sandbox")  # Chromium refuses to start as root with the sandbox enabled

    explicit = os.environ.get("TCAM_UI_BROWSER", "").strip()
    if explicit:
        # An explicitly configured browser must work: a typo should not silently skip the UI tests
        return explicit, pw.chromium.launch(headless=True, executable_path=explicit, args=args)

    errors: list[str] = []
    for name, kwargs in (("msedge", {"channel": "msedge"}), ("chrome", {"channel": "chrome"}), ("chromium", {})):
        try:
            return name, pw.chromium.launch(headless=True, args=args, **kwargs)
        except PlaywrightError as exc:
            errors.append(f"{name}: {str(exc).strip().splitlines()[0] if str(exc).strip() else type(exc).__name__}")
    raise RuntimeError("Kein nutzbarer Browser gefunden (" + "; ".join(errors) + ")")


@unittest.skipIf(
    sync_playwright is None and not _require_browser(),
    "playwright nicht installiert (pip install -r requirements-dev.txt)",
)
class WebUiSmokeTests(unittest.TestCase):
    """One server + one browser for the whole class; every test gets a fresh page."""

    @classmethod
    def setUpClass(cls) -> None:
        if sync_playwright is None:
            raise RuntimeError("TCAM_UI_REQUIRE_BROWSER ist gesetzt, aber playwright fehlt")
        cls._tmp = tempfile.mkdtemp(prefix="tcam_ui_")
        tmp = Path(cls._tmp)
        clips_root = tmp / "TeslaCam"
        cls.server = LocalServer(str(tmp / "data"))
        cls._pw = None
        cls.browser = None
        try:
            make_event(clips_root, start=NORMAL_START, event_json={"street": "Teststraße 1", "city": "Musterstadt"})
            make_event(
                clips_root,
                start=EVIL_START,
                event_json={"street": XSS_PAYLOAD, "city": XSS_PAYLOAD, "reason": XSS_PAYLOAD},
            )
            cls.server.start()
            status, cfg = cls.server.json("POST", "/api/config", {"root_dir": str(clips_root)})
            if status != 200:
                raise RuntimeError(f"root_dir konnte nicht gesetzt werden (HTTP {status}): {cfg}")

            cls._pw = sync_playwright().start()
            try:
                cls.browser_name, cls.browser = _launch_browser(cls._pw)
            except RuntimeError as exc:
                if _require_browser():
                    raise
                raise unittest.SkipTest(str(exc))
            sys.stderr.write(f"[test_ui] Browser: {cls.browser_name} {cls.browser.version}\n")
        except BaseException:
            cls._teardown_resources()
            raise

    @classmethod
    def tearDownClass(cls) -> None:
        cls._teardown_resources()

    @classmethod
    def _teardown_resources(cls) -> None:
        if cls.browser is not None:
            try:
                cls.browser.close()
            except Exception:
                pass
            cls.browser = None
        if cls._pw is not None:
            try:
                cls._pw.stop()
            except Exception:
                pass
            cls._pw = None
        cls.server.stop()
        shutil.rmtree(cls._tmp, ignore_errors=True)

    # -- helpers ---------------------------------------------------------------------------

    def _open_app(self):
        """Open a fresh page, wait until both event cards are rendered; returns (page, response, log)."""
        context = self.browser.new_context(viewport={"width": 1400, "height": 900})
        self.addCleanup(context.close)
        page = context.new_page()
        page.set_default_timeout(UI_TIMEOUT_MS)
        log = {"pageerrors": [], "console_errors": []}
        page.on("pageerror", lambda exc: log["pageerrors"].append(str(exc)))
        page.on(
            "console",
            lambda msg: log["console_errors"].append((msg.text, (msg.location or {}).get("url", "")))
            if msg.type == "error"
            else None,
        )
        response = page.goto(self.server.base_url + "/", wait_until="load")
        page.wait_for_function("() => document.querySelectorAll('#eventList .event-card').length >= 2")
        # Let thumbnails (and, before the XSS fix, the injected <img src=x>) finish loading/failing
        page.wait_for_function(
            "() => Array.from(document.querySelectorAll('#eventList img')).every((img) => img.complete)"
        )
        page.wait_for_timeout(300)
        return page, response, log

    def _open_evil_event(self, page) -> None:
        page.locator("#eventList .event-card", has_text=EVIL_CARD_DATE).first.click()
        page.wait_for_function(
            "(d) => { const c = document.querySelector('#eventList .event-card.active'); return c && c.textContent.includes(d); }",
            arg=EVIL_CARD_DATE,
        )
        page.wait_for_function("() => document.querySelectorAll('#videoGrid video[src]').length >= 4")
        page.wait_for_timeout(300)

    # -- tests -----------------------------------------------------------------------------

    def test_index_sends_content_security_policy(self) -> None:
        page, response, _log = self._open_app()
        self.assertIsNotNone(response)
        self.assertEqual(response.status, 200)
        csp = response.headers.get("content-security-policy")
        self.assertTrue(csp, "Antwort auf / enthält keinen Content-Security-Policy-Header")
        directives = {
            part.strip().split()[0]: part.strip().split()[1:]
            for part in csp.split(";")
            if part.strip()
        }
        self.assertIn("script-src", directives)
        self.assertNotIn("'unsafe-inline'", directives["script-src"])
        self.assertNotIn("'unsafe-eval'", directives["script-src"])

    def test_event_list_renders_without_page_errors(self) -> None:
        page, _response, log = self._open_app()
        self.assertEqual(page.locator("#eventList .event-card").count(), 2)
        self.assertEqual(log["pageerrors"], [])
        # The newest (harmless) event is opened automatically
        page.wait_for_function("() => document.querySelectorAll('#videoGrid video[src]').length >= 4")
        self.assertEqual(log["pageerrors"], [])

    def test_xss_payload_from_event_json_is_not_executed(self) -> None:
        page, _response, _log = self._open_app()
        self.assertEqual(page.evaluate(XSS_FLAGS_JS), NO_XSS, "XSS-Payload wurde beim Rendern der Liste ausgeführt")
        self.assertEqual(
            page.locator("#eventList img[onerror], #eventList img[src='x']").count(),
            0,
            "Payload aus event.json wurde als HTML geparst",
        )
        evil_card = page.locator("#eventList .event-card", has_text=EVIL_CARD_DATE)
        self.assertEqual(evil_card.count(), 1)
        self.assertIn("<img", evil_card.inner_text(), "Payload muss wörtlich als Text sichtbar sein")

        self._open_evil_event(page)
        self.assertEqual(page.evaluate(XSS_FLAGS_JS), NO_XSS, "XSS-Payload wurde beim Öffnen der Aufnahme ausgeführt")
        self.assertEqual(page.locator("img[onerror], img[src='x']").count(), 0)
        self.assertIn("<img", page.locator("#hdrTitle").inner_text())

    def test_opening_event_assigns_video_sources(self) -> None:
        page, _response, log = self._open_app()
        self._open_evil_event(page)
        srcs = page.eval_on_selector_all("#videoGrid video[src]", "(els) => els.map((v) => v.getAttribute('src'))")
        self.assertGreaterEqual(len(srcs), 4)
        for src in srcs:
            self.assertTrue(src.startswith("/api/video?path="), src)
        # The video endpoint must answer range requests from the page (CSP connect-src/media-src 'self')
        status, ctype = page.evaluate(
            "async (u) => { const r = await fetch(u, { headers: { Range: 'bytes=0-99' } });"
            " return [r.status, r.headers.get('content-type')]; }",
            srcs[0],
        )
        self.assertIn(status, (200, 206))
        self.assertEqual(ctype, "video/mp4")
        self.assertEqual(log["pageerrors"], [])

        # Decoding needs an H.264-capable browser (Edge/Chrome; not Playwright's open-source Chromium)
        can_h264 = page.evaluate("() => document.createElement('video').canPlayType('video/mp4; codecs=\"avc1.42E01E\"')")
        if not can_h264:
            return
        codes = page.wait_for_function(
            "() => { const vids = Array.from(document.querySelectorAll('#videoGrid video.active-vid[src]'));"
            " if (!vids.length || !vids.every((v) => v.readyState >= 1 || v.error)) return false;"
            " return vids.map((v) => (v.error ? v.error.code : 0)); }"
        ).json_value()
        if any(codes):
            # Server side was verified above, so this is the browser's media stack (e.g. no Media Foundation)
            self.skipTest(f"Browser meldet H.264, kann die Testclips aber nicht dekodieren (MediaError {codes})")

    def test_no_unexpected_console_errors(self) -> None:
        page, _response, log = self._open_app()
        self._open_evil_event(page)
        page.wait_for_timeout(500)
        unexpected = []
        for text, url in log["console_errors"]:
            # Before the XSS fix the injected <img src=x> produces a 404 for /x – that is covered by
            # the XSS test above and would only duplicate its failure here.
            if text.startswith("Failed to load resource") and url.rstrip("/").endswith("/x"):
                continue
            unexpected.append(f"{text} ({url})" if url else text)
        self.assertEqual(unexpected, [], "Unerwartete Konsolenfehler")
        self.assertEqual(log["pageerrors"], [])


if __name__ == "__main__":
    unittest.main()
