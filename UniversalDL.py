from __future__ import annotations

import argparse
import ctypes
import secrets
import sys
import time
import webbrowser

from app import __version__
from app.api import create_app, start_server
from app.config import LOG_PATH, UI_DIR, load_config
from app.logbus import LogBus
from app.manager import DownloadManager
from app.shutdown import contain_child_processes, hard_exit

_MUTEX_NAME = "Local\\UniversalDL_v2_SingleInstance"
_mutex_handle = None


def _acquire_single_instance() -> bool:
    global _mutex_handle
    try:
        kernel32 = ctypes.windll.kernel32
        _mutex_handle = kernel32.CreateMutexW(None, False, _MUTEX_NAME)
        if kernel32.GetLastError() == 183:  # ERROR_ALREADY_EXISTS
            ctypes.windll.user32.MessageBoxW(
                None,
                "UniversalDL is already running.\n\n"
                "Close the running window (or end it from Task Manager) and try again.",
                "UniversalDL",
                0x00000040,  # MB_ICONINFORMATION
            )
            return False
    except Exception:
        pass
    return True


def _print_startup(log: LogBus, manager: DownloadManager) -> None:
    info = manager.engine_info()
    log.info(f"UniversalDL {__version__} starting")
    log.info(f"yt-dlp: {info.get('yt_dlp') or 'not installed'}")
    log.info(f"ffmpeg: {info.get('ffmpeg') or 'not found'}")
    if info.get("js_runtimes"):
        log.info(f"JS runtime for YouTube: {info['js_runtimes']}")
    log.info(f"UI files: {UI_DIR}")
    log.info(f"Output folder: {manager.cfg.output_dir}")
    for warning in manager.cfg._warnings:
        log.warn(warning)


def run_browser_mode(manager: DownloadManager, cfg, log: LogBus, port: int) -> int:
    token = secrets.token_urlsafe(24)
    flask_app = create_app(manager, cfg, log, token=token)
    server = start_server(flask_app, port=port or 0)
    ui_url = f"{server.url}?token={token}"
    log.info(f"Browser UI: {server.url}")

    hotkey = None
    try:
        from app import capture
        from app.hotkey import HotkeyListener

        hotkey = HotkeyListener(
            cfg, lambda: capture.capture_and_queue(manager, log), log
        )
        hotkey.start()
        flask_app.extensions["universaldl_hotkey"] = hotkey
    except Exception as exc:
        log.warn(f"Global hotkey is unavailable in browser mode: {exc}")

    try:
        webbrowser.open(ui_url)
    except Exception:
        pass
    print(f"\n  UniversalDL is running at {ui_url}\n  Press Ctrl+C to quit.\n")
    try:
        while True:
            time.sleep(0.5)
    except KeyboardInterrupt:
        print("Shutting down...")
    finally:
        if hotkey is not None:
            try:
                hotkey.stop()
            except Exception:
                pass
        try:
            manager.stop()
        except Exception:
            pass
        try:
            server.shutdown()
        except Exception:
            pass
    return 0


def _run_to_completion(run, manager: DownloadManager, log: LogBus) -> int:
    """Run the UI, save state and end the process even if threads are stuck.

    yt-dlp fragment downloads can leave ThreadPoolExecutor threads blocked on
    the network; CPython joins them at interpreter shutdown, which used to keep
    UniversalDL.exe alive in the background after the window had closed.
    ``hard_exit`` ends the process immediately once state is saved.
    """
    code = 1
    try:
        code = run()
    except BaseException as exc:  # noqa: BLE001 - always log before exiting
        log.error(f"Application error: {exc}")
    finally:
        try:
            manager.stop()
        finally:
            log.info("UniversalDL closed")
            hard_exit(code)
    return code


def main(argv: list[str] | None = None) -> int:
    parser = argparse.ArgumentParser(description="UniversalDL - video downloader")
    parser.add_argument(
        "--browser", action="store_true", help="open the UI in the default browser"
    )
    parser.add_argument(
        "--port", type=int, default=0, help="fixed port for the local UI server"
    )
    args = parser.parse_args(argv)

    if not _acquire_single_instance():
        return 1

    cfg = load_config()
    log = LogBus(LOG_PATH)
    manager = DownloadManager(cfg, log)
    _print_startup(log, manager)

    if args.browser:
        manager.start()
        return _run_to_completion(
            lambda: run_browser_mode(manager, cfg, log, args.port), manager, log
        )

    try:
        from app.shell import run_app
    except Exception as exc:
        log.error(f"Desktop window is unavailable ({exc}); falling back to the browser UI")
        manager.start()
        return _run_to_completion(
            lambda: run_browser_mode(manager, cfg, log, args.port), manager, log
        )

    # Desktop mode: any helper process (ffmpeg, etc.) still running when the
    # app exits must not survive in the background.
    contain_child_processes()
    manager.start()
    return _run_to_completion(lambda: run_app(manager, cfg, log), manager, log)


if __name__ == "__main__":
    sys.exit(main())
