from __future__ import annotations

import re
import unittest

from tests.support import ROOT
from app import __version__


class InstallerContractTests(unittest.TestCase):
    @classmethod
    def setUpClass(cls):
        cls.iss = (ROOT / "installer" / "UniversalDL.iss").read_text(encoding="utf-8")

    def test_version_matches_app(self):
        match = re.search(r'#define AppVersion "([^"]+)"', self.iss)
        self.assertIsNotNone(match)
        self.assertEqual(match.group(1), __version__)

    def test_stable_app_id(self):
        match = re.search(r'#define AppId "([^"]+)"', self.iss)
        self.assertIsNotNone(match)
        # A single, stable AppId is what makes Inno Setup upgrade in place.
        self.assertEqual(match.group(1), "{{7D8B7A34-6A2E-4F1E-9C43-2B7E3D5A1C90}")
        self.assertIn("AppId={#AppId}", self.iss)

    def test_upgrade_in_place_and_clean_close(self):
        self.assertIn("UsePreviousAppDir=yes", self.iss)
        self.assertIn("UsePreviousTasks=yes", self.iss)
        self.assertIn("UsePreviousGroup=yes", self.iss)
        self.assertIn("CloseApplications=yes", self.iss)
        self.assertIn("RestartApplications=no", self.iss)
        self.assertIn("DisableDirPage=auto", self.iss)

    def test_always_per_user_to_avoid_duplicate_installs(self):
        self.assertIn("PrivilegesRequired=lowest", self.iss)
        self.assertNotIn("PrivilegesRequiredOverridesAllowed", self.iss)


if __name__ == "__main__":
    unittest.main()
