import os
import pathlib
import shutil
import tempfile
import unittest

from tests.test_update_flow import ROOT, run, shell_path


class TreeMigrationTests(unittest.TestCase):
    def setUp(self):
        self.temp = tempfile.TemporaryDirectory()
        self.addCleanup(self.temp.cleanup)
        self.root = pathlib.Path(self.temp.name)
        self.repo = self.root / "install"
        self.repo.mkdir()
        self.backups = self.root / "backups"
        self.bin = self.root / "bin"
        self.bin.mkdir()
        self.bll = self.root / "bll"
        self.service = self.root / "bouloulou.service"
        self.crontab = self.root / "crontab"
        self.env = os.environ.copy()
        self.env["PATH"] = str(self.bin) + os.pathsep + self.env["PATH"]
        self.env["TEST_CRONTAB"] = shell_path(self.crontab)
        self.env["TEST_STATE"] = shell_path(self.root / "service")
        self.write_executable("crontab", """#!/bin/bash
if [ "$1" = "-l" ]; then
  cat "$TEST_CRONTAB"
  exit 0
fi
if [ "$1" = "-" ]; then
  cat > "$TEST_CRONTAB"
  exit 0
fi
exit 1
""")
        self.write_executable("systemctl", """#!/bin/bash
case "$1" in
  cat|daemon-reload|restart) exit 0 ;;
  is-active) exit 0 ;;
  show) echo 0 ;;
  *) exit 2 ;;
esac
""")
        self.write_executable("sleep", "#!/bin/bash\nexit 0\n")
        if os.name == "nt":
            self.write_executable("python3", '#!/bin/bash\npy -3 -m py_compile "$(cygpath -w "$3")"\n')
        for args in (["init", "-q"], ["config", "user.name", "Test"],
                     ["config", "user.email", "test@example.com"],
                     ["config", "core.autocrlf", "false"],
                     ["config", "core.fileMode", "true"]):
            self.git(*args)
        (self.repo / ".gitignore").write_text(
            "/.telegram.env\n/texts.json\n/responses.json\n/backup_players.json\n",
            encoding="utf-8",
        )
        self.old_updater = self.prepare_script(self.legacy_updater_source())
        self.commit_v140()

    @staticmethod
    def legacy_updater_source():
        source = (ROOT / "scripts" / "update.sh").read_text(encoding="utf-8")
        start = source.index("snapshot_system_files() {")
        end = source.index("bot_is_healthy() {")
        return (source[:start] + source[end:]) \
            .replace(
                "  chmod +x scripts/*.sh bot/bouloulou.py 2>/dev/null || true\n"
                "  chmod +x manager.sh setup_server.sh setup_docker.sh setup_bot.sh restart_bot.sh remove_bot.sh command.sh backup.sh update.sh bouloulou.py 2>/dev/null || true\n",
                "  chmod +x manager.sh setup_server.sh setup_docker.sh setup_bot.sh restart_bot.sh remove_bot.sh command.sh backup.sh update.sh 2>/dev/null || true\n"
                "  chmod +x bouloulou.py 2>/dev/null || true\n",
            ) \
            .replace("snapshot_system_files\n", "") \
            .replace("migrate_layout\n", "") \
            .replace("  restore_system_files || failed=1\n", "")

    def prepare_script(self, source):
        return (source
                .replace("/root/bouloulou-backups", shell_path(self.backups))
                .replace("/root/bouloulou", shell_path(self.repo))
                .replace("/usr/local/bin/bll", shell_path(self.bll))
                .replace("/etc/systemd/system/bouloulou.service", shell_path(self.service))
                .replace("/etc/systemd/system/bouloulou-dashboard.service",
                         shell_path(self.root / "bouloulou-dashboard.service"))
                .replace("/etc/systemd/system/bouloulou-dashboard-broker.service",
                         shell_path(self.root / "bouloulou-dashboard-broker.service"))
                .replace("/opt/bouloulou-dashboard/current",
                         shell_path(self.root / "dashboard-current"))
                .replace('if [ "$EUID" -ne 0 ]; then', 'if false; then'))

    def write_executable(self, name, text):
        path = self.bin / name
        path.write_text(text, encoding="utf-8")
        path.chmod(0o755)

    def git(self, *args):
        result = run(["git", *args], self.repo)
        self.assertEqual(result.returncode, 0, result.stderr)
        return result.stdout.strip()

    def commit_v140(self):
        (self.repo / "VERSION").write_text("v1.4.0\n", encoding="utf-8")
        (self.repo / "manager.sh").write_text('#!/bin/bash\necho old-manager\n', encoding="utf-8")
        (self.repo / "update.sh").write_text(self.old_updater, encoding="utf-8")
        (self.repo / "bouloulou.py").write_text('#!/usr/bin/env python3\nprint("old-bot")\n', encoding="utf-8")
        (self.repo / "backup.sh").write_text('#!/bin/bash\necho old-backup\n', encoding="utf-8")
        self.git("add", ".")
        self.git("commit", "-qm", "v1.4.0")
        self.git("tag", "v1.4.0")
        self.git("remote", "add", "origin", str(self.repo))
        self.bll.write_text(
            f'#!/bin/bash\ncd {shell_path(self.repo)} || exit 1\nexec ./manager.sh "$@"\n',
            encoding="utf-8",
        )
        self.service.write_text(
            f'[Service]\nExecStart=/usr/bin/python3 -u {shell_path(self.repo)}/bouloulou.py\n',
            encoding="utf-8",
        )
        self.crontab.write_text(
            f'0 7 * * * /bin/bash {shell_path(self.repo)}/backup.sh >> /var/log/backup.log 2>&1\n'
            '* * * * * /usr/bin/other\n',
            encoding="utf-8",
        )
        self.files = {
            ".telegram.env": b"BOT_TOKEN=secret\n",
            "texts.json": b'{"custom":true}\n',
            "responses.json": b'{"lines":[]}\n',
            "backup_players.json": b'{"backup_players":["alex"]}\n',
        }
        for name, data in self.files.items():
            (self.repo / name).write_bytes(data)

    def commit_new_tree(self, tag):
        for name in ("manager.sh", "update.sh", "bouloulou.py", "backup.sh"):
            (self.repo / name).unlink()
        for folder in ("scripts", "bot"):
            target = self.repo / folder
            if target.exists():
                shutil.rmtree(target)
            shutil.copytree(ROOT / folder, target, ignore=shutil.ignore_patterns("__pycache__"))
        for name in ("manager.sh", "update.sh", "backup.sh", "bouloulou.py"):
            shutil.copyfile(ROOT / name, self.repo / name)
            (self.repo / name).chmod(0o755)
        for name in ("manager.sh", "backup.sh", "update.sh"):
            (self.repo / "scripts" / name).chmod(0o644)
        shutil.copyfile(ROOT / "bouloulou.service", self.repo / "bouloulou.service")
        (self.repo / "VERSION").write_text(tag + "\n", encoding="utf-8")
        self.git("add", ".")
        self.git("commit", "-qm", tag)
        self.git("tag", tag)

    def update(self, target, script):
        result = run(["bash", shell_path(script)], self.repo,
                     input=f"{target}\ny\n".encode(), env=self.env, text=False)
        return (result.stdout.decode(errors="replace") + result.stderr.decode(errors="replace"),
                result.returncode)

    def assert_user_files_intact(self):
        for name, data in self.files.items():
            self.assertEqual((self.repo / name).read_bytes(), data, name)

    def test_upgrade_from_v140_via_old_updater_keeps_bll_service_cron_and_files(self):
        self.commit_new_tree("v1.5.0")
        self.git("-c", "core.fileMode=false", "checkout", "-q", "--detach", "v1.4.0")
        output, code = self.update("v1.5.0", self.repo / "update.sh")
        self.assertEqual(code, 0, output)
        self.assertEqual((self.repo / "VERSION").read_text(encoding="utf-8").strip(), "v1.5.0")
        self.assert_user_files_intact()
        for name in ("manager.sh", "update.sh", "backup.sh", "bouloulou.py",
                     "scripts/manager.sh", "scripts/backup.sh", "bot/bouloulou.py"):
            self.assertTrue((self.repo / name).is_file(), name)
        self.assertIn("exec bash ./scripts/manager.sh", (self.repo / "manager.sh").read_text(encoding="utf-8"))
        self.assertIn("exec bash ./scripts/backup.sh", (self.repo / "backup.sh").read_text(encoding="utf-8"))
        self.assertIn("exec bash ./scripts/update.sh", (self.repo / "update.sh").read_text(encoding="utf-8"))
        self.assertEqual((self.repo / "scripts" / "manager.sh").stat().st_mode & 0o111, 0)
        self.assertIn('"bot"', (self.repo / "bouloulou.py").read_text(encoding="utf-8"))
        # Legacy system paths remain functional through compatibility shims.
        self.assertIn('exec ./manager.sh', self.bll.read_text(encoding="utf-8"))
        self.assertIn('/bouloulou.py', self.service.read_text(encoding="utf-8"))
        self.assertIn(f'/bin/bash {shell_path(self.repo)}/backup.sh', self.crontab.read_text(encoding="utf-8"))
        self.assertIn('* * * * * /usr/bin/other', self.crontab.read_text(encoding="utf-8"))

    def test_legacy_menu_shim_runs_nonexecutable_child(self):
        self.commit_new_tree("v1.5.1")
        child = self.repo / "scripts" / "manager.sh"
        child.write_text("#!/bin/bash\nprintf 'menu reopened\\n'\n", encoding="utf-8")
        child.chmod(0o644)
        result = run(["bash", shell_path(self.repo / "manager.sh")], self.repo)
        self.assertEqual(result.returncode, 0, result.stdout + result.stderr)
        self.assertIn("menu reopened", result.stdout)

    def test_new_updater_migrates_legacy_system_paths_without_duplicate_cron(self):
        self.commit_new_tree("v1.5.0")
        self.git("-c", "core.fileMode=false", "checkout", "-q", "--detach", "v1.4.0")
        output, code = self.update("v1.5.0", self.repo / "update.sh")
        self.assertEqual(code, 0, output)
        (self.repo / "VERSION").write_text("v1.5.1\n", encoding="utf-8")
        self.git("add", "VERSION")
        self.git("commit", "-qm", "v1.5.1")
        self.git("tag", "v1.5.1")
        self.git("-c", "core.fileMode=false", "checkout", "-q", "--detach", "v1.5.0")
        updater = self.root / "new_update.sh"
        updater.write_text(
            self.prepare_script((self.repo / "scripts" / "update.sh").read_text(encoding="utf-8")),
            encoding="utf-8",
        )
        output, code = self.update("v1.5.1", updater)
        self.assertEqual(code, 0, output)
        self.assertIn('exec ./scripts/manager.sh', self.bll.read_text(encoding="utf-8"))
        self.assertIn('/bot/bouloulou.py', self.service.read_text(encoding="utf-8"))
        lines = [line for line in self.crontab.read_text(encoding="utf-8").splitlines() if line.strip()]
        self.assertEqual(len(lines), 2)
        self.assertTrue(lines[0].startswith("0 7 * * * "))
        self.assertIn(f'/scripts/backup.sh', lines[0])
        self.assertIn("* * * * * /usr/bin/other", lines)
        self.assert_user_files_intact()


if __name__ == "__main__":
    unittest.main()
