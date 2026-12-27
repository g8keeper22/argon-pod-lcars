import unittest
from pathlib import Path
from tempfile import TemporaryDirectory
from unittest.mock import patch
import json

from tests.fixture import install_config
install_config()
import settings_store
import selftest


class PreflightTests(unittest.TestCase):
    def setUp(self):
        self.folder = self.enterContext(TemporaryDirectory())
        self.path = Path(self.folder) / "user_settings.json"
        self.enterContext(patch.object(settings_store, "_PATH", self.path))

    def test_render_and_settings(self):
        selftest.run()
        self.assertFalse(self.path.exists())

    def test_keep_custom_settings(self):
        self.path.write_text('{"extra":true, "brightness_default":0.65, "carousel_interval_sec":55}')
        self.path.chmod(0o600)
        prefs = settings_store.load(strict=True)
        self.assertEqual(prefs["brightness_default"], .65)
        prefs["time_format_12h"] = False
        self.assertTrue(settings_store.save(prefs))
        self.assertEqual(json.loads(self.path.read_text()), dict(prefs, extra=True))
        self.assertEqual(self.path.stat().st_mode & 0o777, 0o600)

    def test_invalid_settings_fail_preflight(self):
        for text in ('{"bad":', '{"carousel_interval_sec":0}', '{"time_format_12h":"no"}'):
            self.path.write_text(text)
            with self.assertRaises(ValueError):
                settings_store.load(strict=True)

    def test_interrupted_save_keeps_original(self):
        self.path.write_text('{"carousel_interval_sec":40}')
        with patch.object(settings_store.os, "replace", side_effect=OSError()):
            self.assertFalse(settings_store.save({"carousel_interval_sec":50}))
        self.assertEqual(json.loads(self.path.read_text()), {"carousel_interval_sec":40})
        self.assertEqual(len(list(Path(self.folder).iterdir())), 1)
