from __future__ import annotations

import json
import tempfile
import unittest
from pathlib import Path
from unittest import mock

from tests.support import ROOT, isolated_paths  # noqa: F401
from app import config as config_module
from app.config import (
    Config,
    hotkey_needs_key,
    load_config,
    normalize_hotkey,
)


class HotkeyHelperTests(unittest.TestCase):
    def test_normalize_hotkey(self):
        self.assertEqual(normalize_hotkey("Control + Alt + D"), "ctrl+alt+d")
        self.assertEqual(normalize_hotkey("Win+Shift+Z"), "windows+shift+z")
        self.assertEqual(normalize_hotkey("cmd+option+space"), "windows+alt+space")
        self.assertEqual(normalize_hotkey("  "), "")

    def test_hotkey_needs_key(self):
        self.assertTrue(hotkey_needs_key("ctrl+alt"))
        self.assertTrue(hotkey_needs_key("ctrl"))
        self.assertFalse(hotkey_needs_key("ctrl+alt+d"))
        self.assertFalse(hotkey_needs_key(""))
        self.assertTrue(hotkey_needs_key("ctrl+alt+ctrl"))


class ConfigCoercionTests(unittest.TestCase):
    def test_from_dict_coerces_strings(self):
        with isolated_paths() as tmp:
            cfg = Config.from_dict(
                {
                    "output_dir": f"  {tmp / 'videos'}  ",
                    "max_concurrent": "3",
                    "default_quality": "720",
                    "retry_attempts": "not-a-number",
                    "segments_concurrent": "4.0",
                    "browser_for_cookies": " firefox ",
                    "enable_adult": "false",
                    "adult_confirmed": "true",
                    "queue_persistence": "0",
                    "prefer_h264": "yes",
                    "autoplay": "off",
                    "keep_original_format": "no",
                    "hotkey": "Control + Alt + D",
                    "speed_limit": "  5M  ",
                }
            )
            self.assertEqual(cfg.output_dir, str(tmp / "videos"))
            self.assertTrue((tmp / "videos").is_dir())
            self.assertEqual(cfg.max_concurrent, 3)
            self.assertEqual(cfg.default_quality, 720)
            self.assertEqual(cfg.retry_attempts, 3)
            self.assertEqual(cfg.segments_concurrent, 4)
            self.assertEqual(cfg.browser_for_cookies, "firefox")
            self.assertIs(cfg.enable_adult, False)
            self.assertIs(cfg.adult_confirmed, True)
            self.assertIs(cfg.queue_persistence, False)
            self.assertIs(cfg.prefer_h264, True)
            self.assertIs(cfg.autoplay, False)
            self.assertIs(cfg.keep_original_format, False)
            self.assertEqual(cfg.hotkey, "ctrl+alt+d")
            self.assertEqual(cfg.speed_limit, "5M")

    def test_invalid_values_fall_back_and_clamp(self):
        with isolated_paths() as tmp:
            cfg = Config.from_dict(
                {
                    "output_dir": str(tmp / "out"),
                    "max_concurrent": "abc",
                    "segments_concurrent": None,
                    "default_quality": 999,
                    "retry_attempts": "also-bad",
                    "browser_for_cookies": "internet explorer",
                    "enable_adult": "maybe",
                    "prefer_h264": "perhaps",
                }
            )
            self.assertEqual(cfg.max_concurrent, 2)
            self.assertEqual(cfg.segments_concurrent, 4)
            self.assertEqual(cfg.default_quality, 1080)
            self.assertEqual(cfg.retry_attempts, 3)
            self.assertEqual(cfg.browser_for_cookies, "")
            self.assertIs(cfg.enable_adult, False)
            self.assertIs(cfg.prefer_h264, True)

    def test_numeric_clamping(self):
        with isolated_paths() as tmp:
            cfg = Config.from_dict(
                {
                    "output_dir": str(tmp / "out"),
                    "max_concurrent": 99,
                    "segments_concurrent": 0,
                    "retry_attempts": 100,
                    "default_quality": 123,
                }
            )
            self.assertEqual(cfg.max_concurrent, 8)
            self.assertEqual(cfg.segments_concurrent, 1)
            self.assertEqual(cfg.retry_attempts, 10)
            self.assertEqual(cfg.default_quality, 1080)

    def test_adult_requires_confirmation(self):
        with isolated_paths() as tmp:
            out = str(tmp / "out")
            cfg = Config.from_dict({"output_dir": out, "enable_adult": "true"})
            self.assertIs(cfg.enable_adult, False)
            self.assertIs(cfg.adult_confirmed, False)

            cfg = Config.from_dict(
                {
                    "output_dir": out,
                    "enable_adult": "true",
                    "adult_confirmed": "true",
                }
            )
            self.assertIs(cfg.enable_adult, True)
            self.assertIs(cfg.adult_confirmed, True)

            cfg = Config.from_dict(
                {
                    "output_dir": out,
                    "enable_adult": "true",
                    "adult_confirmed": "false",
                }
            )
            self.assertIs(cfg.enable_adult, False)

    def test_legacy_hanime_flag_migrates(self):
        with isolated_paths() as tmp:
            cfg = Config.from_dict(
                {"output_dir": str(tmp / "out"), "enable_hanime": True}
            )
            self.assertIs(cfg.enable_adult, True)
            self.assertIs(cfg.adult_confirmed, True)
            self.assertNotIn("enable_hanime", cfg.as_dict())

    def test_bool_field_strings_in_validate(self):
        cfg = Config(
            output_dir=str(Path(tempfile.gettempdir()) / "udl_cfg_test"),
            enable_adult="false",
            adult_confirmed="true",
            prefer_h264="0",
        )
        cfg.validate()
        self.assertIs(cfg.enable_adult, False)
        self.assertIs(cfg.adult_confirmed, True)
        self.assertIs(cfg.prefer_h264, False)

    def test_default_output_dir_and_cookies_warning(self):
        with isolated_paths() as tmp:
            fallback = tmp / "fallback-out"
            missing = tmp / "missing-cookies.txt"
            with mock.patch.object(
                config_module, "default_output_dir", return_value=fallback
            ):
                cfg = Config.from_dict(
                    {"output_dir": "", "cookies_file": str(missing)}
                )
            self.assertEqual(cfg.output_dir, str(fallback))
            self.assertTrue(fallback.is_dir())
            self.assertTrue(any("does not exist" in w for w in cfg._warnings))
            self.assertIn("cookies.txt", " ".join(cfg._warnings))
            self.assertEqual(cfg.cookies_file, str(missing))

    def test_unknown_keys_ignored(self):
        with isolated_paths() as tmp:
            cfg = Config.from_dict(
                {
                    "output_dir": str(tmp / "out"),
                    "not_a_field": "value",
                    "_warnings": ["hack"],
                }
            )
            self.assertNotIn("not_a_field", cfg.as_dict())
            self.assertNotIn("_warnings", cfg.as_dict())
            self.assertIsInstance(cfg._warnings, list)


class ConfigUpdateTests(unittest.TestCase):
    def test_update_coerces_and_warns_about_hotkey(self):
        with isolated_paths() as tmp:
            cfg = Config.from_dict({"output_dir": str(tmp / "out")})
            warnings = cfg.update(
                {
                    "max_concurrent": "4",
                    "prefer_h264": "false",
                    "hotkey": "ctrl+alt",
                    "enable_adult": "true",
                    "adult_confirmed": "false",
                    "unknown": "ignored",
                }
            )
            self.assertEqual(cfg.max_concurrent, 4)
            self.assertIs(cfg.prefer_h264, False)
            self.assertEqual(cfg.hotkey, "ctrl+alt+d")
            self.assertIs(cfg.enable_adult, False)
            self.assertTrue(any("hotkey needs a normal key" in w for w in warnings))

            saved = json.loads((tmp / "config.json").read_text(encoding="utf-8"))
            self.assertEqual(saved["max_concurrent"], 4)
            self.assertIs(saved["prefer_h264"], False)
            self.assertEqual(saved["hotkey"], "ctrl+alt+d")
            self.assertIs(saved["enable_adult"], False)

            reloaded = load_config()
            self.assertEqual(reloaded.max_concurrent, 4)
            self.assertIs(reloaded.prefer_h264, False)
            self.assertEqual(reloaded.hotkey, "ctrl+alt+d")

    def test_update_invalid_keeps_current_valid_values(self):
        with isolated_paths() as tmp:
            cfg = Config.from_dict(
                {"output_dir": str(tmp / "out"), "max_concurrent": 5}
            )
            cfg.update({"max_concurrent": "garbage"})
            self.assertEqual(cfg.max_concurrent, 5)
            cfg.update({"max_concurrent": 99, "segments_concurrent": 0})
            self.assertEqual(cfg.max_concurrent, 8)
            self.assertEqual(cfg.segments_concurrent, 1)
            cfg.update({"default_quality": 1234, "retry_attempts": 100})
            self.assertEqual(cfg.default_quality, 1080)
            self.assertEqual(cfg.retry_attempts, 10)
            cfg.update({"speed_limit": "   "})
            self.assertEqual(cfg.speed_limit, "")

    def test_update_enable_adult_requires_confirmation(self):
        with isolated_paths() as tmp:
            cfg = Config.from_dict({"output_dir": str(tmp / "out")})
            cfg.update({"enable_adult": True, "adult_confirmed": False})
            self.assertIs(cfg.enable_adult, False)
            cfg.update({"enable_adult": True, "adult_confirmed": True})
            self.assertIs(cfg.enable_adult, True)
            cfg.update({"enable_adult": "false"})
            self.assertIs(cfg.enable_adult, False)


if __name__ == "__main__":
    unittest.main()
