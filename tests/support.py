"""Shared helpers for the test-suite.

Every helper that touches persistent state points it at a temporary folder so
the real config.json, history.json, queue_backup.json and log are never changed.
"""

from __future__ import annotations

import shutil
import subprocess
import sys
import tempfile
import unittest
from contextlib import contextmanager
from datetime import datetime
from pathlib import Path
from unittest import mock

ROOT = Path(__file__).resolve().parents[1]
if str(ROOT) not in sys.path:
    sys.path.insert(0, str(ROOT))

from app import config as config_module  # noqa: E402
from app import manager as manager_module  # noqa: E402
from app.config import Config  # noqa: E402
from app.ffmpeg_utils import find_ffmpeg  # noqa: E402
from app.logbus import LogBus  # noqa: E402


class SilentLog(LogBus):
    """LogBus without stdout/file output; keeps entries in memory for asserts."""

    def log(self, level: str, msg: str) -> dict:
        msg = str(msg).replace("\r", " ").strip()
        if not msg:
            return {}
        now = datetime.now()
        with self._lock:
            self._seq += 1
            entry = {
                "i": self._seq,
                "time": now.strftime("%H:%M:%S"),
                "level": level,
                "msg": msg,
            }
            self._entries.append(entry)
        return entry

    def messages(self, level: str | None = None) -> list[str]:
        entries = self.since(0)["entries"]
        if level is None:
            return [entry["msg"] for entry in entries]
        return [entry["msg"] for entry in entries if entry["level"] == level]


@contextmanager
def isolated_paths():
    """Redirect all on-disk user data to a throw-away directory."""
    tmp = Path(tempfile.mkdtemp(prefix="udl_test_"))
    history = tmp / "history.json"
    patches = [
        mock.patch.object(config_module, "DATA_DIR", tmp),
        mock.patch.object(config_module, "CONFIG_PATH", tmp / "config.json"),
        mock.patch.object(config_module, "HISTORY_PATH", history),
        mock.patch.object(config_module, "LOG_PATH", tmp / "universaldl.log"),
        mock.patch.object(manager_module, "HISTORY_PATH", history),
    ]
    for patcher in patches:
        patcher.start()
    try:
        yield tmp
    finally:
        for patcher in reversed(patches):
            patcher.stop()
        shutil.rmtree(tmp, ignore_errors=True)


def make_config(tmp: Path, **overrides) -> Config:
    data = {
        "output_dir": str(tmp / "out"),
        "default_quality": 720,
        "browser_for_cookies": "",
        "queue_persistence": True,
    }
    data.update(overrides)
    return Config.from_dict(data)


@contextmanager
def manager_ctx(tmp: Path, **overrides):
    """A real DownloadManager using the throw-away paths; stopped on exit."""
    cfg = make_config(tmp, **overrides)
    log = SilentLog()
    manager = manager_module.DownloadManager(cfg, log)
    try:
        yield manager, cfg, log
    finally:
        manager.stop()


def make_ts_fixture(destination: Path, duration: int = 1) -> Path:
    """Create a tiny MPEG-TS file with video+audio using the bundled ffmpeg."""
    ffmpeg = find_ffmpeg()
    if not ffmpeg:
        raise unittest.SkipTest("ffmpeg is not available")
    destination = Path(destination)
    destination.parent.mkdir(parents=True, exist_ok=True)
    cmd = [
        ffmpeg, "-y", "-v", "error",
        "-f", "lavfi", "-i", f"testsrc=duration={duration}:size=160x120:rate=10",
        "-f", "lavfi", "-i", f"sine=frequency=440:duration={duration}",
        "-c:v", "mpeg4", "-q:v", "5",
        "-c:a", "aac", "-b:a", "64k",
        "-shortest", "-f", "mpegts", str(destination),
    ]
    proc = subprocess.run(
        cmd,
        stdin=subprocess.DEVNULL,
        stdout=subprocess.PIPE,
        stderr=subprocess.PIPE,
        timeout=90,
    )
    if proc.returncode != 0:
        raise unittest.SkipTest(
            "ffmpeg could not generate test media: "
            + proc.stderr.decode("utf-8", "replace")[:200]
        )
    return destination
