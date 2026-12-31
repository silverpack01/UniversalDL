from __future__ import annotations

import json
import threading
import time
import unittest
from types import SimpleNamespace
from unittest import mock

from tests.support import SilentLog, isolated_paths, make_config, manager_ctx  # noqa: F401
from app import manager as manager_module
from app.downloader import Outcome
from app.manager import DownloadManager


class ManagerAddTests(unittest.TestCase):
    def test_add_validates_and_deduplicates(self):
        with isolated_paths() as tmp:
            with manager_ctx(tmp) as (manager, cfg, log):
                ok, message = manager.add(
                    "Check this out: https://www.youtube.com/watch?v=abc123."
                )
                self.assertTrue(ok)
                self.assertIn("YouTube", message)
                self.assertEqual(
                    manager.snapshot()["queue"][0]["url"],
                    "https://www.youtube.com/watch?v=abc123",
                )

                ok, message = manager.add("https://www.youtube.com/watch?v=abc123")
                self.assertFalse(ok)
                self.assertEqual(message, "Already waiting in the queue")

                ok, message = manager.add("hello")
                self.assertFalse(ok)
                self.assertEqual(message, "That does not look like a valid link")

                # The pending queue is persisted next to the temp data files.
                saved = json.loads(
                    cfg.queue_backup_path.read_text(encoding="utf-8")
                )
                self.assertEqual(
                    [item["url"] for item in saved],
                    ["https://www.youtube.com/watch?v=abc123"],
                )
                self.assertTrue(any("Queued [YouTube]" in m for m in log.messages()))

    def test_add_respects_adult_gate(self):
        with isolated_paths() as tmp:
            with manager_ctx(tmp) as (manager, cfg, log):
                url = "https://www.pornhub.com/view_video.php?viewkey=abc"
                ok, message = manager.add(url)
                self.assertFalse(ok)
                self.assertIn("Adult sources are disabled", message)
                self.assertEqual(manager.snapshot()["stats"]["queue"], 0)

                cfg.enable_adult = True
                cfg.adult_confirmed = False
                ok, _message = manager.add(url)
                self.assertFalse(ok)

                cfg.adult_confirmed = True
                ok, message = manager.add(url)
                self.assertTrue(ok)
                self.assertIn("PornHub", message)

    def test_remove_pending_and_clear_queue(self):
        with isolated_paths() as tmp:
            with manager_ctx(tmp) as (manager, cfg, log):
                manager.add("https://example.com/one.mp4")
                manager.add("https://example.com/two.mp4")
                first_id = manager.snapshot()["queue"][0]["id"]
                self.assertTrue(manager.remove_pending(first_id))
                self.assertFalse(manager.remove_pending(first_id))
                queue = manager.snapshot()["queue"]
                self.assertEqual(
                    [item["url"] for item in queue],
                    ["https://example.com/two.mp4"],
                )
                self.assertEqual(manager.clear_queue(), 1)
                self.assertEqual(manager.clear_queue(), 0)
                saved = json.loads(
                    cfg.queue_backup_path.read_text(encoding="utf-8")
                )
                self.assertEqual(saved, [])

    def test_snapshot_and_pause_toggle(self):
        with isolated_paths() as tmp:
            with manager_ctx(tmp) as (manager, cfg, log):
                snap = manager.snapshot()
                self.assertTrue(snap["ok"])
                self.assertEqual(
                    snap["stats"], {"queue": 0, "active": 0, "done": 0, "errors": 0}
                )
                self.assertFalse(snap["is_paused"])
                self.assertEqual(snap["status_text"], "Ready")
                self.assertEqual(snap["output_dir"], str(cfg.output_path))
                self.assertTrue(manager.toggle_pause())
                self.assertTrue(manager.snapshot()["is_paused"])
                self.assertEqual(manager.snapshot()["status_text"], "Paused")
                self.assertFalse(manager.toggle_pause())

    def test_engine_info_keys(self):
        with isolated_paths() as tmp:
            with manager_ctx(tmp) as (manager, cfg, log):
                info = manager.engine_info()
                for key in (
                    "app", "yt_dlp", "ffmpeg", "ffmpeg_version", "ffprobe",
                    "impersonate", "js_runtimes", "browser",
                ):
                    self.assertIn(key, info)


class ManagerStopTests(unittest.TestCase):
    def test_stop_is_idempotent_and_logs_once(self):
        with isolated_paths() as tmp:
            cfg = make_config(tmp)
            log = SilentLog()
            manager = DownloadManager(cfg, log)
            manager.start()
            self.assertEqual(len(manager._threads), manager.MAX_THREADS)
            self.assertTrue(all(t.is_alive() for t in manager._threads))

            manager.stop()
            self.assertTrue(all(not t.is_alive() for t in manager._threads))
            self.assertEqual(manager._threads, [])

            manager.stop()
            manager.stop()
            self.assertEqual(
                log.messages().count("Download manager stopped"), 1
            )
            self.assertEqual(
                [m for m in log.messages() if "manager started" in m], 
                ["Download manager started with 8 workers"],
            )

            ok, message = manager.add("https://example.com/late.mp4")
            self.assertFalse(ok)
            self.assertIn("closing", message)

            # A stopped manager cannot be restarted accidentally.
            manager.start()
            self.assertEqual(manager._threads, [])

    def test_stop_before_start_saves_state_and_blocks_adds(self):
        with isolated_paths() as tmp:
            cfg = make_config(tmp)
            log = SilentLog()
            manager = DownloadManager(cfg, log)
            manager.stop()
            self.assertTrue(cfg.queue_backup_path.exists())
            self.assertTrue(
                (tmp / "history.json").exists()
            )
            self.assertEqual(
                log.messages().count("Download manager stopped"), 1
            )
            ok, _message = manager.add("https://example.com/video.mp4")
            self.assertFalse(ok)

    def test_stop_uses_one_shared_join_deadline(self):
        with isolated_paths() as tmp:
            cfg = make_config(tmp)
            log = SilentLog()
            manager = DownloadManager(cfg, log)

            class FakeThread:
                def __init__(self, name):
                    self.name = name
                    self.timeouts = []

                def join(self, timeout=None):
                    self.timeouts.append(timeout)

            threads = [FakeThread("a"), FakeThread("b"), FakeThread("c")]
            # stop() clears manager._threads in place, so hand it a copy.
            manager._threads = list(threads)

            # Each monotonic() call advances two seconds.  With a single
            # 3-second deadline only the first join gets a positive timeout.
            ticks = iter([0.0, 2.0, 4.0, 6.0])
            fake_time = SimpleNamespace(monotonic=lambda: next(ticks))
            with mock.patch.object(manager_module, "time", fake_time):
                manager.stop()

            self.assertEqual(len(threads[0].timeouts), 1)
            self.assertAlmostEqual(threads[0].timeouts[0], 1.0)
            self.assertEqual(threads[1].timeouts, [])
            self.assertEqual(threads[2].timeouts, [])

    def test_stop_cancels_active_download_without_waiting(self):
        with isolated_paths() as tmp:
            cfg = make_config(tmp)
            log = SilentLog()
            manager = DownloadManager(cfg, log)
            started = threading.Event()

            def fake_download(url, platform, cancel_event=None, progress_cb=None, status_cb=None):
                started.set()
                cancelled = cancel_event.wait(5.0)
                return Outcome(ok=False, error="Cancelled" if cancelled else "Timed out")

            with mock.patch.object(manager.engine, "download", side_effect=fake_download):
                manager.start()
                ok, _msg = manager.add("https://example.com/live.mp4")
                self.assertTrue(ok)
                self.assertTrue(started.wait(3.0))

                before = time.monotonic()
                manager.stop()
                elapsed = time.monotonic() - before

            self.assertLess(elapsed, 2.5)
            snapshot = manager.snapshot()
            self.assertEqual(snapshot["stats"]["active"], 0)
            self.assertEqual(len(snapshot["history"]), 1)
            self.assertTrue(snapshot["history"][0]["cancelled"])
            self.assertEqual(snapshot["history"][0]["error"], "")
            self.assertTrue((tmp / "history.json").exists())
            self.assertIn("Cancelled: example.com/live.mp4", log.messages())


if __name__ == "__main__":
    unittest.main()
