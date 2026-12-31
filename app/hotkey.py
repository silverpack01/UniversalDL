"""Global hotkey that captures the current browser tab.

Windows has a native, admin-free way to register a global hotkey
(``RegisterHotKey``).  It is more reliable than a low-level keyboard hook:
security software often blocks hooks, and hooks can miss keys while the app
is busy.  The native path is used first; the ``keyboard`` package is only a
fallback for non-Windows or when Windows refuses the combination.
"""

from __future__ import annotations

import ctypes
import ctypes.wintypes
import os
import re
import threading
from typing import Callable

from .capture import MODIFIER_KEYS
from .config import Config
from .logbus import LogBus

try:
    import keyboard
except Exception:  # pragma: no cover
    keyboard = None


WM_HOTKEY = 0x0312
WM_QUIT = 0x0012

MOD_ALT = 0x0001
MOD_CONTROL = 0x0002
MOD_SHIFT = 0x0004
MOD_WIN = 0x0008
MOD_NOREPEAT = 0x4000

_MODIFIERS = {
    "ctrl": MOD_CONTROL,
    "control": MOD_CONTROL,
    "alt": MOD_ALT,
    "shift": MOD_SHIFT,
    "win": MOD_WIN,
    "windows": MOD_WIN,
    "cmd": MOD_WIN,
    "meta": MOD_WIN,
    "super": MOD_WIN,
}

_KEYS = {
    "space": 0x20,
    "tab": 0x09,
    "enter": 0x0D,
    "return": 0x0D,
    "esc": 0x1B,
    "escape": 0x1B,
    "backspace": 0x08,
    "delete": 0x2E,
    "del": 0x2E,
    "insert": 0x2D,
    "ins": 0x2D,
    "home": 0x24,
    "end": 0x23,
    "pageup": 0x21,
    "pgup": 0x21,
    "pagedown": 0x22,
    "pgdn": 0x22,
    "left": 0x25,
    "up": 0x26,
    "right": 0x27,
    "down": 0x28,
    "minus": 0xBD,
    "equal": 0xBB,
    "plus": 0xBB,
    "comma": 0xBC,
    "period": 0xBE,
    "dot": 0xBE,
    "slash": 0xBF,
    "backslash": 0xDC,
    "semicolon": 0xBA,
    "quote": 0xDE,
    "grave": 0xC0,
    "backtick": 0xC0,
}


def _virtual_key(name: str) -> int | None:
    name = name.strip().lower()
    if name in _KEYS:
        return _KEYS[name]
    if len(name) == 1:
        char = name.upper()
        if "A" <= char <= "Z" or "0" <= char <= "9":
            return ord(char)
        try:
            result = ctypes.windll.user32.VkKeyScanW(ord(char))
            if result != -1:
                return result & 0xFF
        except Exception:
            pass
    match = re.fullmatch(r"f([1-9]|1[0-9]|2[0-4])", name)
    if match:
        return 0x70 + int(match.group(1)) - 1
    return None


def parse_combo(combo: str) -> tuple[int, int] | None:
    """Return (modifiers, virtual_key), or None when the combo is invalid."""
    parts = [part.strip().lower() for part in (combo or "").split("+") if part.strip()]
    if not parts:
        return None
    modifiers = 0
    key = None
    for part in parts:
        if part in _MODIFIERS:
            modifiers |= _MODIFIERS[part]
            continue
        if key is not None:
            return None
        key = _virtual_key(part)
        if key is None:
            return None
    if key is None:
        return None
    return modifiers, key


class _NativeHotkey:
    """RegisterHotKey + message loop on a dedicated thread."""

    _next_id = 0xB100

    def __init__(self, callback: Callable[[], None], log: LogBus) -> None:
        self.callback = callback
        self.log = log
        self._thread: threading.Thread | None = None
        self._thread_id: int | None = None
        self._stop = threading.Event()
        self._ready = threading.Event()
        self._ok = False
        self._error = ""
        self._id = _NativeHotkey._next_id
        _NativeHotkey._next_id += 1

    def start(self, combo: str) -> tuple[bool, str]:
        parsed = parse_combo(combo)
        if not parsed:
            return False, f"Invalid hotkey '{combo}'"
        modifiers, key = parsed
        self._stop.clear()
        self._ready.clear()
        self._ok = False
        self._error = ""
        self._thread = threading.Thread(
            target=self._loop,
            args=(modifiers, key),
            name="udl-hotkey",
            daemon=True,
        )
        self._thread.start()
        self._ready.wait(2.0)
        return self._ok, self._error

    def _loop(self, modifiers: int, key: int) -> None:
        try:
            # use_last_error makes ctypes.get_last_error() return the error
            # from RegisterHotKey itself instead of a stale value.
            user32 = ctypes.WinDLL("user32", use_last_error=True)
            kernel32 = ctypes.WinDLL("kernel32", use_last_error=True)
        except Exception:  # pragma: no cover - non-Windows
            user32 = ctypes.windll.user32
            kernel32 = ctypes.windll.kernel32
        self._thread_id = kernel32.GetCurrentThreadId()
        try:
            if not user32.RegisterHotKey(
                None, self._id, modifiers | MOD_NOREPEAT, key
            ):
                error = ctypes.get_last_error() or ctypes.GetLastError()
                self._error = f"Windows refused the hotkey (error {error})"
                self._ready.set()
                return
            self._ok = True
            self._ready.set()
            msg = ctypes.wintypes.MSG()
            while not self._stop.is_set():
                result = user32.GetMessageW(ctypes.byref(msg), None, 0, 0)
                if result == 0 or result == -1:
                    break
                if msg.message == WM_HOTKEY:
                    self._fire()
        except Exception as exc:  # pragma: no cover - defensive
            self._error = str(exc)
            self._ready.set()
        finally:
            if self._ok:
                try:
                    user32.UnregisterHotKey(None, self._id)
                except Exception:
                    pass
            self._ok = False

    def _fire(self) -> None:
        # Never run the capture inside the message loop: it can take seconds.
        threading.Thread(target=self.callback, name="udl-capture", daemon=True).start()

    def stop(self) -> None:
        self._stop.set()
        thread_id = self._thread_id
        if thread_id:
            try:
                ctypes.windll.user32.PostThreadMessageW(thread_id, WM_QUIT, 0, 0)
            except Exception:
                pass
        thread = self._thread
        if thread and thread.is_alive():
            thread.join(timeout=1.5)
        self._thread = None
        self._thread_id = None


class HotkeyListener:
    def __init__(self, cfg: Config, callback: Callable[[], None], log: LogBus) -> None:
        self.cfg = cfg
        self.callback = callback
        self.log = log
        self._handle = None
        self._native: _NativeHotkey | None = None
        self._lock = threading.Lock()

    def start(self) -> None:
        combo = (self.cfg.hotkey or "").strip().lower()
        if not combo:
            self.log.info("Global hotkey is disabled in Settings")
            return
        parts = [part.strip() for part in combo.split("+") if part.strip()]
        if not parts or all(part in MODIFIER_KEYS for part in parts):
            self.log.warn(
                "Hotkey needs a normal key too (for example ctrl+alt+d); "
                "the default ctrl+alt+d is active"
            )
            return

        if os.name == "nt":
            self._native = _NativeHotkey(self._trigger, self.log)
            ok, error = self._native.start(combo)
            if ok:
                self.log.info(f"Global capture hotkey active: {combo}")
                return
            self.log.warn(f"Native hotkey failed: {error}; trying the keyboard library")
            self._native = None

        if keyboard is None:
            self.log.warn("The 'keyboard' package is missing, global hotkey is disabled")
            return
        try:
            # Do not trigger on release: some low-level hooks miss the release
            # event when another app grabs focus.  _trigger moves the work to
            # its own thread, so the hook never blocks.
            self._handle = keyboard.add_hotkey(
                combo, self._trigger, suppress=False
            )
            self.log.info(f"Global capture hotkey active: {combo}")
        except Exception as exc:
            self.log.warn(f"Could not register hotkey '{combo}': {exc}")

    def _trigger(self) -> None:
        if not self._lock.acquire(blocking=False):
            return

        def run() -> None:
            com_ready = False
            try:
                if os.name == "nt":
                    try:
                        ctypes.windll.ole32.CoInitialize(None)
                        com_ready = True
                    except Exception:
                        pass
                self.log.info("Global hotkey pressed")
                self.callback()
            except Exception as exc:  # pragma: no cover - defensive
                self.log.error(f"Hotkey handler failed: {exc}")
            finally:
                if com_ready:
                    try:
                        ctypes.windll.ole32.CoUninitialize()
                    except Exception:
                        pass
                self._lock.release()

        threading.Thread(target=run, name="udl-hotkey-callback", daemon=True).start()

    def stop(self) -> None:
        if self._native is not None:
            self._native.stop()
            self._native = None
        if self._handle is not None and keyboard is not None:
            try:
                keyboard.remove_hotkey(self._handle)
            except Exception:
                pass
            self._handle = None

    def update(self, combo: str) -> None:
        self.stop()
        self.cfg.hotkey = combo
        self.start()
