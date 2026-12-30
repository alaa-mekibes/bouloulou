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
        self.env["TEST_CALLS"] = shell_path(self.calls)
        self.write_command("python3", '#!/bin/bash\necho configure >> "$TEST_CALLS"\nexit 1\n')
        self.write_command("apt-get", '#!/bin/bash\necho apt-get >> "$TEST_CALLS"\nexit 1\n')

    def write_command(self, name, contents):
        path = self.bin / name
        path.write_text(contents, encoding="utf-8")
        path.chmod(0o755)

    def launch(self):
        choice = self.root / "choice"
        choice.write_bytes(b"1\n")
        with choice.open("rb") as stdin:
            return run(["bash", shell_path(self.script)], self.root,
                       stdin=stdin, env=self.env, timeout=15)

    def test_bot_setup_requires_no_backup_tools_or_key(self):
        self.write_command("gpg", "#!/bin/bash\nexit 3\n")
        result = self.launch()
        self.assertNotEqual(result.returncode, 0)
        self.assertEqual(self.calls.read_text(), "configure\n")
        self.assertFalse(self.key_dir.exists())

    def test_existing_backup_key_is_left_untouched(self):
        self.key_dir.mkdir()
        self.key.write_bytes(b"old-backup-key\n")
        result = self.launch()
        self.assertNotEqual(result.returncode, 0)
        self.assertEqual(self.calls.read_text(), "configure\n")
        self.assertEqual(self.key.read_bytes(), b"old-backup-key\n")


if __name__ == "__main__":
    unittest.main()
