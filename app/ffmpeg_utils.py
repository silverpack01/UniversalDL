"""Locating and talking to ffmpeg: probing, verifying and converting to MP4.

The whole point of this module is that a downloaded file must actually play.
HLS streams often arrive as MPEG-TS (.ts) or fragmented MP4, which the Windows
built-in players refuse to open.  We always finish by remuxing to a normal MP4
(stream copy, no quality loss) and by verifying that the file decodes.
"""

from __future__ import annotations

import os
import re
import shutil
import subprocess
import tempfile
import threading
import time
from pathlib import Path

from .config import BASE_DIR, RESOURCE_DIR
from .utils import move_file

_CREATE_NO_WINDOW = 0x08000000 if os.name == "nt" else 0


def _run(cmd: list[str], timeout: int = 60) -> subprocess.CompletedProcess:
    return subprocess.run(
        cmd,
        stdin=subprocess.DEVNULL,
        stdout=subprocess.PIPE,
        stderr=subprocess.PIPE,
        timeout=timeout,
        creationflags=_CREATE_NO_WINDOW,
    )


def find_ffmpeg() -> str | None:
    env = os.environ.get("UNIVERSALDL_FFMPEG")
    if env and Path(env).exists():
        return env
    for local in (
        RESOURCE_DIR / "ffmpeg" / "bin" / "ffmpeg.exe",
        BASE_DIR / "ffmpeg" / "bin" / "ffmpeg.exe",
        BASE_DIR / "ffmpeg.exe",
    ):
        if local.exists():
            return str(local)
    found = shutil.which("ffmpeg") or shutil.which("ffmpeg.exe")
    if found:
        return found
    for candidate in (
        Path("C:/ffmpeg/bin/ffmpeg.exe"),
        Path("C:/Program Files/ffmpeg/bin/ffmpeg.exe"),
    ):
        if candidate.exists():
            return str(candidate)
    return None


def find_ffprobe(ffmpeg_path: str | None = None) -> str | None:
    if ffmpeg_path:
        local = Path(ffmpeg_path).with_name("ffprobe.exe")
        if local.exists():
            return str(local)
    for candidate in (
        RESOURCE_DIR / "ffmpeg" / "bin" / "ffprobe.exe",
        BASE_DIR / "ffmpeg" / "bin" / "ffprobe.exe",
        BASE_DIR / "ffprobe.exe",
    ):
        if candidate.exists():
            return str(candidate)
    return shutil.which("ffprobe") or shutil.which("ffprobe.exe")


def parse_ratelimit(value: str | None) -> int | None:
    """'5M' -> 5242880, '500K' -> 512000, '' -> None."""
    if not value:
        return None
    text = str(value).strip().upper().replace("B/S", "").replace("/S", "")
    if not text:
        return None
    multiplier = 1
    if text.endswith("M"):
        multiplier = 1024 * 1024
        text = text[:-1]
    elif text.endswith("K"):
        multiplier = 1024
        text = text[:-1]
    elif text.endswith("G"):
        multiplier = 1024 * 1024 * 1024
        text = text[:-1]
    try:
        rate = int(float(text) * multiplier)
    except Exception:
        return None
    return rate if rate > 0 else None


def probe(ffmpeg: str | None, path: str | Path, timeout: int = 45) -> dict:
    """Read container/stream info using `ffmpeg -i` (no ffprobe required)."""
    info = {
        "ok": False,
        "container": "",
        "duration": 0.0,
        "video": False,
        "audio": False,
        "vcodec": "",
        "acodec": "",
    }
    if not ffmpeg or not Path(path).exists():
        return info
    try:
        proc = _run([ffmpeg, "-hide_banner", "-i", str(path)], timeout=timeout)
    except Exception:
        return info
    text = (proc.stderr or b"").decode("utf-8", "replace")
    if not text:
        return info

    m = re.search(r"Duration:\s*(\d+):(\d+):(\d+(?:\.\d+)?)", text)
    if m:
        info["duration"] = (
            int(m.group(1)) * 3600 + int(m.group(2)) * 60 + float(m.group(3))
        )
    m = re.search(r"Input #0,\s*([^,]+),", text)
    if m:
        info["container"] = m.group(1).strip()
    for line in text.splitlines():
        if "Stream #" not in line:
            continue
        if "Video:" in line and not info["video"]:
            info["video"] = True
            m = re.search(r"Video:\s*([a-zA-Z0-9_]+)", line)
            if m:
                info["vcodec"] = m.group(1)
        elif "Audio:" in line and not info["audio"]:
            info["audio"] = True
            m = re.search(r"Audio:\s*([a-zA-Z0-9_]+)", line)
            if m:
                info["acodec"] = m.group(1)
    info["ok"] = bool(info["video"] or info["audio"])
    return info


def decode_check(
    ffmpeg: str | None,
    path: str | Path,
    seconds: int = 5,
    timeout: int = 120,
) -> bool:
    """Decode the first seconds of a file and make sure ffmpeg reports no error."""
    if not ffmpeg or not Path(path).exists():
        return False
    try:
        proc = _run(
            [
                ffmpeg, "-v", "error", "-nostdin", "-i", str(path),
                "-t", str(seconds), "-f", "null", "-",
            ],
            timeout=timeout,
        )
    except Exception:
        return False
    if proc.returncode != 0:
        return False
    err = (proc.stderr or b"").decode("utf-8", "replace").strip().lower()
    fatal_markers = (
        "invalid data found",
        "error while decoding",
        "could not find codec parameters",
        "moov atom not found",
    )
    return not any(marker in err for marker in fatal_markers)


def _convert(
    ffmpeg: str,
    src: Path,
    tmp: Path,
    audio_fallback: bool,
    cancel_event: threading.Event | None = None,
    timeout: float = 3600.0,
) -> bool:
    cmd = [
        ffmpeg, "-y", "-v", "error", "-nostdin", "-i", str(src),
        "-map", "0:v:0?", "-map", "0:a:0?", "-sn", "-dn",
    ]
    if audio_fallback:
        cmd += ["-c:v", "copy", "-c:a", "aac", "-b:a", "192k"]
    else:
        cmd += ["-c", "copy"]
    cmd += ["-movflags", "+faststart", str(tmp)]
    try:
        proc = subprocess.Popen(
            cmd,
            stdin=subprocess.DEVNULL,
            stdout=subprocess.DEVNULL,
            stderr=subprocess.PIPE,
            creationflags=_CREATE_NO_WINDOW,
        )
    except Exception:
        return False

    deadline = time.monotonic() + timeout
    while True:
        try:
            proc.communicate(timeout=0.25)
            break
        except subprocess.TimeoutExpired:
            if cancel_event is not None and cancel_event.is_set():
                _kill_process(proc)
                return False
            if time.monotonic() >= deadline:
                _kill_process(proc)
                return False
        except Exception:
            _kill_process(proc)
            return False
    return proc.returncode == 0 and tmp.exists() and tmp.stat().st_size > 1024


def _kill_process(proc: subprocess.Popen) -> None:
    try:
        proc.kill()
    except Exception:
        pass
    try:
        proc.communicate(timeout=5)
    except Exception:
        pass


def ensure_mp4(
    ffmpeg: str | None,
    path: str | Path,
    on_status=None,
    cancel_event: threading.Event | None = None,
    keep_original: bool = False,
    temp_dir: str | Path | None = None,
) -> tuple[bool, Path, str]:
    """Guarantee a playable MP4 file.

    Returns (ok, final_path, message).  Streams are copied, never re-encoded
    unless the audio codec is incompatible with MP4.
    """
    src = Path(path)
    if not src.exists() or src.stat().st_size < 1024:
        return False, src, "Downloaded file is missing or empty"

    if not ffmpeg:
        ok = decode_check(None, src)
        return ok, src, "" if ok else "ffmpeg is not available, cannot verify the file"

    info = probe(ffmpeg, src)
    if not info["ok"]:
        return False, src, "File has no readable video or audio stream"

    suffix = src.suffix.lower()
    if suffix in (".mp4", ".m4v") and decode_check(ffmpeg, src):
        return True, src, ""

    if on_status:
        on_status("Converting to MP4...")

    tmp_root = (
        Path(temp_dir)
        if temp_dir
        else Path(tempfile.gettempdir()) / "UniversalDL" / "fragments"
    )
    try:
        tmp_root.mkdir(parents=True, exist_ok=True)
    except Exception:
        tmp_root = src.parent
    tmp = tmp_root / f".{src.stem}.converting.mp4"
    try:
        if tmp.exists():
            tmp.unlink()
    except Exception:
        pass

    if cancel_event and cancel_event.is_set():
        return False, src, "Cancelled"

    converted = _convert(
        ffmpeg, src, tmp, audio_fallback=False, cancel_event=cancel_event
    )
    if cancel_event and cancel_event.is_set():
        try:
            tmp.unlink(missing_ok=True)
        except Exception:
            pass
        return False, src, "Cancelled"
    if not converted:
        if on_status:
            on_status("Fixing audio for MP4...")
        converted = _convert(
            ffmpeg, src, tmp, audio_fallback=True, cancel_event=cancel_event
        )
    if cancel_event and cancel_event.is_set():
        try:
            tmp.unlink(missing_ok=True)
        except Exception:
            pass
        return False, src, "Cancelled"

    if converted and decode_check(ffmpeg, tmp):
        if suffix in (".mp4", ".m4v"):
            # The container is MP4 but the file failed verification, so keep a
            # repaired copy next to it instead of overwriting the original.
            base = src.with_name(f"{src.stem} (fixed).mp4")
            final = base
            counter = 2
            while final.exists():
                final = src.with_name(f"{src.stem} (fixed {counter}).mp4")
                counter += 1
        else:
            final = src.with_suffix(".mp4")
            counter = 2
            while final.exists():
                final = src.with_name(f"{src.stem} ({counter}).mp4")
                counter += 1
        try:
            if suffix in (".mp4", ".m4v") and src == final:
                return True, src, ""
            move_file(tmp, final)
            if not keep_original and src != final and src.exists():
                try:
                    src.unlink()
                except Exception:
                    pass
            return True, final, ""
        except Exception as exc:
            return False, src, f"Could not write MP4 file: {exc}"

    try:
        tmp.unlink(missing_ok=True)
    except Exception:
        pass

    if decode_check(ffmpeg, src):
        return (
            True,
            src,
            "The file could not be converted to MP4; the original was kept "
            "and may not play in Windows Media Player.",
        )
    return False, src, "The downloaded file is corrupted and could not be repaired"


def ffmpeg_version(ffmpeg: str | None) -> str:
    if not ffmpeg:
        return ""
    try:
        proc = _run([ffmpeg, "-version"], timeout=15)
        first = (proc.stdout or b"").decode("utf-8", "replace").splitlines()
        return first[0].strip() if first else ""
    except Exception:
        return ""
