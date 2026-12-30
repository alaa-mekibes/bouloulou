import pathlib
import tempfile
import unittest

from tests.test_update_flow import ROOT
from bot.server_settings import disable_default_pause


class ServerIdleSettingsTests(unittest.TestCase):
    def setUp(self):
        self.temp = tempfile.TemporaryDirectory()
        self.addCleanup(self.temp.cleanup)
        self.properties = pathlib.Path(self.temp.name) / "server.properties"

    def test_default_idle_pause_is_disabled_without_changing_other_settings(self):
        self.properties.write_text(
            "motd=Custom\npause-when-empty-seconds=60\nonline-mode=false\n",
            encoding="utf-8",
        )
        self.assertTrue(disable_default_pause(self.properties))
        self.assertEqual(self.properties.read_text(encoding="utf-8"),
                         "motd=Custom\npause-when-empty-seconds=-1\nonline-mode=false\n")
        self.assertFalse(disable_default_pause(self.properties))

    def test_custom_pause_value_is_preserved(self):
        self.properties.write_text("pause-when-empty-seconds=120\n", encoding="utf-8")
        self.assertFalse(disable_default_pause(self.properties))
        self.assertEqual(self.properties.read_text(encoding="utf-8"),
                         "pause-when-empty-seconds=120\n")

    def test_missing_or_symlinked_properties_are_not_modified(self):
        self.assertFalse(disable_default_pause(self.properties))
        outside = pathlib.Path(self.temp.name) / "outside"
        outside.write_text("pause-when-empty-seconds=60\n", encoding="utf-8")
        self.properties.symlink_to(outside)
        self.assertFalse(disable_default_pause(self.properties))
        self.assertEqual(outside.read_text(encoding="utf-8"),
                         "pause-when-empty-seconds=60\n")

    def test_new_server_compose_disables_idle_pause(self):
        source = (ROOT / "scripts" / "setup_server.sh").read_text(encoding="utf-8")
        self.assertIn('PAUSE_WHEN_EMPTY_SECONDS: "-1"', source)
