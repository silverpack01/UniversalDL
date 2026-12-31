from __future__ import annotations

import re
import unittest

from tests.support import ROOT

UI_DIR = ROOT / "ui"


class UiContractTests(unittest.TestCase):
    @classmethod
    def setUpClass(cls):
        cls.html = (UI_DIR / "index.html").read_text(encoding="utf-8")
        cls.js = (UI_DIR / "app.js").read_text(encoding="utf-8")
        cls.css = (UI_DIR / "style.css").read_text(encoding="utf-8")
        cls.ids = set(re.findall(r'\bid="([^"]+)"', cls.html))

    def test_every_dollar_lookup_has_an_element(self):
        referenced = set(re.findall(r"\$\('([^']+)'\)", self.js))
        missing = sorted(referenced - self.ids)
        self.assertEqual(missing, [], f"app.js looks up missing HTML ids: {missing}")

    def test_removed_widgets_are_gone(self):
        # The version badge and the Components block were removed on purpose.
        for token in ("versionBadge", "settingsDeps", "renderDeps", "version-badge", ".deps", ".dep-row"):
            with self.subTest(token=token):
                self.assertNotIn(token, self.html + self.js + self.css)
        self.assertNotIn(">Components<", self.html)

    def test_window_title_is_clean(self):
        shell = (ROOT / "app" / "shell.py").read_text(encoding="utf-8")
        self.assertIn('setWindowTitle("UniversalDL")', shell)
        self.assertNotIn("setApplicationDisplayName", shell)
        self.assertIn("_set_dark_title_bar(self)", shell)

    def test_dark_theme_is_preserved(self):
        self.assertIn("color-scheme: dark", self.css)
        self.assertIn('content="dark"', self.html)
        self.assertIn("gradient", self.css)

    def test_icon_names_exist_in_sprite(self):
        symbols = set(re.findall(r'<symbol id="i-([^"]+)"', self.html))
        used = set(re.findall(r"icon\('([a-z-]+)'", self.js))
        missing = sorted(used - symbols)
        self.assertEqual(missing, [], f"icons not defined in sprite: {missing}")

    def test_literal_icon_uses_exist_in_sprite(self):
        used = set(re.findall(r'href="#i-([a-z-]+)"', self.html))
        symbols = set(re.findall(r'<symbol id="i-([^"]+)"', self.html))
        self.assertEqual(sorted(used - symbols), [])

    def test_text_files_are_clean_utf8(self):
        for path in (UI_DIR / "index.html", UI_DIR / "app.js", UI_DIR / "style.css"):
            with self.subTest(path=path.name):
                text = path.read_bytes().decode("utf-8")
                self.assertNotIn("\ufffd", text)


if __name__ == "__main__":
    unittest.main()
