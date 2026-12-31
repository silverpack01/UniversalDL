"""Capture the URL of the active browser tab on Windows.

Strategy:
1. Bring the browser to the front and use Ctrl+L / Ctrl+C (needs `keyboard`).
   This is instant even with Firefox's very large accessibility tree.
2. Windows UI Automation, with a short time budget.
3. Last resort: use whatever valid URL is already in the clipboard.
"""

from __future__ import annotations

import ctypes
import ctypes.wintypes
import re
import time
from urllib.parse import urlparse

try:
    import pyperclip
except Exception:  # pragma: no cover
    pyperclip = None

try:
    import keyboard
except Exception:  # pragma: no cover
    keyboard = None

try:
    import uiautomation as auto
except Exception:  # pragma: no cover
    auto = None


BROWSER_TITLES = (
    "chrome", "firefox", "microsoft edge", "brave", "opera", "vivaldi",
    "chromium", "whale", "arc", "waterfox", "librewolf", "palemoon",
    "opera gx", "zen", "floorp", "yandex", "uc browser",
)

URL_PREFIXES = (
    "http://", "https://", "ftp://", "file://", "chrome://", "edge://",
    "about:", "brave://", "vivaldi://", "opera://",
)

MODIFIER_KEYS = {"ctrl", "shift", "alt", "windows", "win"}


def _user32():
    return ctypes.windll.user32


def _window_title(hwnd) -> str:
    user32 = _user32()
    length = user32.GetWindowTextLengthW(hwnd)
    if not length:
        return ""
    buf = ctypes.create_unicode_buffer(length + 1)
    user32.GetWindowTextW(hwnd, buf, length + 1)
    return buf.value or ""


def _is_browser_title(title: str) -> bool:
    low = title.lower()
    return any(name in low for name in BROWSER_TITLES)


def find_browser_hwnd() -> int | None:
    try:
        user32 = _user32()
        foreground = user32.GetForegroundWindow()
        if foreground and _is_browser_title(_window_title(foreground)):
            return foreground

        wnd_enum_proc = ctypes.WINFUNCTYPE(
            ctypes.c_bool, ctypes.wintypes.HWND, ctypes.wintypes.LPARAM
        )
        found: list[int] = []

        def callback(hwnd, _param):
            if not user32.IsWindowVisible(hwnd):
                return True
            title = _window_title(hwnd)
            if title and _is_browser_title(title):
                found.append(hwnd)
                return False
            return True

        user32.EnumWindows(wnd_enum_proc(callback), 0)
        return found[0] if found else None
    except Exception:
        return None


def _normalize_url(value: str) -> str | None:
    value = (value or "").strip().strip("\"'<>")
    if not value or " " in value or "\n" in value:
        return None
    low = value.lower()
    if not low.startswith(URL_PREFIXES):
        return None
    try:
        parsed = urlparse(value)
    except Exception:
        return None
    if not parsed.netloc and parsed.scheme not in ("file", "about"):
        return None
    if parsed.scheme in ("chrome", "edge", "brave", "vivaldi", "opera", "about"):
        return None
    return value


def _uia_read_url(hwnd: int) -> str | None:
    """Read the address bar, with a hard time budget.

    Firefox exposes a very large UI Automation tree; walking all of it can
    take 10+ seconds.  The address bar is near the top, so stop as soon as a
    valid URL is found and never spend more than ~2 seconds.
    """
    if auto is None:
        return None
    try:
        window = auto.ControlFromHandle(hwnd)
        if not window:
            return None

        deadline = time.monotonic() + 2.0
        loose: str | None = None
        visited = 0

        def walk(control, depth: int) -> str | None:
            nonlocal loose, visited
            if depth > 20 or visited > 500 or time.monotonic() > deadline:
                return None
            visited += 1
            try:
                if control.ControlTypeName in ("EditControl", "ComboBoxControl"):
                    values = []
                    try:
                        values.append(str(control.GetValuePattern().Value or ""))
                    except Exception:
                        pass
                    try:
                        values.append(
                            str(control.GetLegacyIAccessiblePattern().Value or "")
                        )
                    except Exception:
                        pass
                    for raw in values:
                        value = raw.strip()
                        if not value or " " in value:
                            continue
                        url = _normalize_url(value)
                        if url:
                            return url
                        if loose is None and value.lower().startswith(
                            ("www.", "youtube.com", "youtu.be")
                        ):
                            loose = "https://" + value
            except Exception:
                pass
            try:
                for child in control.GetChildren():
                    found = walk(child, depth + 1)
                    if found:
                        return found
            except Exception:
                pass
            return None

        return walk(window, 0) or loose
    except Exception:
        return None


def _release_modifiers() -> None:
    if keyboard is None:
        return
    for key in ("ctrl", "shift", "alt", "windows"):
        try:
            keyboard.release(key)
        except Exception:
            pass


def activate_browser_window() -> bool:
    hwnd = find_browser_hwnd()
    if not hwnd:
        return False
    try:
        user32 = _user32()
        kernel32 = ctypes.windll.kernel32
        if user32.IsIconic(hwnd):
            user32.ShowWindow(hwnd, 9)
            time.sleep(0.35)

        current_tid = kernel32.GetCurrentThreadId()
        target_tid = user32.GetWindowThreadProcessId(hwnd, None)
        attached = False
        if current_tid != target_tid:
            attached = bool(user32.AttachThreadInput(current_tid, target_tid, True))
        try:
            user32.BringWindowToTop(hwnd)
            user32.keybd_event(0x12, 0, 0, 0)
            user32.SetForegroundWindow(hwnd)
            user32.keybd_event(0x12, 0, 2, 0)
        finally:
            if attached:
                user32.AttachThreadInput(current_tid, target_tid, False)
        time.sleep(0.35)
        return user32.GetForegroundWindow() == hwnd
    except Exception:
        return False


def _clipboard_url() -> str | None:
    if pyperclip is None:
        return None
    try:
        return _normalize_url(pyperclip.paste())
    except Exception:
        return None


def _url_from_browser_keys(log) -> str | None:
    if keyboard is None or pyperclip is None:
        return None
    backup = ""
    try:
        backup = pyperclip.paste()
    except Exception:
        pass

    for combo in ("ctrl+l", "alt+d", "f6"):
        try:
            _release_modifiers()
            time.sleep(0.15)
            try:
                pyperclip.copy("")
            except Exception:
                pass
            keyboard.press_and_release(combo)
            time.sleep(0.5)
            keyboard.press_and_release("ctrl+c")
            time.sleep(0.3)
            keyboard.press_and_release("esc")
            time.sleep(0.15)
            url = _clipboard_url()
            if url:
                log.info(f"URL captured with {combo}")
                try:
                    if backup:
                        pyperclip.copy(backup)
                except Exception:
                    pass
                return url
        except Exception as exc:
            log.debug(f"Capture combination {combo} failed: {exc}")
    return None


def capture_browser_url(log) -> tuple[str | None, str]:
    """Return (url, message)."""
    hwnd = find_browser_hwnd()

    # Ctrl+L / Ctrl+C is much faster than walking Firefox's huge UIA tree.
    if hwnd and keyboard is not None and pyperclip is not None:
        if activate_browser_window():
            url = _url_from_browser_keys(log)
            if url:
                return url, "URL captured from the browser"

    if hwnd:
        url = _uia_read_url(hwnd)
        if not url:
            time.sleep(0.2)
            url = _uia_read_url(hwnd)
        if url:
            return url, "URL captured from the browser address bar"

    if keyboard is None or pyperclip is None:
        fallback = _clipboard_url()
        if fallback:
            return fallback, "Browser automation is unavailable; used the URL in the clipboard"
        return None, (
            "Could not read the browser. Install 'keyboard' and 'pyperclip' "
            "or copy the link manually."
        )

    fallback = _clipboard_url()
    if fallback:
        return fallback, "Used the URL found in the clipboard"
    return None, "Could not read the address bar. Copy the link and paste it manually."


def capture_and_queue(manager, log) -> None:
    """Hotkey callback: capture the browser tab URL and add it to the queue."""
    url, message = capture_browser_url(log)
    if not url:
        manager.set_status(message)
        log.warn(message)
        return
    added, add_message = manager.add(url)
    manager.set_status(add_message)
    if added:
        log.info(f"Hotkey: {message} -> {url[:100]}")
    else:
        log.warn(f"Hotkey: {message} -> {url[:100]} ({add_message})")
