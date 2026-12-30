import json
import os
import pathlib
import tempfile
import unittest

from tests.test_update_flow import ROOT, run, shell_path


class BackupPolicySetupTests(unittest.TestCase):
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
        (self.project / "backup.sh").write_text("#!/bin/bash\nexit 0\n", encoding="utf-8")
        scripts = self.project / "scripts"
        scripts.mkdir()
        (scripts / "backup.sh").write_text("#!/bin/bash\nexit 0\n", encoding="utf-8")
        helper = (ROOT / "scripts" / "backup_schedule.sh").read_text(encoding="utf-8")
        (scripts / "backup_schedule.sh").write_text(
            helper.replace("/root/bouloulou", shell_path(self.project))
                  .replace("/var/log/backup.log", shell_path(self.root / "backup.log")),
            encoding="utf-8",
        )
        self.key_dir = self.root / "keys"
        self.key = self.key_dir / "backup.passphrase"
        self.calls = self.root / "calls"
        self.cron = self.root / "crontab"
        self.cron.write_text("")
        source = (ROOT / "scripts" / "setup_bot.sh").read_text(encoding="utf-8")
        source = source.replace('if [ "$EUID" -ne 0 ]; then', 'if false; then')
        source = source.replace("/root/bouloulou", shell_path(self.project))
        source = source.replace("/root/.config/bouloulou/backup.passphrase", shell_path(self.key))
        source = source.replace("/etc/systemd/system/bouloulou.service", shell_path(self.root / "bouloulou.service"))
        source = source.replace("/var/log/backup.log", shell_path(self.root / "backup.log"))
        self.script = self.root / "setup_bot.sh"
        self.script.write_text(source, encoding="utf-8")
        self.env = os.environ.copy()
        self.env["PATH"] = str(self.bin) + os.pathsep + self.env["PATH"]
        self.env["TEST_CALLS"] = shell_path(self.calls)
        self.env["TEST_CRON"] = shell_path(self.cron)
        for name in ("7z", "gpg"):
            self.write_command(name, "#!/bin/bash\nexit 0\n")
        self.write_command("python3", '#!/bin/bash\necho "$*" >> "$TEST_CALLS"\nexit 0\n')
        self.write_command("systemctl", '#!/bin/bash\necho "systemctl $*" >> "$TEST_CALLS"\nexit 0\n')
        self.write_command("crontab", """#!/bin/bash
if [ "$1" = "-l" ]; then cat "$TEST_CRON"; exit 0; fi
if [ "$1" = "-" ]; then cat > "$TEST_CRON"; exit 0; fi
exit 1
""")

    def write_command(self, name, contents):
        path = self.bin / name
        path.write_text(contents, encoding="utf-8")
        path.chmod(0o755)

    def launch(self, answers):
        inp = self.root / "input"
        inp.write_bytes("".join(f"{a}\n" for a in answers).encode())
        with inp.open("rb") as stdin:
            return run(["bash", shell_path(self.script)], self.root,
                       stdin=stdin, env=self.env, timeout=20)

    def test_choice_1_restricts_backup_to_listed_players(self):
        # lang, autostart, backup policy=1 (named players), name list
        result = self.launch(["1", "", "1", "alex, sam"])
        self.assertEqual(result.returncode, 0, result.stdout + result.stderr)
        calls = self.calls.read_text()
        self.assertIn("backup-policy", calls)
        self.assertIn("alex", calls)

    def test_choice_2_allows_everyone_explicitly(self):
        result = self.launch(["1", "", "2"])
        self.assertEqual(result.returncode, 0, result.stdout + result.stderr)
        self.assertIn("backup-policy ", self.calls.read_text())
        self.assertIn(" everyone", self.calls.read_text())

    def test_choice_3_denies_everyone(self):
        result = self.launch(["1", "", "3"])
        self.assertEqual(result.returncode, 0, result.stdout + result.stderr)
        self.assertIn("backup-policy ", self.calls.read_text())
        self.assertIn(" none", self.calls.read_text())


if __name__ == "__main__":
    unittest.main()
