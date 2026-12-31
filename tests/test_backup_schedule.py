import os
import pathlib
import tempfile
import unittest

from tests.test_update_flow import ROOT, run, shell_path


class BackupScheduleSetupTests(unittest.TestCase):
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
        scripts_dir = self.project / "scripts"
        scripts_dir.mkdir()
        (scripts_dir / "backup.sh").write_text("#!/bin/bash\nexit 0\n", encoding="utf-8")
        helper = (ROOT / "scripts" / "backup_schedule.sh").read_text(encoding="utf-8")
        (scripts_dir / "backup_schedule.sh").write_text(
            helper.replace("/root/bouloulou", shell_path(self.project))
                  .replace("/var/log/backup.log", shell_path(self.root / "backup.log")),
            encoding="utf-8",
        )
        self.key_dir = self.root / "keys"
        self.key = self.key_dir / "backup.passphrase"
        self.calls = self.root / "calls"
        self.cron = self.root / "crontab"
        self.cron.write_text(
            f"0 7 * * * /bin/bash {shell_path(self.project)}/backup.sh >> /var/log/backup.log 2>&1\n"
            f"0 7 * * * /bin/bash {shell_path(scripts_dir)}/backup.sh >> /var/log/backup.log 2>&1\n"
            "* * * * * /usr/bin/other\n"
        )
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
        self.write_command("python3", '#!/bin/bash\necho configure >> "$TEST_CALLS"\nexit 0\n')
        self.write_command("systemctl", '#!/bin/bash\necho "systemctl $*" >> "$TEST_CALLS"\nexit 0\n')
        self.write_command("crontab", """#!/bin/bash
echo "crontab $*" >> "$TEST_CALLS"
if [ "$1" = "-l" ]; then
  cat "$TEST_CRON"
  exit 0
fi
if [ "$1" = "-" ]; then
  cat > "$TEST_CRON"
  exit 0
fi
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

    def cron_lines(self):
        return [l for l in self.cron.read_text().splitlines() if l.strip()]

    def set_schedule(self, choice):
        return run(["bash", shell_path(self.project / "scripts" / "backup_schedule.sh"),
                    "set", choice], self.root, env=self.env)

    def show_schedule(self):
        return run(["bash", shell_path(self.project / "scripts" / "backup_schedule.sh"),
                    "show"], self.root, env=self.env)

    def test_show_reports_readable_current_schedule(self):
        result = self.show_schedule()
        self.assertEqual(result.returncode, 0, result.stdout + result.stderr)
        self.assertEqual(result.stdout.strip(),
                         "Current schedule: Daily at 07:00")

    def test_set_preserves_unrelated_cron_entry_mentioning_backup_path(self):
        unrelated = f"15 12 * * * echo {shell_path(self.project / 'scripts' / 'backup.sh')}"
        self.cron.write_text(unrelated + "\n" + self.cron.read_text(),
                             encoding="utf-8")
        result = self.set_schedule("4")
        self.assertEqual(result.returncode, 0, result.stdout + result.stderr)
        self.assertIn(unrelated, self.cron_lines())

    def test_show_reports_weekly_monthly_and_disabled(self):
        backup_script = shell_path(self.project / "scripts" / "backup.sh")
        for spec, label in (
            ("0 7 * * 0", "Weekly on Sunday at 07:00"),
            ("0 7 1 * *", "Monthly on day 1 at 07:00"),
        ):
            with self.subTest(spec=spec):
                self.cron.write_text(
                    f"{spec} /bin/bash {backup_script} >> /var/log/backup.log 2>&1\n",
                    encoding="utf-8",
                )
                result = self.show_schedule()
                self.assertEqual(result.returncode, 0,
                                 result.stdout + result.stderr)
                self.assertEqual(result.stdout.strip(),
                                 f"Current schedule: {label}")

        self.cron.write_text("* * * * * /usr/bin/other\n", encoding="utf-8")
        result = self.show_schedule()
        self.assertEqual(result.returncode, 0, result.stdout + result.stderr)
        self.assertEqual(result.stdout.strip(), "Current schedule: Disabled")

    def test_setup_preserves_existing_schedule_without_prompt(self):
        result = self.launch(["1", "", "3"])
        self.assertEqual(result.returncode, 0, result.stdout + result.stderr)
        lines = self.cron_lines()
        backup_lines = [l for l in lines if "backup.sh" in l]
        self.assertEqual(len(backup_lines), 2)
        self.assertTrue(backup_lines[0].startswith("0 7 * * * "))
        self.assertIn("* * * * * /usr/bin/other", lines)

    def test_first_setup_defaults_daily_when_no_cron_job(self):
        self.cron.write_text("* * * * * /usr/bin/other\n", encoding="utf-8")
        result = self.launch(["1", "", "3"])
        self.assertEqual(result.returncode, 0, result.stdout + result.stderr)
        self.assertTrue(any(line.startswith("0 7 * * * ") for line in self.cron_lines()))

    def test_reconfigure_preserves_disabled_backups(self):
        (self.project / ".telegram.env").write_text("BOT_TOKEN=old\n", encoding="utf-8")
        self.cron.write_text("* * * * * /usr/bin/other\n", encoding="utf-8")
        result = self.launch(["1", "", "3"])
        self.assertEqual(result.returncode, 0, result.stdout + result.stderr)
        self.assertEqual(self.cron_lines(), ["* * * * * /usr/bin/other"])

    def test_menu_weekly_schedule_replaces_existing_daily(self):
        result = self.set_schedule("2")
        self.assertEqual(result.returncode, 0, result.stdout + result.stderr)
        backup_lines = [l for l in self.cron_lines() if "backup.sh" in l]
        self.assertEqual(len(backup_lines), 1)
        self.assertTrue(backup_lines[0].startswith("0 7 * * 0 "))

    def test_menu_monthly_schedule_replaces_existing_daily(self):
        result = self.set_schedule("3")
        self.assertEqual(result.returncode, 0, result.stdout + result.stderr)
        backup_lines = [l for l in self.cron_lines() if "backup.sh" in l]
        self.assertEqual(len(backup_lines), 1)
        self.assertTrue(backup_lines[0].startswith("0 7 1 * * "))

    def test_menu_never_schedule_removes_existing_backup_job(self):
        result = self.set_schedule("4")
        self.assertEqual(result.returncode, 0, result.stdout + result.stderr)
        backup_lines = [l for l in self.cron_lines() if "backup.sh" in l]
        self.assertEqual(backup_lines, [])
        self.assertIn("* * * * * /usr/bin/other", self.cron_lines())


if __name__ == "__main__":
    unittest.main()
