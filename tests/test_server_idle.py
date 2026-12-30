import os
import pathlib
import stat
import tempfile
import unittest
from unittest import mock

from tests.test_update_flow import ROOT
from bot import server_settings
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

    def test_rewrite_preserves_file_owner_and_mode(self):
        self.properties.write_text("pause-when-empty-seconds=60\n", encoding="utf-8")
        self.properties.chmod(0o640)
        before = self.properties.stat()
        with mock.patch.object(
                server_settings.os, "fchown", wraps=os.fchown) as fchown:
            self.assertTrue(disable_default_pause(self.properties))
        after = self.properties.stat()
        self.assertEqual((after.st_uid, after.st_gid),
                         (before.st_uid, before.st_gid))
        self.assertEqual(stat.S_IMODE(after.st_mode), 0o640)
        fchown.assert_called_once()
        self.assertEqual(fchown.call_args.args[1:],
                         (before.st_uid, before.st_gid))

    def test_owner_preservation_failure_leaves_original_unchanged(self):
        original = "pause-when-empty-seconds=60\n"
        self.properties.write_text(original, encoding="utf-8")
        with mock.patch.object(
                server_settings.os, "fchown",
                side_effect=PermissionError("denied")):
            with self.assertRaises(PermissionError):
                disable_default_pause(self.properties)
        self.assertEqual(self.properties.read_text(encoding="utf-8"), original)

    def test_new_server_compose_disables_idle_pause(self):
        source = (ROOT / "scripts" / "setup_server.sh").read_text(encoding="utf-8")
        self.assertIn('PAUSE_WHEN_EMPTY_SECONDS: "-1"', source)
