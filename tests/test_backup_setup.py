import os
import pathlib
import tempfile
import unittest

from tests.test_update_flow import ROOT, run, shell_path


class BackupSetupTests(unittest.TestCase):
    def setUp(self):
        self.temp = tempfile.TemporaryDirectory()
        self.addCleanup(self.temp.cleanup)
        self.root = pathlib.Path(self.temp.name)
        self.bin = self.root / "bin"
        self.bin.mkdir()
        self.project = self.root / "bouloulou"
        lang = self.project / "language" / "en"
        lang.mkdir(parents=True)
        (lang / "texts.json").write_text("{}")
        (lang / "responses.json").write_text("{}")
        self.key_dir = self.root / "keys"
        self.key = self.key_dir / "backup.passphrase"
        self.calls = self.root / "calls"
        self.calls.write_text("", encoding="utf-8")
        source = (ROOT / "scripts" / "setup_bot.sh").read_text(encoding="utf-8")
        source = source.replace('if [ "$EUID" -ne 0 ]; then', 'if false; then')
        source = source.replace("/root/bouloulou", shell_path(self.project))
        source = source.replace("/root/.config/bouloulou/backup.passphrase", shell_path(self.key))
        self.script = self.root / "setup_bot.sh"
        self.script.write_text(source, encoding="utf-8")
        self.env = os.environ.copy()
        self.env["PATH"] = str(self.bin) + os.pathsep + self.env["PATH"]
        self.env["TEST_BIN"] = shell_path(self.bin)
        self.env["TEST_CALLS"] = shell_path(self.calls)
        self.write_command("python3", '#!/bin/bash\necho configure >> "$TEST_CALLS"\nexit 1\n')
        self.write_command("apt-get", '#!/bin/bash\necho apt-get >> "$TEST_CALLS"\nexit 1\n')
        self.write_command("7z", "#!/bin/bash\nexit 0\n")
        self.write_command("gpg", "#!/bin/bash\nexit 0\n")

    def write_command(self, name, contents):
        path = self.bin / name
        path.write_text(contents, encoding="utf-8")
        path.chmod(0o755)

    def launch(self, **env):
        choice = self.root / "choice"
        choice.write_bytes(b"1\n")
        with choice.open("rb") as stdin:
            return run(["bash", shell_path(self.script)], self.root,
                       stdin=stdin, env={**self.env, **env}, timeout=15)

    def test_missing_archive_tool_does_not_block_bot_setup(self):
        (self.bin / "7z").unlink()
        result = self.launch()
        self.assertNotEqual(result.returncode, 0)
        self.assertEqual(self.calls.read_text(), "configure\n")
        self.assertTrue(self.key.is_file())
        self.assertNotIn("apt-get", self.calls.read_text())

    def test_missing_gpg_does_not_block_bot_setup(self):
        (self.bin / "gpg").unlink()
        result = self.launch()
        self.assertNotEqual(result.returncode, 0)
        self.assertEqual(self.calls.read_text(), "configure\n")
        self.assertTrue(self.key.is_file())
        self.assertNotIn("apt-get", self.calls.read_text())

    def test_present_tools_provision_key_without_installing(self):
        result = self.launch()
        self.assertNotEqual(result.returncode, 0)
        self.assertEqual(self.calls.read_text(), "configure\n")
        self.assertTrue(self.key.is_file())
        self.assertNotIn(self.key.read_text().strip(), result.stdout)

    def test_existing_key_is_not_replaced(self):
        self.key_dir.mkdir(mode=0o700)
        self.key.write_bytes(b"do-not-change\n")
        self.key.chmod(0o600)
        result = self.launch()
        self.assertNotEqual(result.returncode, 0)
        self.assertEqual(self.key.read_bytes(), b"do-not-change\n")
        self.assertIn("configure", self.calls.read_text())

    @unittest.skipUnless(os.name == "posix", "requires POSIX file modes")
    def test_insecure_existing_key_is_rejected_without_replacement(self):
        self.key_dir.mkdir(mode=0o700)
        self.key.write_bytes(b"do-not-change\n")
        self.key.chmod(0o644)
        result = self.launch()
        self.assertNotEqual(result.returncode, 0)
        self.assertIn("insecure", (result.stdout + result.stderr).lower())
        self.assertEqual(self.key.read_bytes(), b"do-not-change\n")
        self.assertNotIn("configure", self.calls.read_text())

    @unittest.skipUnless(os.name == "posix", "requires POSIX symlinks")
    def test_symlinked_key_directory_is_rejected(self):
        target = self.root / "elsewhere"
        target.mkdir(mode=0o700)
        self.key_dir.symlink_to(target, target_is_directory=True)
        result = self.launch()
        self.assertNotEqual(result.returncode, 0)
        self.assertFalse((target / "backup.passphrase").exists())
        self.assertNotIn("configure", self.calls.read_text())

    @unittest.skipUnless(os.name == "posix", "requires POSIX file modes")
    def test_new_key_and_directory_are_private(self):
        self.launch()
        self.assertEqual(self.key.stat().st_mode & 0o777, 0o600)
        self.assertEqual(self.key_dir.stat().st_mode & 0o777, 0o700)

