from __future__ import annotations

import subprocess
import tempfile
import threading
import unittest
from pathlib import Path
from unittest import mock

from tests.support import ROOT, make_ts_fixture  # noqa: F401
from app import ffmpeg_utils
from app.ffmpeg_utils import (
    _convert,
    decode_check,
    ensure_mp4,
    ffmpeg_version,
    find_ffmpeg,
    parse_ratelimit,
    probe,
)


class ParseRatelimitTests(unittest.TestCase):
    def test_suffixes_and_case(self):
        self.assertIsNone(parse_ratelimit(None))
        self.assertIsNone(parse_ratelimit(""))
        self.assertIsNone(parse_ratelimit("   "))
        self.assertIsNone(parse_ratelimit("abc"))
        self.assertIsNone(parse_ratelimit("0"))
        self.assertIsNone(parse_ratelimit("-5K"))
        self.assertEqual(parse_ratelimit("500"), 500)
        self.assertEqual(parse_ratelimit("500K"), 500 * 1024)
        self.assertEqual(parse_ratelimit("5m"), 5 * 1024 * 1024)
        self.assertEqual(parse_ratelimit("1G"), 1024 * 1024 * 1024)
        self.assertEqual(parse_ratelimit("1.5M"), 1572864)
        self.assertEqual(parse_ratelimit("2M/s"), 2 * 1024 * 1024)
        self.assertEqual(parse_ratelimit("750KB/s"), 750 * 1024)


class FfmpegToolTests(unittest.TestCase):
    def setUp(self):
        self._tmp = tempfile.TemporaryDirectory(prefix="udl_ff_test_")
        self.tmp = Path(self._tmp.name)
        self.addCleanup(self._tmp.cleanup)
        self.ffmpeg = find_ffmpeg()

    def test_find_ffmpeg_and_version(self):
        if not self.ffmpeg:
            self.skipTest("ffmpeg is not available")
        self.assertTrue(Path(self.ffmpeg).exists())
        self.assertTrue(ffmpeg_version(self.ffmpeg))
        self.assertEqual(ffmpeg_version(None), "")

    def test_missing_and_tiny_files(self):
        missing = self.tmp / "missing.mp4"
        self.assertEqual(
            ensure_mp4(self.ffmpeg, missing),
            (False, missing, "Downloaded file is missing or empty"),
        )
        tiny = self.tmp / "tiny.mp4"
        tiny.write_bytes(b"x" * 10)
        self.assertEqual(
            ensure_mp4(self.ffmpeg, tiny),
            (False, tiny, "Downloaded file is missing or empty"),
        )

    def test_no_ffmpeg_cannot_verify(self):
        fake = self.tmp / "file.mp4"
        fake.write_bytes(b"x" * 2048)
        ok, path, message = ensure_mp4(None, fake)
        self.assertFalse(ok)
        self.assertEqual(path, fake)
        self.assertIn("ffmpeg is not available", message)

    def test_ts_is_remuxed_to_verified_mp4(self):
        if not self.ffmpeg:
            self.skipTest("ffmpeg is not available")
        src = make_ts_fixture(self.tmp / "clip.ts")
        work = self.tmp / "work"
        statuses = []
        ok, final, message = ensure_mp4(
            self.ffmpeg, src, on_status=statuses.append, temp_dir=work
        )
        self.assertTrue(ok, message)
        self.assertEqual(message, "")
        self.assertEqual(final, src.with_suffix(".mp4"))
        self.assertEqual(final.suffix, ".mp4")
        self.assertTrue(final.exists())
        self.assertFalse(src.exists())
        info = probe(self.ffmpeg, final)
        self.assertTrue(info["ok"])
        self.assertTrue(info["video"])
        self.assertTrue(info["audio"])
        # ffmpeg reports the MP4 family as "mov,mp4,m4a,..." (probe keeps the
        # short name "mov").
        self.assertIn(info["container"].lower(), ("mov", "mp4"))
        self.assertGreater(info["duration"], 0.5)
        self.assertTrue(decode_check(self.ffmpeg, final))
        self.assertTrue(statuses)
        self.assertEqual(list(work.glob("*")), [])

    def test_keep_original_keeps_ts(self):
        if not self.ffmpeg:
            self.skipTest("ffmpeg is not available")
        src = make_ts_fixture(self.tmp / "keep.ts")
        ok, final, message = ensure_mp4(
            self.ffmpeg, src, keep_original=True, temp_dir=self.tmp / "work"
        )
        self.assertTrue(ok, message)
        self.assertEqual(final, src.with_suffix(".mp4"))
        self.assertTrue(final.exists())
        self.assertTrue(src.exists())

    def test_existing_valid_mp4_is_returned_as_is(self):
        if not self.ffmpeg:
            self.skipTest("ffmpeg is not available")
        ts = make_ts_fixture(self.tmp / "plain.ts")
        ok, mp4, message = ensure_mp4(
            self.ffmpeg, ts, keep_original=True, temp_dir=self.tmp / "work"
        )
        self.assertTrue(ok, message)
        again, path, message = ensure_mp4(
            self.ffmpeg, mp4, temp_dir=self.tmp / "work"
        )
        self.assertTrue(again, message)
        self.assertEqual(path, mp4)
        self.assertEqual(message, "")

    def test_pre_cancelled_conversion(self):
        if not self.ffmpeg:
            self.skipTest("ffmpeg is not available")
        src = make_ts_fixture(self.tmp / "cancelled.ts")
        event = threading.Event()
        event.set()
        work = self.tmp / "work"
        ok, path, message = ensure_mp4(
            self.ffmpeg, src, cancel_event=event, temp_dir=work
        )
        self.assertFalse(ok)
        self.assertEqual(path, src)
        self.assertEqual(message, "Cancelled")
        self.assertTrue(src.exists())
        self.assertFalse(src.with_suffix(".mp4").exists())
        self.assertEqual(list(work.glob("*")), [])

    def test_cancel_during_conversion_cleans_temp_file(self):
        if not self.ffmpeg:
            self.skipTest("ffmpeg is not available")
        src = make_ts_fixture(self.tmp / "midcancel.ts")
        event = threading.Event()
        work = self.tmp / "work"

        def fake_convert(ffmpeg, source, tmp, audio_fallback, cancel_event=None, timeout=3600.0):
            tmp.write_bytes(b"partial output")
            cancel_event.set()
            return False

        with mock.patch.object(ffmpeg_utils, "_convert", side_effect=fake_convert) as patched:
            ok, path, message = ensure_mp4(
                self.ffmpeg, src, cancel_event=event, temp_dir=work
            )
        self.assertFalse(ok)
        self.assertEqual(path, src)
        self.assertEqual(message, "Cancelled")
        self.assertEqual(patched.call_count, 1)
        self.assertTrue(src.exists())
        self.assertFalse(src.with_suffix(".mp4").exists())
        self.assertEqual(list(work.glob("*")), [])


class ConvertCancelTests(unittest.TestCase):
    def setUp(self):
        self._tmp = tempfile.TemporaryDirectory(prefix="udl_convert_test_")
        self.tmp = Path(self._tmp.name)
        self.addCleanup(self._tmp.cleanup)

    def test_convert_kills_process_when_cancel_event_is_set(self):
        event = threading.Event()
        tmp = self.tmp / "out.mp4"

        class FakeProc:
            def __init__(self):
                self.killed = False
                self.returncode = -9

            def communicate(self, timeout=None):
                event.set()
                raise subprocess.TimeoutExpired(["ffmpeg"], timeout)

            def kill(self):
                self.killed = True

        proc = FakeProc()
        with mock.patch.object(ffmpeg_utils.subprocess, "Popen", return_value=proc) as popen:
            result = _convert("ffmpeg", self.tmp / "in.ts", tmp, False, cancel_event=event)

        self.assertFalse(result)
        self.assertTrue(proc.killed)
        cmd = popen.call_args.args[0]
        self.assertEqual(cmd[0], "ffmpeg")
        self.assertIn("-c", cmd)
        self.assertEqual(cmd[-1], str(tmp))

    def test_convert_audio_fallback_command(self):
        tmp = self.tmp / "out.mp4"

        class DoneProc:
            returncode = 0

            def communicate(self, timeout=None):
                tmp.write_bytes(b"x" * 2048)
                return (b"", b"")

        with mock.patch.object(ffmpeg_utils.subprocess, "Popen", return_value=DoneProc()) as popen:
            result = _convert("ffmpeg", self.tmp / "in.ts", tmp, True)
        self.assertTrue(result)
        cmd = popen.call_args.args[0]
        joined = " ".join(cmd)
        self.assertIn("-c:v copy", joined)
        self.assertIn("-c:a aac", joined)
        self.assertNotIn("-c copy", joined)

    def test_convert_returns_false_when_popen_fails(self):
        with mock.patch.object(
            ffmpeg_utils.subprocess, "Popen", side_effect=OSError("missing")
        ):
            self.assertFalse(_convert("nope", self.tmp / "in.ts", self.tmp / "out.mp4", False))

    def test_convert_timeout_kills_process(self):
        tmp = self.tmp / "out.mp4"

        class SlowProc:
            def __init__(self):
                self.killed = False
                self.returncode = -9

            def communicate(self, timeout=None):
                if self.killed:
                    return (b"", b"")
                raise subprocess.TimeoutExpired(["ffmpeg"], timeout)

            def kill(self):
                self.killed = True

        proc = SlowProc()
        with mock.patch.object(ffmpeg_utils.subprocess, "Popen", return_value=proc):
            result = _convert("ffmpeg", self.tmp / "in.ts", tmp, False, timeout=0.01)
        self.assertFalse(result)
        self.assertTrue(proc.killed)


if __name__ == "__main__":
    unittest.main()
