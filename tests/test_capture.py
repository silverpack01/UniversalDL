from __future__ import annotations

import unittest
from types import SimpleNamespace
from unittest import mock

from tests.support import SilentLog
from app import capture


class NormalizeUrlTests(unittest.TestCase):
    def test_accepts_web_urls(self):
        self.assertEqual(
            capture._normalize_url("https://www.youtube.com/watch?v=abc"),
            "https://www.youtube.com/watch?v=abc",
        )
        self.assertEqual(
            capture._normalize_url("http://example.com/a.mp4"),
            "http://example.com/a.mp4",
        )

    def test_rejects_internal_and_malformed_urls(self):
        for value in (
            "",
            "   ",
            "chrome://settings",
            "edge://flags",
            "about:blank",
            "brave://rewards",
            " viv",
            "https://example.com/has space",
            "javascript:alert(1)",
            "not a url",
        ):
            with self.subTest(value=value):
                self.assertIsNone(capture._normalize_url(value))


class BrowserTitleTests(unittest.TestCase):
    def test_detects_common_browsers(self):
        for title in (
            "Video - Mozilla Firefox",
            "YouTube - Google Chrome",
            "Instagram • Microsoft Edge",
            "Brave",
            "Vivaldi",
        ):
            with self.subTest(title=title):
                self.assertTrue(capture._is_browser_title(title))
        for title in ("", "Notepad", "UniversalDL 2.1.1", "File Explorer"):
            with self.subTest(title=title):
                self.assertFalse(capture._is_browser_title(title))


class CaptureAndQueueTests(unittest.TestCase):
    def setUp(self):
        self.log = SilentLog()
        self.manager = SimpleNamespace()
        self.manager.statuses = []
        self.manager.added = []
        self.manager.set_status = self.manager.statuses.append

    def test_successful_capture_adds_url(self):
        def fake_add(url):
            self.manager.added.append(url)
            return True, "Added to queue (YouTube)"

        self.manager.add = fake_add
        with mock.patch.object(
            capture,
            "capture_browser_url",
            return_value=("https://youtu.be/abc", "URL captured from the browser"),
        ):
            capture.capture_and_queue(self.manager, self.log)

        self.assertEqual(self.manager.added, ["https://youtu.be/abc"])
        self.assertEqual(self.manager.statuses, ["Added to queue (YouTube)"])
        self.assertTrue(any("Hotkey: URL captured" in m for m in self.log.messages("INFO")))

    def test_duplicate_capture_reports_reason(self):
        self.manager.add = lambda url: (False, "Already waiting in the queue")
        with mock.patch.object(
            capture, "capture_browser_url", return_value=("https://youtu.be/abc", "ok")
        ):
            capture.capture_and_queue(self.manager, self.log)

        self.assertEqual(self.manager.statuses, ["Already waiting in the queue"])
        self.assertTrue(
            any("Already waiting in the queue" in m for m in self.log.messages("WARN"))
        )

    def test_failed_capture_sets_status_and_warns(self):
        def fail_add(_url):
            raise AssertionError("add should not be called without a URL")

        self.manager.add = fail_add
        with mock.patch.object(
            capture,
            "capture_browser_url",
            return_value=(None, "Could not read the address bar."),
        ):
            capture.capture_and_queue(self.manager, self.log)

        self.assertEqual(self.manager.statuses, ["Could not read the address bar."])
        self.assertIn("Could not read the address bar.", self.log.messages("WARN"))


class CaptureBrowserUrlFallbackTests(unittest.TestCase):
    def setUp(self):
        self.log = SilentLog()

    def test_clipboard_fallback_without_keyboard(self):
        clip = SimpleNamespace(paste=lambda: "https://example.com/video.mp4")
        with mock.patch.object(capture, "find_browser_hwnd", return_value=None), \
             mock.patch.object(capture, "keyboard", None), \
             mock.patch.object(capture, "pyperclip", clip):
            url, message = capture.capture_browser_url(self.log)
        self.assertEqual(url, "https://example.com/video.mp4")
        self.assertIn("clipboard", message.lower())

    def test_no_url_at_all(self):
        clip = SimpleNamespace(paste=lambda: "some random text")
        with mock.patch.object(capture, "find_browser_hwnd", return_value=None), \
             mock.patch.object(capture, "keyboard", SimpleNamespace()), \
             mock.patch.object(capture, "pyperclip", clip):
            url, message = capture.capture_browser_url(self.log)
        self.assertIsNone(url)
        self.assertIn("Could not read the address bar", message)

    def test_uia_branch_used_when_automation_missing(self):
        with mock.patch.object(capture, "find_browser_hwnd", return_value=1234), \
             mock.patch.object(capture, "_uia_read_url", return_value="https://example.com/x") as uia, \
             mock.patch.object(capture, "keyboard", None), \
             mock.patch.object(capture, "pyperclip", None):
            url, message = capture.capture_browser_url(self.log)
        self.assertEqual(url, "https://example.com/x")
        uia.assert_called_once_with(1234)
        self.assertIn("address bar", message)


if __name__ == "__main__":
    unittest.main()
