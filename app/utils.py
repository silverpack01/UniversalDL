"""Small formatting helpers shared by the backend and the API."""

from __future__ import annotations

import os
import re
import shutil
from pathlib import Path

_INVALID = re.compile(r'[<>:"/\\|?*\x00-\x1f]')
_RESERVED = {
    "CON", "PRN", "AUX", "NUL",
    *(f"COM{i}" for i in range(1, 10)),
    *(f"LPT{i}" for i in range(1, 10)),
}


def human_bytes(num: float | int | None) -> str:
    if not num or num <= 0:
        return ""
    num = float(num)
    for unit in ("B", "KB", "MB", "GB", "TB"):
        if num < 1024 or unit == "TB":
            return f"{num:.0f} {unit}" if unit == "B" else f"{num:.1f} {unit}"
        num /= 1024
    return ""


def human_speed(bps: float | int | None) -> str:
    text = human_bytes(bps)
    return f"{text}/s" if text else ""


def human_eta(seconds: float | int | None) -> str:
    if not seconds or seconds <= 0 or seconds > 86400 * 2:
        return ""
    seconds = int(seconds)
    hours, rem = divmod(seconds, 3600)
    minutes, secs = divmod(rem, 60)
    if hours:
        return f"{hours}h {minutes:02d}m"
    if minutes:
        return f"{minutes}m {secs:02d}s"
    return f"{secs}s"


def sanitize_filename(name: str, max_len: int = 140) -> str:
    name = (name or "").strip()
    name = _INVALID.sub("_", name)
    name = re.sub(r"\s+", " ", name)
    name = name.strip(" .")
    if not name:
        return "video"
    if name.split(".")[0].upper() in _RESERVED:
        name = "_" + name
    if len(name) > max_len:
        name = name[:max_len].rstrip(" .")
    return name


def move_file(src: str | Path, dst: str | Path) -> None:
    """Move a finished file, including from %TEMP% to another drive."""
    src = Path(src)
    dst = Path(dst)
    try:
        os.replace(src, dst)
    except OSError:
        # os.replace cannot cross volume boundaries on Windows.
        shutil.move(str(src), str(dst))


def unique_path(directory: Path, stem: str, suffix: str) -> Path:
    """Return a non-existing path inside *directory* (adds ' (2)', ' (3)', ...)."""
    directory = Path(directory)
    stem = sanitize_filename(stem)
    suffix = suffix if suffix.startswith(".") else "." + suffix
    candidate = directory / f"{stem}{suffix}"
    counter = 2
    while candidate.exists():
        candidate = directory / f"{stem} ({counter}){suffix}"
        counter += 1
    return candidate
