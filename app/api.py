"""Local HTTP API that powers the web UI, plus static file serving."""

from __future__ import annotations

import os
import socket
import subprocess
import threading
from pathlib import Path

from flask import Flask, abort, jsonify, redirect, request, send_from_directory
from werkzeug.exceptions import HTTPException
from werkzeug.serving import WSGIRequestHandler, make_server

from . import __version__, capture
from .config import UI_DIR, Config
from .logbus import LogBus
from .manager import DownloadManager


class _QuietHandler(WSGIRequestHandler):
    def log(self, type, message, *args):  # noqa: A003 - werkzeug API
        pass


def _free_port() -> int:
    with socket.socket(socket.AF_INET, socket.SOCK_STREAM) as sock:
        sock.bind(("127.0.0.1", 0))
        return sock.getsockname()[1]


class ServerHandle:
    def __init__(self, server, port: int, thread: threading.Thread) -> None:
        self.server = server
        self.port = port
        self.thread = thread
        self.url = f"http://127.0.0.1:{port}/"

    def shutdown(self) -> None:
        try:
            self.server.shutdown()
        except Exception:
            pass
        try:
            self.server.server_close()
        except Exception:
            pass
        if self.thread.is_alive():
            self.thread.join(timeout=3)


def start_server(app: Flask, host: str = "127.0.0.1", port: int = 0) -> ServerHandle:
    port = port or _free_port()
    server = make_server(
        host, port, app, threaded=True, request_handler=_QuietHandler
    )
    thread = threading.Thread(
        target=server.serve_forever,
        kwargs={"poll_interval": 0.2},
        name="api-server",
        daemon=True,
    )
    thread.start()
    return ServerHandle(server, port, thread)


def create_app(
    manager: DownloadManager,
    cfg: Config,
    log: LogBus,
    bridge=None,
    token: str | None = None,
) -> Flask:
    app = Flask(__name__)
    app.config["JSON_SORT_KEYS"] = False
    cookie_name = "udl_token"

    # ------------------------------------------------------------------ helpers
    def warnings() -> list[str]:
        items = list(getattr(cfg, "_warnings", []) or [])
        info = manager.engine_info()
        if not info.get("ffmpeg"):
            items.append(
                "ffmpeg is missing, so MP4 conversion and video+audio merging are disabled."
            )
        if info.get("yt_dlp") in ("", "not installed", "unknown"):
            items.append("yt-dlp is missing. Install it with: pip install -U yt-dlp")
        return list(dict.fromkeys(items))

    def safe_output_path(raw_path: str) -> Path | None:
        try:
            path = Path(str(raw_path)).expanduser().resolve()
        except Exception:
            return None
        try:
            path.relative_to(cfg.output_path.resolve())
        except Exception:
            return None
        return path if path.exists() else None

    @app.after_request
    def add_headers(response):
        if request.path.startswith("/api"):
            response.headers["Cache-Control"] = "no-store, max-age=0"
            response.headers["X-Content-Type-Options"] = "nosniff"
        if response.mimetype == "text/html":
            response.headers["Content-Security-Policy"] = (
                "default-src 'self'; img-src 'self' data: https: http:; "
                "media-src 'self' https: http: blob:; style-src 'self' 'unsafe-inline'; "
                "script-src 'self'; connect-src 'self'; frame-ancestors 'none'"
            )
            response.headers["X-Frame-Options"] = "DENY"
        return response

    @app.before_request
    def guard_api():
        if not token:
            return None
        if request.path == "/" and request.args.get("token") == token:
            response = redirect("/")
            response.set_cookie(
                cookie_name,
                token,
                httponly=True,
                samesite="Strict",
                max_age=60 * 60 * 12,
            )
            return response
        if request.path.startswith("/api/"):
            if request.cookies.get(cookie_name) != token:
                return jsonify({"ok": False, "msg": "Session expired. Restart the app."}), 401
        return None

    @app.errorhandler(Exception)
    def handle_exception(exc):  # pragma: no cover - defensive
        if isinstance(exc, HTTPException):
            # Keep real 404/405 status codes; without this Flask's catch-all
            # handler turned every missing file or route into HTTP 500.
            return exc
        log.error(f"API error: {exc}")
        return jsonify({"ok": False, "msg": str(exc)}), 500

    # -------------------------------------------------------------------- static
    @app.get("/")
    def index():
        if not (UI_DIR / "index.html").exists():
            return (
                f"<h1>UniversalDL {__version__}</h1><p>UI files are missing at {UI_DIR}</p>",
                500,
            )
        return send_from_directory(UI_DIR, "index.html")

    @app.get("/<path:filename>")
    def static_file(filename: str):
        if filename.startswith("api/"):
            abort(404)
        target = (UI_DIR / filename).resolve()
        try:
            target.relative_to(UI_DIR.resolve())
        except Exception:
            abort(404)
        if target.is_file():
            return send_from_directory(UI_DIR, filename)
        abort(404)

    # ---------------------------------------------------------------------- api
    @app.get("/api/state")
    def api_state():
        data = manager.snapshot()
        data["deps"] = manager.engine_info()
        data["warnings"] = warnings()
        return jsonify(data)

    @app.get("/api/settings")
    def get_settings():
        return jsonify(
            {
                "ok": True,
                "settings": cfg.as_dict(),
                "deps": manager.engine_info(),
                "warnings": warnings(),
            }
        )

    @app.post("/api/settings")
    def save_settings():
        payload = request.get_json(force=True, silent=True) or {}
        payload.pop("_warnings", None)
        update_warnings = cfg.update(payload)
        manager.set_concurrency(cfg.max_concurrent)
        listener = app.extensions.get("universaldl_hotkey")
        if listener is not None:
            try:
                listener.update(cfg.hotkey)
            except Exception as exc:
                log.warn(f"Could not apply the new hotkey: {exc}")
        log.info(
            f"Settings saved: quality={cfg.default_quality}, "
            f"concurrent={cfg.max_concurrent}, browser={cfg.browser_for_cookies or 'none'}, "
            f"speed={cfg.speed_limit or 'unlimited'}"
        )
        result_warnings = warnings()
        for message in update_warnings:
            if message not in result_warnings:
                result_warnings.append(message)
        return jsonify(
            {
                "ok": True,
                "settings": cfg.as_dict(),
                "deps": manager.engine_info(),
                "warnings": result_warnings,
            }
        )

    @app.post("/api/add")
    def api_add():
        payload = request.get_json(force=True, silent=True) or {}
        ok, message = manager.add(str(payload.get("url") or ""))
        return jsonify({"ok": ok, "msg": message})

    @app.post("/api/remove-queue")
    def api_remove_queue():
        payload = request.get_json(force=True, silent=True) or {}
        removed = manager.remove_pending(str(payload.get("id") or ""))
        return jsonify({"ok": removed, "msg": "Removed" if removed else "Not found"})

    @app.post("/api/cancel")
    def api_cancel():
        payload = request.get_json(force=True, silent=True) or {}
        cancelled = manager.cancel(str(payload.get("id") or ""))
        return jsonify({"ok": cancelled, "msg": "Cancelling..." if cancelled else "Not found"})

    @app.post("/api/cancel-all")
    def api_cancel_all():
        count = manager.cancel_all()
        return jsonify({"ok": True, "count": count})

    @app.post("/api/toggle-pause")
    def api_toggle_pause():
        paused = manager.toggle_pause()
        return jsonify({"ok": True, "is_paused": paused})

    @app.post("/api/clear-queue")
    def api_clear_queue():
        count = manager.clear_queue()
        return jsonify({"ok": True, "count": count})

    @app.post("/api/clear-history")
    def api_clear_history():
        manager.clear_history()
        return jsonify({"ok": True})

    @app.get("/api/logs")
    def api_logs():
        try:
            since = int(request.args.get("since", "0"))
        except Exception:
            since = 0
        return jsonify({"ok": True, **log.since(since)})

    @app.post("/api/clear-logs")
    def api_clear_logs():
        next_id = log.clear()
        return jsonify({"ok": True, "next": next_id})

    @app.post("/api/capture")
    def api_capture():
        url, message = capture.capture_browser_url(log)
        if not url:
            return jsonify({"ok": False, "msg": message})
        added, add_message = manager.add(url)
        manager.set_status(add_message)
        return jsonify(
            {"ok": True, "url": url, "added": added, "msg": f"{message}. {add_message}"}
        )

    @app.get("/api/clipboard")
    def api_clipboard():
        try:
            import pyperclip

            return jsonify({"ok": True, "text": pyperclip.paste() or ""})
        except Exception as exc:
            return jsonify({"ok": False, "msg": str(exc), "text": ""})

    @app.post("/api/copy")
    def api_copy():
        payload = request.get_json(force=True, silent=True) or {}
        text = str(payload.get("text") or "")
        try:
            import pyperclip

            pyperclip.copy(text)
            return jsonify({"ok": True})
        except Exception as exc:
            return jsonify({"ok": False, "msg": str(exc)})

    @app.post("/api/open-folder")
    def api_open_folder():
        try:
            os.startfile(str(cfg.output_path))  # type: ignore[attr-defined]
            return jsonify({"ok": True})
        except Exception as exc:
            return jsonify({"ok": False, "msg": str(exc)})

    @app.post("/api/open-file")
    def api_open_file():
        payload = request.get_json(force=True, silent=True) or {}
        path = safe_output_path(payload.get("path") or payload.get("file") or "")
        if not path or not path.is_file():
            return jsonify({"ok": False, "msg": "File not found or outside the download folder"})
        try:
            os.startfile(str(path))  # type: ignore[attr-defined]
            return jsonify({"ok": True})
        except Exception as exc:
            return jsonify({"ok": False, "msg": str(exc)})

    @app.post("/api/reveal-file")
    def api_reveal_file():
        payload = request.get_json(force=True, silent=True) or {}
        path = safe_output_path(payload.get("path") or payload.get("file") or "")
        if not path or not path.is_file():
            return jsonify({"ok": False, "msg": "File not found"})
        try:
            subprocess.Popen(["explorer", "/select,", str(path)])
            return jsonify({"ok": True})
        except Exception as exc:
            return jsonify({"ok": False, "msg": str(exc)})

    @app.post("/api/browse-folder")
    def api_browse_folder():
        if bridge is None:
            return jsonify(
                {"ok": False, "msg": "Folder picker is only available in the desktop window"}
            )
        payload = request.get_json(force=True, silent=True) or {}
        initial = str(payload.get("initial") or cfg.output_dir)
        try:
            picked = bridge.pick_folder(initial)
        except Exception as exc:
            return jsonify({"ok": False, "msg": str(exc)})
        if not picked:
            return jsonify({"ok": False, "msg": "Cancelled"})
        return jsonify({"ok": True, "path": picked})

    @app.post("/api/browse-file")
    def api_browse_file():
        if bridge is None or not hasattr(bridge, "pick_file"):
            return jsonify(
                {"ok": False, "msg": "File picker is only available in the desktop window"}
            )
        payload = request.get_json(force=True, silent=True) or {}
        initial = str(payload.get("initial") or cfg.cookies_file or "")
        try:
            picked = bridge.pick_file(initial)
        except Exception as exc:
            return jsonify({"ok": False, "msg": str(exc)})
        if not picked:
            return jsonify({"ok": False, "msg": "Cancelled"})
        return jsonify({"ok": True, "path": picked})

    @app.get("/api/health")
    def api_health():
        return jsonify({"ok": True, "version": __version__})

    return app
