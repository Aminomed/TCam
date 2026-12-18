"""Security headers (CSP etc.) and the opt-in GitHub update check – no internet access needed."""

from __future__ import annotations

import asyncio
import inspect
import shutil
import sys
import tempfile
import unittest
import urllib.error
from pathlib import Path
from unittest import mock

sys.path.insert(0, str(Path(__file__).resolve().parent))

from _synthetic import LocalServer  # noqa: E402  (sets TCAM_DATA_DIR before backend.main is imported)

from backend import __version__  # noqa: E402

UPDATE_KEYS = {"enabled", "current", "latest", "update_available", "url", "checked_at", "error"}
RELEASE_URL = "https://github.com/Aminomed/TCam/releases/tag/v99.0.0"


def _parse_csp(value: str) -> dict[str, list[str]]:
    directives: dict[str, list[str]] = {}
    for part in value.split(";"):
        tokens = part.split()
        if tokens:
            directives[tokens[0].lower()] = tokens[1:]
    return directives


class SecurityHeaderApiTests(unittest.TestCase):
    """Runs the real ASGI stack (uvicorn subprocess) so the middleware order is covered, too."""

    @classmethod
    def setUpClass(cls) -> None:
        cls._data_dir = tempfile.mkdtemp(prefix="tcam_sec_data_")
        cls.server = LocalServer(cls._data_dir)
        try:
            cls.server.start()
        except BaseException:
            shutil.rmtree(cls._data_dir, ignore_errors=True)
            raise

    @classmethod
    def tearDownClass(cls) -> None:
        cls.server.stop()
        shutil.rmtree(cls._data_dir, ignore_errors=True)

    def assertSecurityHeaders(self, headers: dict[str, str], where: str) -> None:
        csp = headers.get("content-security-policy")
        self.assertTrue(csp, f"{where}: Content-Security-Policy fehlt")
        d = _parse_csp(csp)
        self.assertIn("script-src", d, f"{where}: script-src fehlt")
        self.assertIn("'self'", d["script-src"])
        self.assertNotIn("'unsafe-inline'", d["script-src"], where)
        self.assertNotIn("'unsafe-eval'", d["script-src"], where)
        self.assertEqual(d.get("default-src"), ["'self'"], where)
        self.assertEqual(d.get("object-src"), ["'none'"], where)
        self.assertEqual(d.get("base-uri"), ["'none'"], where)
        self.assertEqual(d.get("frame-ancestors"), ["'none'"], where)
        # The app itself must keep working: OSM tiles for the minimap, local videos
        self.assertIn("https://tile.openstreetmap.org", d.get("img-src", []), where)
        self.assertIn("'self'", d.get("media-src", []), where)
        self.assertIn("'self'", d.get("connect-src", []), where)

        self.assertEqual(headers.get("x-content-type-options", "").lower(), "nosniff", where)
        # OSM tile usage policy needs a Referer -> strict-origin-when-cross-origin, not no-referrer
        self.assertEqual(headers.get("referrer-policy", "").lower(), "strict-origin-when-cross-origin", where)
        self.assertEqual(headers.get("x-frame-options", "").upper(), "DENY", where)

    def test_security_headers_on_index_and_config(self) -> None:
        for path in ("/", "/api/config"):
            with self.subTest(path=path):
                status, headers, _body = self.server.request("GET", path)
                self.assertEqual(status, 200)
                self.assertSecurityHeaders(headers, path)

    def test_security_headers_on_error_responses(self) -> None:
        status, headers, _body = self.server.request("GET", "/api/events/does-not-exist/detail")
        self.assertEqual(status, 404)
        self.assertSecurityHeaders(headers, "404")

        status, headers, _body = self.server.request("GET", "/api/config", headers={"Host": "evil.example"})
        self.assertEqual(status, 403)
        self.assertSecurityHeaders(headers, "403 (Host-Prüfung)")

    def test_check_updates_is_off_by_default_and_can_be_toggled(self) -> None:
        status, cfg = self.server.json("GET", "/api/config")
        self.assertEqual(status, 200)
        self.assertIn("check_updates", cfg)
        self.assertIs(cfg["check_updates"], False)
        try:
            status, cfg = self.server.json("POST", "/api/config", {"check_updates": True})
            self.assertEqual(status, 200)
            self.assertIs(cfg["check_updates"], True)
            self.assertIs(self.server.json("GET", "/api/config")[1]["check_updates"], True)
        finally:
            status, cfg = self.server.json("POST", "/api/config", {"check_updates": False})
        self.assertEqual(status, 200)
        self.assertIs(cfg["check_updates"], False)

    def test_update_check_endpoint_while_disabled(self) -> None:
        # Make sure the check is off, otherwise the server process would contact api.github.com
        status, cfg = self.server.json("POST", "/api/config", {"check_updates": False})
        self.assertEqual(status, 200)
        if cfg.get("check_updates") is not False:
            self.fail("check_updates lässt sich nicht abschalten – Endpoint-Test übersprungen, um Netzwerkzugriff zu vermeiden")

        status, body = self.server.json("GET", "/api/update-check")
        self.assertEqual(status, 200)
        self.assertEqual(set(body), UPDATE_KEYS)
        self.assertIs(body["enabled"], False)
        self.assertEqual(body["current"], __version__)
        self.assertIsNone(body["latest"])
        self.assertIs(body["update_available"], False)
        # Ohne Opt-in darf gar keine Prüfung stattgefunden haben (auch keine fehlgeschlagene)
        self.assertIsNone(body["error"])
        self.assertIsNone(body["checked_at"])

    def test_cross_site_api_requests_are_rejected(self) -> None:
        status, headers, _body = self.server.request("GET", "/api/config", headers={"Sec-Fetch-Site": "cross-site"})
        self.assertEqual(status, 403)
        self.assertSecurityHeaders(headers, "403 (cross-site)")
        for site in ("same-origin", "none"):
            with self.subTest(site=site):
                status, _h, _b = self.server.request("GET", "/api/config", headers={"Sec-Fetch-Site": site})
                self.assertEqual(status, 200)


class UpdateCheckLogicTests(unittest.TestCase):
    """check_for_update() in-process with a mocked GitHub request and an isolated config file."""

    def setUp(self) -> None:
        from backend import main

        self.main = main
        tmp = tempfile.mkdtemp(prefix="tcam_update_cfg_")
        self.addCleanup(shutil.rmtree, tmp, True)
        patcher = mock.patch.object(main, "CONFIG_FILE", Path(tmp) / "config.json")
        patcher.start()
        self.addCleanup(patcher.stop)
        # Der Update-Cache ist modulglobal: ohne Zurücksetzen würde ein vorheriger Test
        # das Ergebnis liefern und z. B. eine fehlende Opt-in-Sperre verdecken.
        cache_patcher = mock.patch.dict(main._UPDATE_CACHE, {"result": None, "fetched_at": 0.0})
        cache_patcher.start()
        self.addCleanup(cache_patcher.stop)

    def _set_check_updates(self, enabled: bool) -> None:
        cfg = self.main._load_config()
        cfg["check_updates"] = enabled
        self.main._save_config(cfg)

    def _fetch_mock(self, **kwargs):
        patcher = mock.patch("backend.main._fetch_latest_release", **kwargs)
        fetch = patcher.start()
        self.addCleanup(patcher.stop)
        return fetch

    def test_parse_version(self) -> None:
        cases = {
            "v1.2.3": (1, 2, 3),
            "1.2.3": (1, 2, 3),
            "1.2": (1, 2, 0),
            "v1.0.1-beta": (1, 0, 1),
            "1.2.3+meta": (1, 2, 3),
            "v10.20.30-rc.1+build.5": (10, 20, 30),
            "": (0, 0, 0),
            "latest": (0, 0, 0),
            "v": (0, 0, 0),
        }
        for text, expected in cases.items():
            with self.subTest(text=text):
                self.assertEqual(self.main._parse_version(text), expected)
        self.assertGreater(self.main._parse_version("v1.0.10"), self.main._parse_version("v1.0.9"))

    def test_default_config_has_update_check_disabled(self) -> None:
        self.assertIs(self.main._load_config().get("check_updates"), False)

    def test_disabled_check_makes_no_network_request(self) -> None:
        self._set_check_updates(False)
        fetch = self._fetch_mock(return_value={"tag_name": "v99.0.0", "html_url": RELEASE_URL})
        res = self.main.check_for_update(force=False)
        fetch.assert_not_called()
        self.assertEqual(set(res), UPDATE_KEYS)
        self.assertIs(res["enabled"], False)
        self.assertEqual(res["current"], __version__)

    def test_forced_check_reports_newer_release(self) -> None:
        self._set_check_updates(False)  # "Jetzt prüfen" works even with the start-up check switched off
        fetch = self._fetch_mock(return_value={"tag_name": "v99.0.0", "html_url": RELEASE_URL})
        res = self.main.check_for_update(force=True)
        fetch.assert_called_once()
        self.assertEqual(set(res), UPDATE_KEYS)
        self.assertIs(res["update_available"], True)
        self.assertEqual(res["url"], RELEASE_URL)
        self.assertIn("99.0.0", res["latest"])
        self.assertEqual(res["current"], __version__)
        self.assertIsNone(res["error"])
        self.assertIsInstance(res["checked_at"], str)

    def test_same_or_older_release_is_no_update(self) -> None:
        for tag in (f"v{__version__}", __version__, "v0.9.0"):
            with self.subTest(tag=tag):
                self._fetch_mock(return_value={"tag_name": tag, "html_url": RELEASE_URL})
                res = self.main.check_for_update(force=True)
                self.assertIs(res["update_available"], False)
                self.assertIsNone(res["error"])

    def test_network_errors_are_reported_not_raised(self) -> None:
        for exc in (urllib.error.URLError("offline"), TimeoutError("timed out"), OSError("unreachable"), ValueError("bad JSON")):
            with self.subTest(exc=type(exc).__name__):
                self._fetch_mock(side_effect=exc)
                res = self.main.check_for_update(force=True)  # must not raise
                self.assertEqual(set(res), UPDATE_KEYS)
                self.assertTrue(res["error"])
                self.assertIs(res["update_available"], False)

    def test_enabled_check_result_is_cached(self) -> None:
        self._set_check_updates(True)
        fetch = self._fetch_mock(return_value={"tag_name": "v99.0.0", "html_url": RELEASE_URL})
        first = self.main.check_for_update(force=True)
        second = self.main.check_for_update(force=False)  # within 6 h -> served from memory
        self.assertEqual(fetch.call_count, 1)
        self.assertIs(second["enabled"], True)
        self.assertEqual(second["latest"], first["latest"])
        self.assertIs(second["update_available"], True)

    def test_github_response_is_validated(self) -> None:
        self._set_check_updates(True)
        fetch = self._fetch_mock(return_value={"tag_name": "9.9.9<img src=x>", "html_url": RELEASE_URL})
        res = self.main.check_for_update(force=True)
        self.assertTrue(res["error"])
        self.assertIsNone(res["latest"])
        self.assertIs(res["update_available"], False)

        fetch.return_value = {"tag_name": "v99.0.0", "html_url": "javascript:alert(1)"}
        res = self.main.check_for_update(force=True)
        self.assertIsNone(res["error"])
        self.assertEqual(res["latest"], "99.0.0")
        self.assertEqual(res["url"], self.main.RELEASES_URL)

        fetch.return_value = {"tag_name": "v99.0.0", "html_url": "https://github.com/evil/TCam/releases/tag/v99.0.0"}
        self.assertEqual(self.main.check_for_update(force=True)["url"], self.main.RELEASES_URL)

    def test_api_endpoint_with_force_returns_check_result(self) -> None:
        self._set_check_updates(False)
        fetch = self._fetch_mock(return_value={"tag_name": "v99.0.0", "html_url": RELEASE_URL})
        route = next(
            (r for r in self.main.app.routes if getattr(r, "path", "") == "/api/update-check"),
            None,
        )
        self.assertIsNotNone(route, "Route /api/update-check fehlt")
        self.assertIn("GET", route.methods)
        res = route.endpoint(force=True)  # GET /api/update-check?force=1
        if inspect.isawaitable(res):
            res = asyncio.run(res)
        fetch.assert_called_once()
        self.assertEqual(set(res), UPDATE_KEYS)
        self.assertIs(res["update_available"], True)
        self.assertEqual(res["url"], RELEASE_URL)


if __name__ == "__main__":
    unittest.main()
