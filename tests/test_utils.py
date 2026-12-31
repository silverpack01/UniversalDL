from __future__ import annotations

import io
import tempfile
import unittest
from contextlib import redirect_stdout
from pathlib import Path
from unittest import mock

from tests.support import SilentLog
from app import logbus as logbus_module
from app.logbus import LogBus
from app.utils import (
    human_bytes,
    human_eta,
    human_speed,
    move_file,
    sanitize_filename,
    unique_path,
)


class HumanFormatTests(unittest.TestCase):
    def test_human_bytes(self):
        self.assertEqual(human_bytes(None), "")
        self.assertEqual(human_bytes(0), "")
        self.assertEqual(human_bytes(-5), "")
        self.assertEqual(human_bytes(512), "512 B")
        self.assertEqual(human_bytes(1024), "1.0 KB")
        self.assertEqual(human_bytes(1536), "1.5 KB")
        self.assertEqual(human_bytes(1024 * 1024), "1.0 MB")
        self.assertEqual(human_bytes(1024 ** 3), "1.0 GB")

    def test_human_speed(self):
        self.assertEqual(human_speed(None), "")
        self.assertEqual(human_speed(0), "")
        self.assertEqual(human_speed(2048), "2.0 KB/s")
        self.assertEqual(human_speed(512), "512 B/s")

    def test_human_eta(self):
        self.assertEqual(human_eta(None), "")
        self.assertEqual(human_eta(0), "")
        self.assertEqual(human_eta(-1), "")
        self.assertEqual(human_eta(10 ** 7), "")
        self.assertEqual(human_eta(5), "5s")
        self.assertEqual(human_eta(65), "1m 05s")
        self.assertEqual(human_eta(3660), "1h 01m")


class FilenameTests(unittest.TestCase):
    def test_sanitize_filename(self):
        self.assertEqual(sanitize_filename(""), "video")
        self.assertEqual(sanitize_filename("   "), "video")
        self.assertEqual(sanitize_filename('a<b>c:d"e/f\\g|h?i*j'), "a_b_c_d_e_f_g_h_i_j")
        self.assertEqual(sanitize_filename("  hello\n\tworld  "), "hello__world")
        self.assertEqual(sanitize_filename("title. . "), "title")
        self.assertEqual(sanitize_filename("CON"), "_CON")
        self.assertEqual(sanitize_filename("con.txt"), "_con.txt")
        self.assertEqual(sanitize_filename("x" * 200, max_len=20), "x" * 20)
        self.assertLessEqual(len(sanitize_filename("a " * 100, max_len=25)), 25)

    def test_unique_path(self):
        with tempfile.TemporaryDirectory(prefix="udl_utils_test_") as tmp:
            directory = Path(tmp)
            first = unique_path(directory, "My: Video", ".mp4")
            self.assertEqual(first.name, "My_ Video.mp4")
            first.write_bytes(b"a")
            second = unique_path(directory, "My: Video", ".mp4")
            self.assertEqual(second.name, "My_ Video (2).mp4")
            second.write_bytes(b"b")
            third = unique_path(directory, "My: Video", "mp4")
            self.assertEqual(third.name, "My_ Video (3).mp4")

    def test_move_file(self):
        with tempfile.TemporaryDirectory(prefix="udl_utils_test_") as tmp:
            root = Path(tmp)
            src = root / "a.bin"
            dst = root / "b.bin"
            src.write_bytes(b"payload")
            move_file(src, dst)
            self.assertFalse(src.exists())
            self.assertEqual(dst.read_bytes(), b"payload")

            src2 = root / "c.bin"
            src2.write_bytes(b"next")
            dst.write_bytes(b"old")
            move_file(str(src2), str(dst))
            self.assertEqual(dst.read_bytes(), b"next")


class LogBusTests(unittest.TestCase):
    def test_entries_levels_since_and_clear(self):
        buf = io.StringIO()
        with redirect_stdout(buf):
            log = LogBus(None, maxlen=4)
            log.info("one")
            log.warn("two")
            log.error("three")
            log.debug("four")
            log.info("five")
            log.info("")
            log.info("line\rwith\rbreaks")

            # Six messages were logged (one empty message was dropped); the
            # deque keeps the last four: ids 3, 4, 5 and 6.
            entries = log.since(0)["entries"]
            self.assertEqual([e["i"] for e in entries], [3, 4, 5, 6])
            self.assertEqual(entries[0]["level"], "ERROR")
            self.assertEqual(entries[0]["msg"], "three")
            self.assertEqual(entries[1]["level"], "DEBUG")
            self.assertEqual(entries[3]["msg"], "line with breaks")
            self.assertEqual(
                [e["msg"] for e in log.since(4)["entries"]],
                ["five", "line with breaks"],
            )
            self.assertEqual(
                [e["msg"] for e in log.since(5)["entries"]],
                ["line with breaks"],
            )
            self.assertEqual(log.since(99), {"entries": [], "next": 6})
            self.assertEqual(log.clear(), 6)
            self.assertEqual(log.since(0), {"entries": [], "next": 6})
            log.info("after clear")
            self.assertEqual(log.since(0)["entries"][0]["i"], 7)
        self.assertIn("[INFO] one", buf.getvalue())

    def test_file_write_and_rotation(self):
        with tempfile.TemporaryDirectory(prefix="udl_log_test_") as tmp:
            path = Path(tmp) / "app.log"
            buf = io.StringIO()
            with mock.patch.object(logbus_module, "MAX_BYTES", 10):
                with redirect_stdout(buf):
                    log = LogBus(path)
                    log.info("first line")
                    self.assertTrue(path.exists())
                    self.assertIn("first line", path.read_text(encoding="utf-8"))
                    log.warn("second")
                    old = path.with_suffix(path.suffix + ".old")
                    self.assertTrue(old.exists())
                    self.assertIn("first line", old.read_text(encoding="utf-8"))
                    self.assertIn("second", path.read_text(encoding="utf-8"))
                    self.assertNotIn("first line", path.read_text(encoding="utf-8"))

    def test_silent_log_helper(self):
        log = SilentLog()
        log.info("hello")
        log.warn("careful")
        self.assertEqual(log.messages(), ["hello", "careful"])
        self.assertEqual(log.messages("WARN"), ["careful"])


if __name__ == "__main__":
    unittest.main()
