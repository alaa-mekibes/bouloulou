import os
import pathlib
import shutil
import subprocess
import tempfile
import unittest


ROOT = pathlib.Path(__file__).resolve().parents[1]


def shell_path(path):
    if os.name != "nt":
        return str(path)
    return run(["cygpath", "-u", str(path)], ROOT).stdout.strip()


def run(args, cwd, **kwargs):
    if os.name == "nt" and args[0] == "bash":
        matches = subprocess.run(
            ["where.exe", "bash"], capture_output=True, text=True, check=True
        ).stdout.splitlines()
        args = [next(path for path in matches if "Git\\usr\\bin\\bash.exe" in path), *args[1:]]
    kwargs.setdefault("text", True)
    return subprocess.run(args, cwd=cwd, capture_output=True, **kwargs)


class UpdateFlowTests(unittest.TestCase):
    def setUp(self):
        self.temp = tempfile.TemporaryDirectory()
        self.addCleanup(self.temp.cleanup)
        self.root = pathlib.Path(self.temp.name)
        self.repo = self.root / "install"
        self.repo.mkdir()
        self.backups = self.root / "backups"
        self.bin = self.root / "bin"
        self.bin.mkdir()
        source = (ROOT / "scripts" / "update.sh").read_text(encoding="utf-8")
        source = source.replace('/root/bouloulou-backups', shell_path(self.backups))
        source = source.replace('/root/bouloulou', shell_path(self.repo))
        source = source.replace('/usr/local/bin/bll', shell_path(self.root / "bll"))
        source = source.replace('/etc/systemd/system/bouloulou.service',
                                shell_path(self.root / "bouloulou.service"))
        source = source.replace('/etc/systemd/system/bouloulou-dashboard.service',
                                shell_path(self.root / "bouloulou-dashboard.service"))
        source = source.replace('/etc/systemd/system/bouloulou-dashboard-broker.service',
                                shell_path(self.root / "bouloulou-dashboard-broker.service"))
        source = source.replace('/opt/bouloulou-dashboard/current',
                                shell_path(self.root / "dashboard-current"))
        source = source.replace('if [ "$EUID" -ne 0 ]; then', 'if false; then')
        self.updater = source
        self.env = os.environ.copy()
        self.env["PATH"] = str(self.bin) + os.pathsep + self.env["PATH"]
        self.env["TEST_REPO"] = shell_path(self.repo)
        self.env["TEST_STATE"] = shell_path(self.root / "service")
        self.env["TEST_FAIL_VERSION"] = ""
        self.env["TEST_ACTIVE"] = "1"
        self.env["TEST_RESTART_BUMP"] = "0"
        self.env["TEST_RESTART_INACTIVE"] = "0"
        self.env["TEST_INTERRUPT"] = "0"
        self.env["TEST_ROLLBACK_FAIL"] = "0"
        self.env["TEST_ROLLBACK_INACTIVE"] = "0"
        self.write_executable("systemctl", """#!/bin/bash
case "$1" in
  cat) exit 0 ;;
  is-active)
    [ "$TEST_ACTIVE" = 1 ] || exit 3
    [ "$(cat "$TEST_STATE" 2>/dev/null)" != "failed" ] || exit 3
    exit 0 ;;
  show)
    [ "$2" = "-p" ] && [ "$3" = NRestarts ] || exit 2
    cat "$TEST_STATE.restarts" 2>/dev/null || echo 0 ;;
  daemon-reload) exit 0 ;;
  restart)
    if [ "$TEST_ROLLBACK_FAIL" = 1 ] && [ "$(cat "$TEST_REPO/VERSION")" = v1.4.0 ]; then
      exit 1
    fi
    if [ "$TEST_ROLLBACK_INACTIVE" = 1 ] && [ "$(cat "$TEST_REPO/VERSION")" = v1.4.0 ]; then
      echo failed > "$TEST_STATE"
      exit 0
    fi
    if [ "$TEST_INTERRUPT" = 1 ] && [ "$(cat "$TEST_REPO/VERSION")" = v1.4.1 ]; then
      kill -TERM "$PPID"
      exit 1
    fi
    if [ "$(cat "$TEST_REPO/VERSION")" = "$TEST_FAIL_VERSION" ]; then
      echo failed > "$TEST_STATE"
      exit 1
    fi
    if [ "$TEST_RESTART_INACTIVE" = 1 ] && [ "$(cat "$TEST_REPO/VERSION")" = v1.4.1 ]; then
      echo failed > "$TEST_STATE"
      exit 0
    fi
    echo active > "$TEST_STATE"
    if [ "$TEST_RESTART_BUMP" = 1 ]; then
      echo 1 > "$TEST_STATE.restarts"
    fi ;;
  *) exit 2 ;;
esac
""")
        self.write_executable("sleep", "#!/bin/bash\nexit 0\n")
        self.write_executable("crontab", f"""#!/bin/bash
case "$1" in
  -l) [ -f "{shell_path(self.root / 'crontab')}" ] && cat "{shell_path(self.root / 'crontab')}" ;;
  -) cat > "{shell_path(self.root / 'crontab')}" ;;
  *) cp "$1" "{shell_path(self.root / 'crontab')}" ;;
esac
""")
        if os.name == "nt":
            self.write_executable("python3", '#!/bin/bash\npy -3 -m py_compile "$(cygpath -w "$3")"\n')
        for args in (["init", "-q"], ["config", "user.name", "Test"],
                     ["config", "user.email", "test@example.com"],
                     ["config", "core.autocrlf", "false"],
                     ["config", "core.fileMode", "true"]):
            self.git(*args)
        (self.repo / ".gitignore").write_text(
            "/.telegram.env\n/texts.json\n/responses.json\n/state.json\n/player_names.json\n/stats_history/\n",
            encoding="utf-8",
        )
        self.commit_release("v1.4.0", "#!/bin/bash\necho old\n")
        self.commit_release("v1.4.1", "#!/bin/bash\necho new\n")
        self.git("-c", "core.fileMode=false", "checkout", "-q", "--detach", "v1.4.0")
        self.git("remote", "add", "origin", str(self.repo))
        self.files = {
            ".telegram.env": b"BOT_TOKEN=secret\n",
            "texts.json": b'{"custom":true}\n',
            "responses.json": b'{"lines":[]}\n',
            "state.json": b'{"state":1}\n',
            "player_names.json": b'{"old":{"name":"Stored"}}\n',
        }
        for name, data in self.files.items():
            (self.repo / name).write_bytes(data)
        for name in ("scripts/manager.sh", "scripts/setup_bot.sh", "scripts/update.sh"):
            (self.repo / name).chmod(0o755)

    def write_executable(self, name, text):
        path = self.bin / name
        path.write_text(text, encoding="utf-8")
        path.chmod(0o755)

    def git(self, *args):
        result = run(["git", *args], self.repo)
        self.assertEqual(result.returncode, 0, result.stderr)
        return result.stdout.strip()

    def commit_release(self, tag, manager):
        (self.repo / "VERSION").write_text(tag + "\n", encoding="utf-8")
        (self.repo / "scripts").mkdir(exist_ok=True)
        (self.repo / "scripts" / "manager.sh").write_text(manager, encoding="utf-8")
        (self.repo / "scripts" / "setup_bot.sh").write_text("#!/bin/bash\ntrue\n", encoding="utf-8")
        (self.repo / "scripts" / "update.sh").write_text(
            self.updater + f"\n# {tag}\n", encoding="utf-8"
        )
        (self.repo / "hello.py").write_text("value = 1\n", encoding="utf-8")
        self.git("add", ".")
        self.git("commit", "-qm", tag)
        self.git("tag", tag)

    def update(self, target="v1.4.1"):
        result = run(["bash", shell_path(self.repo / "scripts" / "update.sh")], self.repo,
                     input=f"{target}\ny\n".encode(), env=self.env, text=False)
        result.stdout = result.stdout.decode(errors="replace")
        result.stderr = result.stderr.decode(errors="replace")
        return result

    def assert_user_files_intact(self):
        for name, content in self.files.items():
            self.assertEqual((self.repo / name).read_bytes(), content, name)

    def test_chmod_upgrade_keeps_user_files_and_survives_self_replacement(self):
        result = self.update()
        self.assertEqual(result.returncode, 0, result.stdout + result.stderr)
        self.assertEqual(self.git("rev-parse", "HEAD"), self.git("rev-parse", "v1.4.1"))
        self.assert_user_files_intact()

    def test_update_refuses_when_lock_is_held(self):
        self.write_executable("flock", "#!/bin/bash\nexit 1\n")
        result = self.update()
        self.assertNotEqual(result.returncode, 0)
        self.assertIn("already running", result.stdout)
        self.assertEqual(self.git("rev-parse", "HEAD"), self.git("rev-parse", "v1.4.0"))
        self.assert_user_files_intact()

    def test_stopped_bot_is_not_started_by_update(self):
        self.env["TEST_ACTIVE"] = "0"
        self.write_executable("systemctl", """#!/bin/bash
case "$1" in
  cat|daemon-reload) exit 0 ;;
  is-active) exit 3 ;;
  restart) echo restart >> "$TEST_STATE.calls"; exit 0 ;;
  show) echo 0 ;;
esac
""")
        result = self.update()
        self.assertEqual(result.returncode, 0, result.stdout + result.stderr)
        self.assertFalse((self.root / "service.calls").exists())
        self.assert_user_files_intact()

    def test_concurrent_client_file_change_is_not_overwritten(self):
        real_git = shell_path(shutil.which("git"))
        self.write_executable("git", f"""#!/bin/bash
"{real_git}" "$@" || exit $?
if [[ " $* " == *" checkout --detach "* ]] && [ "$(cat "$TEST_REPO/VERSION")" = v1.4.1 ]; then
  printf 'new client value\\n' > "$TEST_REPO/texts.json"
fi
""")
        result = self.update()
        self.assertEqual(result.returncode, 0, result.stdout + result.stderr)
        self.assertEqual((self.repo / "texts.json").read_bytes(), b"new client value\n")

    def test_syntax_error_is_refused_before_checkout(self):
        self.git("-c", "core.fileMode=false", "checkout", "-q", "--detach", "v1.4.1")
        (self.repo / "scripts" / "manager.sh").write_text("if then\n", encoding="utf-8")
        self.git("add", "scripts/manager.sh")
        self.git("commit", "-qm", "invalid shell")
        self.git("tag", "bad")
        self.git("-c", "core.fileMode=false", "checkout", "-q", "--detach", "v1.4.0")
        result = self.update("bad")
        self.assertNotEqual(result.returncode, 0)
        self.assertEqual(self.git("rev-parse", "HEAD"), self.git("rev-parse", "v1.4.0"))
        self.assert_user_files_intact()

    def test_python_syntax_error_is_refused_before_checkout(self):
        self.git("-c", "core.fileMode=false", "checkout", "-q", "--detach", "v1.4.1")
        (self.repo / "hello.py").write_text("def broken(:\n", encoding="utf-8")
        self.git("add", "hello.py")
        self.git("commit", "-qm", "invalid python")
        self.git("tag", "bad-python")
        self.git("-c", "core.fileMode=false", "checkout", "-q", "--detach", "v1.4.0")
        result = self.update("bad-python")
        self.assertNotEqual(result.returncode, 0)
        self.assertEqual(self.git("rev-parse", "HEAD"), self.git("rev-parse", "v1.4.0"))
        self.assert_user_files_intact()

    def test_failed_bot_restart_rolls_back(self):
        self.env["TEST_FAIL_VERSION"] = "v1.4.1"
        result = self.update()
        self.assertNotEqual(result.returncode, 0)
        self.assertEqual(self.git("rev-parse", "HEAD"), self.git("rev-parse", "v1.4.0"))
        self.assertEqual((self.root / "service").read_text().strip(), "active")
        self.assert_user_files_intact()

    def test_v140_updater_failed_restart_rolls_back(self):
        self.assertEqual((self.repo / "VERSION").read_text(encoding="utf-8").strip(), "v1.4.0")
        self.env["TEST_FAIL_VERSION"] = "v1.4.1"
        result = self.update("v1.4.1")
        self.assertNotEqual(result.returncode, 0)
        self.assertEqual(self.git("rev-parse", "HEAD"), self.git("rev-parse", "v1.4.0"))
        self.assertEqual((self.root / "service").read_text().strip(), "active")
        self.assert_user_files_intact()

    def test_rollback_service_failure_is_reported(self):
        self.env["TEST_FAIL_VERSION"] = "v1.4.1"
        self.env["TEST_ROLLBACK_FAIL"] = "1"
        result = self.update()
        self.assertNotEqual(result.returncode, 0)
        self.assertIn("Rollback bot restart FAILED", result.stdout)
        self.assertIn("Recovery incomplete", result.stdout)
        self.assertEqual(self.git("rev-parse", "HEAD"), self.git("rev-parse", "v1.4.0"))
        self.assert_user_files_intact()

    def test_unhealthy_rollback_is_reported(self):
        self.env["TEST_FAIL_VERSION"] = "v1.4.1"
        self.env["TEST_ROLLBACK_INACTIVE"] = "1"
        result = self.update()
        self.assertNotEqual(result.returncode, 0)
        self.assertIn("Rollback bot health FAILED", result.stdout)
        self.assertIn("Recovery incomplete", result.stdout)
        self.assert_user_files_intact()

    def test_new_restarts_after_restart_trigger_rollback(self):
        self.env["TEST_RESTART_BUMP"] = "1"
        result = self.update()
        self.assertNotEqual(result.returncode, 0)
        self.assertEqual(self.git("rev-parse", "HEAD"), self.git("rev-parse", "v1.4.0"))
        self.assert_user_files_intact()

    def test_restart_count_reset_does_not_hide_new_crash(self):
        (self.root / "service.restarts").write_text("5\n", encoding="utf-8")
        self.env["TEST_RESTART_BUMP"] = "1"
        result = self.update()
        self.assertNotEqual(result.returncode, 0)
        self.assertEqual(self.git("rev-parse", "HEAD"), self.git("rev-parse", "v1.4.0"))
        self.assert_user_files_intact()

    def test_bot_stops_after_successful_restart_and_rolls_back(self):
        self.env["TEST_RESTART_INACTIVE"] = "1"
        result = self.update()
        self.assertNotEqual(result.returncode, 0)
        self.assertEqual(self.git("rev-parse", "HEAD"), self.git("rev-parse", "v1.4.0"))
        self.assert_user_files_intact()

    @unittest.skipUnless(os.name == "posix", "signal handling requires Linux")
    def test_interruption_after_checkout_rolls_back(self):
        self.env["TEST_INTERRUPT"] = "1"
        result = self.update()
        self.assertNotEqual(result.returncode, 0)
        self.assertEqual(self.git("rev-parse", "HEAD"), self.git("rev-parse", "v1.4.0"))
        self.assert_user_files_intact()

    def test_target_cannot_claim_an_ignored_user_file(self):
        ignored = self.repo / "stats_history"
        ignored.mkdir()
        (ignored / "day.json").write_bytes(b"keep this")
        self.git("-c", "core.fileMode=false", "checkout", "-q", "--detach", "v1.4.1")
        (self.repo / ".gitignore").write_text("/.telegram.env\n/texts.json\n/responses.json\n/state.json\n", encoding="utf-8")
        (ignored / "day.json").write_text("release data\n", encoding="utf-8")
        self.git("add", ".gitignore", "stats_history/day.json")
        self.git("commit", "-qm", "claims ignored data")
        self.git("tag", "unsafe")
        self.git("-c", "core.fileMode=false", "checkout", "-q", "--detach", "v1.4.0")
        ignored.mkdir(exist_ok=True)
        (ignored / "day.json").write_bytes(b"keep this")
        result = self.update("unsafe")
        self.assertNotEqual(result.returncode, 0)
        self.assertEqual(self.git("rev-parse", "HEAD"), self.git("rev-parse", "v1.4.0"))
        self.assertEqual((ignored / "day.json").read_bytes(), b"keep this")

    def test_tracked_content_edits_block_upgrade(self):
        (self.repo / "scripts" / "manager.sh").write_text("custom code\n", encoding="utf-8")
        result = self.update()
        self.assertNotEqual(result.returncode, 0)
        self.assertEqual(self.git("rev-parse", "HEAD"), self.git("rev-parse", "v1.4.0"))
        self.assertEqual((self.repo / "scripts" / "manager.sh").read_text(), "custom code\n")
        self.assert_user_files_intact()

    def test_installer_refuses_existing_install_without_touching_it(self):
        installer = (ROOT / "scripts" / "install.sh").read_text(encoding="utf-8")
        installer = installer.replace("/root/bouloulou", shell_path(self.repo))
        installer = installer.replace('if [ "$EUID" -ne 0 ]; then', 'if false; then')
        path = self.root / "install.sh"
        path.write_text(installer, encoding="utf-8")
        result = run(["bash", shell_path(path)], self.root, env=self.env)
        self.assertNotEqual(result.returncode, 0)
        self.assert_user_files_intact()
        self.assertEqual(self.git("rev-parse", "HEAD"), self.git("rev-parse", "v1.4.0"))


if __name__ == "__main__":
    unittest.main()
