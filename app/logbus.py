"""Thread-safe in-memory log buffer plus rotating file log."""

from __future__ import annotations

import collections
import threading
from datetime import datetime
from pathlib import Path

MAX_BYTES = 5 * 1024 * 1024


class LogBus:
    def __init__(self, path: Path | None = None, maxlen: int = 3000) -> None:
        self._entries: collections.deque[dict] = collections.deque(maxlen=maxlen)
        self._lock = threading.Lock()
        self._file_lock = threading.Lock()
        self._seq = 0
        self._path = path

    # ------------------------------------------------------------------ write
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
        line = f"[{now:%Y-%m-%d %H:%M:%S}] [{level}] {msg}"
        try:
            print(line, flush=True)
        except Exception:
            pass
        self._write_file(line)
        return entry

    def _write_file(self, line: str) -> None:
        if not self._path:
            return
        try:
            with self._file_lock:
                path = Path(self._path)
                if path.exists() and path.stat().st_size > MAX_BYTES:
                    old = path.with_suffix(path.suffix + ".old")
                    try:
                        if old.exists():
                            old.unlink()
                        path.rename(old)
                    except Exception:
                        pass
                with path.open("a", encoding="utf-8", errors="replace") as fh:
                    fh.write(line + "\n")
        except Exception:
            pass

    def info(self, msg: str) -> None:
        self.log("INFO", msg)

    def warn(self, msg: str) -> None:
        self.log("WARN", msg)

    def error(self, msg: str) -> None:
        self.log("ERROR", msg)

    def debug(self, msg: str) -> None:
        self.log("DEBUG", msg)

    # ------------------------------------------------------------------- read
    def since(self, last_id: int = 0) -> dict:
        with self._lock:
            entries = [e for e in self._entries if e["i"] > last_id]
            next_id = self._seq
        return {"entries": entries, "next": next_id}

    def clear(self) -> int:
        with self._lock:
            self._entries.clear()
            return self._seq
