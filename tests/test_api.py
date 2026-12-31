from __future__ import annotations

import json
import unittest
from types import SimpleNamespace
from unittest import mock

from tests.support import SilentLog, isolated_paths, make_config
from app import __version__
from app import api as api_module
from app.api import create_app
from app.manager import DownloadManager


class ApiTestBase(unittest.TestCase):
    token = "test-token-123"

    def setUp(self):
        self._iso_ctx = isolated_paths()
        self.tmp = self._iso_ctx.__enter__()
        self.addCleanup(self._iso_ctx.__exit__, None, None, None)
        self.cfg = make_config(self.tmp, queue_persistence=False)
        self.log = SilentLog()
        self.manager = DownloadManager(self.cfg, self.log)
        self.addCleanup(self.manager.stop)
        self.bridge = self.make_bridge()
        self.app = create_app(
            self.manager, self.cfg, self.log, bridge=self.bridge, token=self.token
        )
        self.app.testing = True
        self.client = self.app.test_client()

    def make_bridge(self):
        return None

    def login(self):
        resp = self.client.get(f"/?token={self.token}")
        self.assertEqual(resp.status_code, 302)
        return resp

    def post_json(self, path, payload):
        return self.client.post(path, data=json.dumps(payload), content_type="application/json")


class ApiAuthTests(ApiTestBase):
    def test_api_requires_session_cookie(self):
        for path in ("/api/health", "/api/state", "/api/settings", "/api/logs"):
            with self.subTest(path=path):
                resp = self.client.get(path)
                self.assertEqual(resp.status_code, 401)
                self.assertEqual(resp.get_json(), {
                    "ok": False, "msg": "Session expired. Restart the app."
                })
        resp = self.post_json("/api/add", {"url": "https://example.com/a.mp4"})
        self.assertEqual(resp.status_code, 401)
        self.assertEqual(self.manager.snapshot()["stats"]["queue"], 0)

    def test_launch_token_sets_cookie_and_unlocks_api(self):
        resp = self.login()
        self.assertEqual(resp.headers["Location"], "/")
        cookie = resp.headers.get("Set-Cookie", "")
        self.assertIn(f"udl_token={self.token}", cookie)
        self.assertIn("HttpOnly", cookie)
        self.assertIn("SameSite=Strict", cookie)

        health = self.client.get("/api/health")
        self.assertEqual(health.status_code, 200)
        self.assertEqual(health.get_json(), {"ok": True, "version": __version__})

        state = self.client.get("/api/state")
        self.assertEqual(state.status_code, 200)
        data = state.get_json()
        for key in (
            "ok", "stats", "is_paused", "status_text", "active_downloads",
            "queue", "history", "output_dir", "deps", "warnings",
        ):
            self.assertIn(key, data)
        self.assertEqual(data["deps"]["app"], __version__)
        self.assertEqual(data["output_dir"], str(self.cfg.output_path))
        self.assertIsInstance(data["warnings"], list)

    def test_wrong_token_does_not_grant_access(self):
        resp = self.client.get("/?token=wrong")
        self.assertEqual(resp.status_code, 200)
        self.assertNotIn("udl_token", resp.headers.get("Set-Cookie", ""))
        self.assertEqual(self.client.get("/api/health").status_code, 401)

    def test_token_none_disables_auth_for_tests_and_dev(self):
        app = create_app(self.manager, self.cfg, self.log, token=None)
        app.testing = True
        client = app.test_client()
        self.assertEqual(client.get("/api/health").status_code, 200)
        self.assertEqual(client.get("/api/state").status_code, 200)


class ApiStaticTests(ApiTestBase):
    def test_index_and_assets_are_served(self):
        index = self.client.get("/")
        self.assertEqual(index.status_code, 200)
        html = index.get_data(as_text=True)
        self.assertNotIn('id="versionBadge"', html)
        self.assertNotIn('id="settingsDeps"', html)
        self.assertIn('id="settingsModal"', html)
        self.assertIn("default-src 'self'", index.headers.get("Content-Security-Policy", ""))
        self.assertEqual(index.headers.get("X-Frame-Options"), "DENY")

        for asset in ("app.js", "style.css"):
            with self.subTest(asset=asset):
                resp = self.client.get("/" + asset)
                self.assertEqual(resp.status_code, 200)
                self.assertGreater(len(resp.get_data()), 100)

    def test_traversal_is_blocked(self):
        for path in ("/..%5cconfig.json", "/..%2fconfig.json", "/missing.js", "/api/unknown"):
            with self.subTest(path=path):
                self.assertEqual(self.client.get(path).status_code, 401 if path == "/api/unknown" else 404)
        self.login()
        self.assertEqual(self.client.get("/api/unknown").status_code, 404)


class ApiSettingsTests(ApiTestBase):
    def test_get_settings(self):
        self.login()
        resp = self.client.get("/api/settings")
        self.assertEqual(resp.status_code, 200)
        data = resp.get_json()
        self.assertTrue(data["ok"])
        self.assertEqual(data["settings"]["max_concurrent"], 2)
        self.assertEqual(data["settings"]["output_dir"], str(self.cfg.output_path))
        self.assertIn("deps", data)
        self.assertIn("warnings", data)

    def test_post_settings_coerces_values_and_warns(self):
        self.login()
        resp = self.post_json("/api/settings", {
            "max_concurrent": "4",
            "default_quality": "480",
            "segments_concurrent": "6",
            "prefer_h264": "false",
            "enable_adult": "true",
            "adult_confirmed": "false",
            "hotkey": "ctrl+alt",
            "queue_persistence": "no",
            "autoplay": "on",
            "keep_original_format": "1",
            "browser_for_cookies": "firefox",
            "_warnings": ["injected"],
        })
        self.assertEqual(resp.status_code, 200)
        data = resp.get_json()
        self.assertTrue(data["ok"])
        settings = data["settings"]
        self.assertEqual(settings["max_concurrent"], 4)
        self.assertEqual(settings["default_quality"], 480)
        self.assertEqual(settings["segments_concurrent"], 6)
        self.assertIsInstance(settings["max_concurrent"], int)
        self.assertIsInstance(settings["default_quality"], int)
        self.assertIs(settings["prefer_h264"], False)
        self.assertIs(settings["enable_adult"], False)
        self.assertIs(settings["adult_confirmed"], False)
        self.assertEqual(settings["hotkey"], "ctrl+alt+d")
        self.assertIs(settings["queue_persistence"], False)
        self.assertIs(settings["autoplay"], True)
        self.assertIs(settings["keep_original_format"], True)
        self.assertEqual(settings["browser_for_cookies"], "firefox")
        self.assertNotIn("_warnings", settings)
        self.assertTrue(any("hotkey needs a normal key" in w for w in data["warnings"]))
        self.assertEqual(self.cfg.max_concurrent, 4)

        saved = json.loads((self.tmp / "config.json").read_text(encoding="utf-8"))
        self.assertEqual(saved["max_concurrent"], 4)
        self.assertIs(saved["prefer_h264"], False)
        self.assertEqual(saved["hotkey"], "ctrl+alt+d")
        self.assertNotIn("_warnings", saved)

    def test_post_settings_updates_hotkey_listener(self):
        self.login()
        listener = SimpleNamespace(update=mock.Mock(), stop=mock.Mock())
        self.app.extensions["universaldl_hotkey"] = listener
        resp = self.post_json("/api/settings", {
            "enable_adult": True,
            "adult_confirmed": True,
            "hotkey": "Control + Alt + K",
            "max_concurrent": 3,
        })
        data = resp.get_json()
        self.assertTrue(data["ok"])
        self.assertIs(data["settings"]["enable_adult"], True)
        self.assertIs(data["settings"]["adult_confirmed"], True)
        self.assertEqual(data["settings"]["hotkey"], "ctrl+alt+k")
        listener.update.assert_called_once_with("ctrl+alt+k")

    def test_missing_cookie_file_warning_is_returned(self):
        self.login()
        missing = str(self.tmp / "nope.txt")
        resp = self.post_json("/api/settings", {"cookies_file": missing})
        data = resp.get_json()
        self.assertEqual(data["settings"]["cookies_file"], missing)
        self.assertTrue(any("does not exist" in w for w in data["warnings"]))


class ApiQueueTests(ApiTestBase):
    def test_add_remove_clear_and_duplicate(self):
        self.login()
        bad = self.post_json("/api/add", {"url": "hello"})
        self.assertEqual(bad.status_code, 200)
        self.assertFalse(bad.get_json()["ok"])

        first = self.post_json("/api/add", {"url": "https://youtu.be/abc123"})
        self.assertTrue(first.get_json()["ok"])
        self.assertIn("YouTube", first.get_json()["msg"])

        duplicate = self.post_json("/api/add", {"url": "https://youtu.be/abc123"})
        self.assertFalse(duplicate.get_json()["ok"])
        self.assertEqual(duplicate.get_json()["msg"], "Already waiting in the queue")

        second = self.post_json("/api/add", {"url": "https://example.com/v.mp4"})
        self.assertTrue(second.get_json()["ok"])
        queue = self.client.get("/api/state").get_json()["queue"]
        self.assertEqual(len(queue), 2)
        self.assertEqual(
            [item["platform"] for item in queue], ["youtube", "direct"]
        )

        removed = self.post_json("/api/remove-queue", {"id": queue[0]["id"]})
        self.assertTrue(removed.get_json()["ok"])
        removed_again = self.post_json("/api/remove-queue", {"id": queue[0]["id"]})
        self.assertFalse(removed_again.get_json()["ok"])

        cleared = self.post_json("/api/clear-queue", {})
        self.assertEqual(cleared.get_json(), {"ok": True, "count": 1})
        cleared_again = self.post_json("/api/clear-queue", {})
        self.assertEqual(cleared_again.get_json(), {"ok": True, "count": 0})

    def test_pause_logs_and_history_endpoints(self):
        self.login()
        paused = self.post_json("/api/toggle-pause", {})
        self.assertEqual(paused.get_json(), {"ok": True, "is_paused": True})
        resumed = self.post_json("/api/toggle-pause", {})
        self.assertEqual(resumed.get_json(), {"ok": True, "is_paused": False})

        cancel_all = self.post_json("/api/cancel-all", {})
        self.assertEqual(cancel_all.get_json(), {"ok": True, "count": 0})

        logs = self.client.get("/api/logs?since=0").get_json()
        self.assertTrue(logs["ok"])
        self.assertIsInstance(logs["entries"], list)
        next_id = logs["next"]
        after = self.client.get(f"/api/logs?since={next_id}").get_json()
        self.assertEqual(after["entries"], [])
        bad_since = self.client.get("/api/logs?since=abc").get_json()
        self.assertEqual(bad_since["next"], next_id)

        cleared = self.post_json("/api/clear-history", {})
        self.assertEqual(cleared.get_json(), {"ok": True})
        cleared_logs = self.post_json("/api/clear-logs", {})
        self.assertEqual(cleared_logs.get_json(), {"ok": True, "next": next_id})
        self.assertEqual(self.client.get("/api/logs?since=0").get_json()["entries"], [])

    def test_open_file_only_inside_output_folder(self):
        self.login()
        out = self.cfg.output_path
        out.mkdir(parents=True, exist_ok=True)
        inside = out / "video.mp4"
        inside.write_bytes(b"x")
        outside = self.tmp / "outside.mp4"
        outside.write_bytes(b"x")

        with mock.patch.object(api_module.os, "startfile", create=True) as startfile:
            denied = self.post_json("/api/open-file", {"path": str(outside)})
            self.assertFalse(denied.get_json()["ok"])
            self.assertIn("outside the download folder", denied.get_json()["msg"])

            traversal = self.post_json(
                "/api/open-file", {"path": str(out / ".." / "outside.mp4")}
            )
            self.assertFalse(traversal.get_json()["ok"])

            directory = self.post_json("/api/open-file", {"path": str(out)})
            self.assertFalse(directory.get_json()["ok"])

            allowed = self.post_json("/api/open-file", {"path": str(inside)})
            self.assertEqual(allowed.get_json(), {"ok": True})
            startfile.assert_called_once_with(str(inside))

    def test_health_endpoint(self):
        self.login()
        resp = self.client.get("/api/health")
        self.assertEqual(resp.get_json(), {"ok": True, "version": __version__})


class ApiBridgeTests(ApiTestBase):
    def make_bridge(self):
        return SimpleNamespace(
            pick_folder=lambda initial: "D:/picked/folder",
            pick_file=lambda initial: "",
            calls=[],
        )

    def test_browse_folder_and_file_use_bridge(self):
        self.login()
        folder = self.post_json("/api/browse-folder", {"initial": "C:/start"})
        self.assertEqual(folder.get_json(), {"ok": True, "path": "D:/picked/folder"})
        cancelled = self.post_json("/api/browse-file", {"initial": ""})
        self.assertEqual(cancelled.get_json(), {"ok": False, "msg": "Cancelled"})

        self.bridge.pick_file = lambda initial: "C:/cookies.txt"
        picked = self.post_json("/api/browse-file", {"initial": ""})
        self.assertEqual(picked.get_json(), {"ok": True, "path": "C:/cookies.txt"})

        def boom(initial):
            raise RuntimeError("dialog failed")

        self.bridge.pick_folder = boom
        failed = self.post_json("/api/browse-folder", {})
        self.assertEqual(failed.get_json(), {"ok": False, "msg": "dialog failed"})


class ApiNoBridgeTests(ApiTestBase):
    def test_browse_without_bridge_is_rejected(self):
        self.login()
        for path in ("/api/browse-folder", "/api/browse-file"):
            with self.subTest(path=path):
                resp = self.post_json(path, {})
                data = resp.get_json()
                self.assertFalse(data["ok"])
                self.assertIn("desktop window", data["msg"])


if __name__ == "__main__":
    unittest.main()
