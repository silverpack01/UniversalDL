from __future__ import annotations

import unittest
from unittest import mock

from tests.support import SilentLog
from app import hotkey


class ParseComboTests(unittest.TestCase):
    def test_valid_combos(self):
        self.assertEqual(
            hotkey.parse_combo("ctrl+alt+d"),
            (hotkey.MOD_CONTROL | hotkey.MOD_ALT, ord("D")),
        )
        self.assertEqual(
            hotkey.parse_combo("Control + Shift + Space"),
            (hotkey.MOD_CONTROL | hotkey.MOD_SHIFT, 0x20),
        )
        self.assertEqual(
            hotkey.parse_combo("win+shift+z"),
            (hotkey.MOD_WIN | hotkey.MOD_SHIFT, ord("Z")),
        )
        self.assertEqual(hotkey.parse_combo("f5"), (0, 0x74))
        self.assertEqual(hotkey.parse_combo("ctrl+alt+backtick"), (hotkey.MOD_CONTROL | hotkey.MOD_ALT, 0xC0))
        self.assertEqual(hotkey.parse_combo("alt+3"), (hotkey.MOD_ALT, ord("3")))

    def test_invalid_combos(self):
        for combo in (
            "",
            "ctrl",
            "ctrl+alt",
            "ctrl+alt+unknown",
            "ctrl+a+b",
            "ctrl+",
            "ctrl+alt+ctrl",
        ):
            with self.subTest(combo=combo):
                self.assertIsNone(hotkey.parse_combo(combo))


class HotkeyListenerGuardTests(unittest.TestCase):
    def test_modifier_only_combo_warns_without_native_registration(self):
        cfg = type("Cfg", (), {"hotkey": "ctrl+alt"})()
        log = SilentLog()
        listener = hotkey.HotkeyListener(cfg, lambda: None, log)
        with mock.patch.object(hotkey, "_NativeHotkey") as native_cls:
            listener.start()
        native_cls.assert_not_called()
        self.assertIsNone(listener._native)
        self.assertIsNone(listener._handle)
        self.assertTrue(any("needs a normal key" in m for m in log.messages("WARN")))

    def test_empty_hotkey_disables_capture(self):
        cfg = type("Cfg", (), {"hotkey": ""})()
        log = SilentLog()
        listener = hotkey.HotkeyListener(cfg, lambda: None, log)
        with mock.patch.object(hotkey, "_NativeHotkey") as native_cls:
            listener.start()
        native_cls.assert_not_called()
        self.assertTrue(any("disabled" in m for m in log.messages("INFO")))


if __name__ == "__main__":
    unittest.main()
