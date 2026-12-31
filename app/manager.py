"""Queue, worker threads and shared state for the API/UI."""

from __future__ import annotations

import json
import threading
import time
import uuid
from collections import deque
from dataclasses import dataclass, field
from pathlib import Path

from .config import HISTORY_PATH, Config
from .downloader import Downloader, Outcome, ProgressEvent
from .logbus import LogBus
from .platforms import detect_platform, is_adult_url, normalize_url, platform_label, pretty_url
from .utils import human_bytes, human_eta, human_speed

MAX_HISTORY = 200


@dataclass
class Task:
    url: str
    platform: str
    id: str = field(default_factory=lambda: uuid.uuid4().hex[:10])
    status: str = "Queued"
    stage: str = "Queued"
    percent: float = 0.0
    speed: float | None = None
    eta: int | None = None
    downloaded: int = 0
    total: int = 0
    title: str = ""
    thumbnail: str = ""
    duration: int = 0
    files: list[str] = field(default_factory=list)
    error: str = ""
    warning: str = ""
    added_at: float = field(default_factory=time.time)
    started_at: float | None = None
    finished_at: float | None = None
    cancel: threading.Event = field(default_factory=threading.Event, repr=False)

    def to_public(self) -> dict:
        title = self.title or pretty_url(self.url)
        elapsed = ""
        if self.started_at:
            elapsed = human_eta((self.finished_at or time.time()) - self.started_at)
        size = ""
        if self.total:
            size = f"{human_bytes(self.downloaded)} / {human_bytes(self.total)}"
        elif self.downloaded:
            size = human_bytes(self.downloaded)
        return {
            "id": self.id,
            "url": self.url,
            "display_url": pretty_url(self.url),
            "platform": self.platform,
            "platform_label": platform_label(self.platform),
            "title": title,
            "status": self.status,
            "stage": self.stage,
            "percent": round(float(self.percent or 0), 1),
            "speed": human_speed(self.speed),
            "eta": human_eta(self.eta),
            "size": size,
            "downloaded": int(self.downloaded or 0),
            "total": int(self.total or 0),
            "thumbnail": self.thumbnail,
            "duration": int(self.duration or 0),
            "error": self.error,
            "warning": self.warning,
            "elapsed": elapsed,
            "files": [Path(p).name for p in self.files],
            "file_path": self.files[0] if self.files else "",
            "can_open": bool(self.files and Path(self.files[0]).exists()),
        }


class DownloadManager:
    MAX_THREADS = 8

    def __init__(self, config: Config, log: LogBus) -> None:
        self.cfg = config
        self.log = log
        self.engine = Downloader(config, log)
        self._lock = threading.RLock()
        self._cv = threading.Condition(self._lock)
        self._pending: deque[Task] = deque()
        self._active: dict[str, Task] = {}
        self._history: list[dict] = []
        self._threads: list[threading.Thread] = []
        self._stopping = False
        self._stopped = False
        self.paused = False
        self.done = 0
        self.errors = 0
        self._status = "Ready"
        self._load_history()

    # ------------------------------------------------------------------- lifecycle
    def start(self) -> None:
        if self._threads or self._stopped:
            return
        self._load_queue()
        for index in range(self.MAX_THREADS):
            thread = threading.Thread(
                target=self._worker, name=f"dl-worker-{index}", daemon=True
            )
            thread.start()
            self._threads.append(thread)
        self.log.info(f"Download manager started with {len(self._threads)} workers")

    def stop(self) -> None:
        """Cancel active work and stop workers. Safe to call more than once."""
        with self._cv:
            if self._stopped:
                return
            self._stopped = True
            self._stopping = True
            for task in self._active.values():
                task.cancel.set()
            threads = list(self._threads)
            self._threads.clear()
            self._cv.notify_all()

        # One shared deadline: an unresponsive worker must not delay exit by
        # three seconds each.  Workers that still block on a socket past the
        # deadline are left behind; the caller ends the process with a hard
        # exit after this returns, so they cannot keep the app alive.
        deadline = time.monotonic() + 3.0
        current = threading.current_thread()
        for thread in threads:
            if thread is current:
                continue
            remaining = deadline - time.monotonic()
            if remaining <= 0:
                break
            thread.join(timeout=remaining)

        self._save_queue()
        self._save_history()
        self.log.info("Download manager stopped")

    def _worker(self) -> None:
        while True:
            with self._cv:
                while not self._stopping:
                    if self.paused or not self._pending:
                        self._cv.wait(timeout=1.0)
                        continue
                    if len(self._active) >= max(1, self.cfg.max_concurrent):
                        self._cv.wait(timeout=0.5)
                        continue
                    break
                if self._stopping:
                    return
                task = self._pending.popleft()
                self._active[task.id] = task
                task.status = "Starting"
                task.stage = "Starting"
                task.started_at = time.time()
                self._status = f"Starting {pretty_url(task.url, 45)}"
                self._cv.notify_all()

            try:
                self._run_task(task)
            except Exception as exc:  # pragma: no cover - defensive
                self.log.error(f"Worker crashed on {task.url[:80]}: {exc}")
                with self._lock:
                    task.status = "Failed"
                    task.error = str(exc)[:300]
                    task.finished_at = time.time()
                    self.errors += 1
                    self._record_history(task, ok=False)
            finally:
                with self._lock:
                    self._active.pop(task.id, None)
                    self._cv.notify_all()
                self._save_queue()

    # --------------------------------------------------------------------- running
    def _run_task(self, task: Task) -> None:
        def on_progress(event: ProgressEvent) -> None:
            with self._lock:
                task.stage = event.stage
                task.status = event.stage
                task.percent = event.percent
                task.speed = event.speed
                task.eta = event.eta
                task.downloaded = event.downloaded
                task.total = event.total
                title = task.title or pretty_url(task.url, 45)
                self._status = f"{event.stage}: {title}"

        def on_status(text: str) -> None:
            with self._lock:
                task.status = text
                task.stage = text
                title = task.title or pretty_url(task.url, 45)
                self._status = f"{text}: {title}" if text else title

        self.log.info(f"Downloading: {task.url[:120]}")
        outcome: Outcome = self.engine.download(
            task.url,
            task.platform,
            cancel_event=task.cancel,
            progress_cb=on_progress,
            status_cb=on_status,
        )

        cancelled = task.cancel.is_set() or outcome.error == "Cancelled"
        with self._lock:
            task.finished_at = time.time()
            if outcome.title:
                task.title = outcome.title
            if outcome.thumbnail:
                task.thumbnail = outcome.thumbnail
            if outcome.duration:
                task.duration = outcome.duration
            task.files = list(outcome.files)
            task.warning = outcome.warning

            if cancelled:
                task.status = "Cancelled"
                task.stage = "Cancelled"
                task.percent = 0
                self._record_history(task, ok=False, cancelled=True)
                self.log.warn(f"Cancelled: {pretty_url(task.url)}")
            elif outcome.ok:
                task.status = "Complete"
                task.stage = "Complete"
                task.percent = 100.0
                task.speed = None
                task.eta = None
                task.error = ""
                self.done += 1
                self._record_history(task, ok=True)
                self.log.info(
                    f"Completed: {task.title or pretty_url(task.url)}"
                    + (f" ({task.warning})" if task.warning else "")
                )
            else:
                task.status = "Failed"
                task.stage = "Failed"
                task.percent = 0
                task.error = outcome.error or "Unknown error"
                self.errors += 1
                self._record_history(task, ok=False)
                self.log.error(f"Failed: {pretty_url(task.url)} -> {task.error}")

    # -------------------------------------------------------------------- queue API
    def add(self, raw_url: str) -> tuple[bool, str]:
        url = normalize_url(raw_url)
        if not url:
            return False, "That does not look like a valid link"
        platform = detect_platform(url)
        if is_adult_url(url) and not (
            self.cfg.enable_adult and self.cfg.adult_confirmed
        ):
            return False, (
                "Adult sources are disabled. Enable them in Settings and confirm "
                "that you are 18 or older."
            )

        with self._lock:
            if self._stopping:
                return False, "The app is closing; this link was not added"
            for task in self._pending:
                if task.url == url:
                    return False, "Already waiting in the queue"
            for task in self._active.values():
                if task.url == url:
                    return False, "This link is already downloading"
            task = Task(url=url, platform=platform)
            self._pending.append(task)
            self._cv.notify_all()
        self.log.info(f"Queued [{platform_label(platform)}]: {pretty_url(url)}")
        self._save_queue()
        return True, f"Added to queue ({platform_label(platform)})"

    def remove_pending(self, task_id: str) -> bool:
        with self._lock:
            for task in list(self._pending):
                if task.id == task_id:
                    self._pending.remove(task)
                    self._cv.notify_all()
                    removed = True
                    break
            else:
                removed = False
        if removed:
            self._save_queue()
        return removed

    def clear_queue(self) -> int:
        with self._lock:
            count = len(self._pending)
            self._pending.clear()
            self._cv.notify_all()
        self._save_queue()
        if count:
            self.log.info(f"Cleared {count} queued item(s)")
        return count

    def cancel(self, task_id: str) -> bool:
        with self._lock:
            task = self._active.get(task_id)
            if not task:
                return False
            task.cancel.set()
            task.status = "Cancelling"
            task.stage = "Cancelling"
            self._cv.notify_all()
        self.log.info(f"Cancelling {task_id}")
        return True

    def cancel_all(self) -> int:
        with self._lock:
            count = 0
            for task in self._active.values():
                if not task.cancel.is_set():
                    task.cancel.set()
                    task.status = "Cancelling"
                    task.stage = "Cancelling"
                    count += 1
            self._cv.notify_all()
        if count:
            self.log.info(f"Cancelling {count} active download(s)")
        return count

    def toggle_pause(self) -> bool:
        with self._lock:
            self.paused = not self.paused
            self._cv.notify_all()
            paused = self.paused
        self.log.info("Downloads paused" if paused else "Downloads resumed")
        return paused

    def set_concurrency(self, value: int | None = None) -> None:
        """Apply a new concurrency limit and wake waiting workers."""
        if value is not None:
            try:
                self.cfg.max_concurrent = max(1, min(int(value), self.MAX_THREADS))
            except Exception:
                pass
        with self._lock:
            self._cv.notify_all()

    def set_status(self, text: str) -> None:
        with self._lock:
            if text:
                self._status = text

    def clear_history(self) -> None:
        with self._lock:
            self._history.clear()
            self.done = 0
            self.errors = 0
        self._save_history()

    # ------------------------------------------------------------------- snapshot
    def snapshot(self) -> dict:
        with self._lock:
            active = sorted(self._active.values(), key=lambda t: t.started_at or 0)
            queue_items = [task.to_public() for task in self._pending]
            history = list(self._history)[:100]
            stats = {
                "queue": len(self._pending),
                "active": len(self._active),
                "done": self.done,
                "errors": self.errors,
            }
            paused = self.paused
            status = "Paused" if paused else self._status
            if not active and not paused:
                if self._pending and stats["queue"]:
                    status = f"{stats['queue']} link(s) waiting"
                else:
                    status = "Ready"
            output_dir = str(self.cfg.output_path)

        return {
            "ok": True,
            "stats": stats,
            "is_paused": paused,
            "status_text": status,
            "active_downloads": [task.to_public() for task in active],
            "queue": queue_items,
            "history": history,
            "output_dir": output_dir,
        }

    def engine_info(self) -> dict:
        from . import __version__
        from . import ffmpeg_utils
        from .downloader import IMPERSONATE_AVAILABLE

        ffmpeg = ffmpeg_utils.find_ffmpeg()
        version = "not installed"
        try:
            import yt_dlp as _yt

            version = _yt.version.__version__
        except Exception:
            version = "not installed"
        return {
            "app": __version__,
            "yt_dlp": version,
            "ffmpeg": ffmpeg or "",
            "ffmpeg_version": ffmpeg_utils.ffmpeg_version(ffmpeg),
            "ffprobe": ffmpeg_utils.find_ffprobe(ffmpeg) or "",
            "impersonate": IMPERSONATE_AVAILABLE,
            "js_runtimes": self.engine.node_hint,
            "browser": self.cfg.browser_for_cookies,
        }

    # ---------------------------------------------------------------- persistence
    def _save_queue(self) -> None:
        if not self.cfg.queue_persistence:
            return
        try:
            with self._lock:
                payload = [
                    {"url": task.url, "platform": task.platform, "title": task.title}
                    for task in self._pending
                ]
            path = self.cfg.queue_backup_path
            path.parent.mkdir(parents=True, exist_ok=True)
            tmp = path.with_suffix(".tmp")
            tmp.write_text(json.dumps(payload, indent=2, ensure_ascii=False), encoding="utf-8")
            tmp.replace(path)
        except Exception as exc:
            self.log.debug(f"Could not save queue: {exc}")

    def _load_queue(self) -> None:
        if not self.cfg.queue_persistence:
            return
        path = self.cfg.queue_backup_path
        if not path.exists():
            return
        try:
            data = json.loads(path.read_text(encoding="utf-8"))
        except Exception as exc:
            self.log.warn(f"Queue backup is unreadable: {exc}")
            return
        if not isinstance(data, list):
            return
        restored = 0
        with self._lock:
            existing = {task.url for task in self._pending}
            for item in data:
                url = item.get("url") if isinstance(item, dict) else item
                url = normalize_url(url or "")
                if not url or url in existing:
                    continue
                platform = detect_platform(url)
                self._pending.append(Task(url=url, platform=platform))
                existing.add(url)
                restored += 1
        try:
            path.unlink(missing_ok=True)
        except Exception:
            pass
        if restored:
            self.log.info(f"Restored {restored} queued link(s) from the last session")

    # --------------------------------------------------------------------- history
    def _load_history(self) -> None:
        try:
            if HISTORY_PATH.exists():
                data = json.loads(HISTORY_PATH.read_text(encoding="utf-8"))
                if isinstance(data, list):
                    self._history = [item for item in data if isinstance(item, dict)][:MAX_HISTORY]
        except Exception:
            self._history = []

    def _record_history(self, task: Task, ok: bool, cancelled: bool = False) -> None:
        entry = {
            "time": time.strftime("%H:%M:%S"),
            "date": time.strftime("%Y-%m-%d"),
            "url": task.url,
            "title": task.title or pretty_url(task.url),
            "platform": task.platform,
            "platform_label": platform_label(task.platform),
            "ok": bool(ok),
            "cancelled": bool(cancelled),
            "files": [Path(p).name for p in task.files],
            "file_path": task.files[0] if task.files else "",
            "error": task.error if not ok else "",
        }
        self._history.insert(0, entry)
        del self._history[MAX_HISTORY:]
        self._save_history()

    def _save_history(self) -> None:
        try:
            with self._lock:
                payload = list(self._history)
            tmp = HISTORY_PATH.with_suffix(".tmp")
            tmp.write_text(json.dumps(payload, indent=2, ensure_ascii=False), encoding="utf-8")
            tmp.replace(HISTORY_PATH)
        except Exception as exc:
            self.log.debug(f"Could not save history: {exc}")
