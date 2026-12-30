import os
import io
import pathlib
import shutil
import subprocess
import sys
import tempfile
import time
import unittest
from unittest import mock

from tests.bot_harness import load_bot
from tests.test_update_flow import shell_path, run


ROOT = pathlib.Path(__file__).resolve().parents[1]


class BackupLockTests(unittest.TestCase):
    def test_missing_backup_tool_message_survives_old_text_templates(self):
        bot = load_bot()
        self.assertIn("sudo apt install python3 p7zip-full gnupg",
                      bot.missing_backup_tools_message())

    def test_missing_backup_tool_does_not_start_countdown_or_worker(self):
        bot = load_bot()
        with mock.patch.object(bot.shutil, "which", side_effect=lambda name: None if name == "7z" else "/usr/bin/gpg"), \
                mock.patch.object(bot, "backup_running", return_value=False), \
                mock.patch.object(bot.threading, "Thread") as worker:
            self.assertEqual(bot.request_backup("alex"), "missing_tools")
        worker.assert_not_called()
        self.assertFalse(bot.countdown_active)

    def test_bot_uses_same_lock_path_as_backup_script(self):
        bot = load_bot()
        self.assertEqual(bot.LOCK_FILE, "/tmp/mc_backup.lock")

    def test_bot_rechecks_lock_after_countdown(self):
        bot = load_bot()
        bot.countdown_active = True
        with mock.patch.object(bot, "get_online", return_value=["alex"]), \
                mock.patch.object(bot.cancel_event, "wait", return_value=False), \
                mock.patch.object(bot, "announce"), \
                mock.patch.object(bot.time, "sleep"), \
                mock.patch.object(bot, "backup_running", return_value=True) as busy, \
                mock.patch.object(bot, "open", create=True, return_value=io.StringIO()), \
                mock.patch.object(bot.subprocess, "Popen") as launch:
            bot.backup_worker("alex")
        busy.assert_called_once()
        launch.assert_not_called()
        self.assertFalse(bot.countdown_active)

    @unittest.skipUnless(os.name == "posix" and shutil.which("flock"), "requires POSIX flock")
    def test_bot_sees_script_lock(self):
        with tempfile.TemporaryDirectory() as tmp:
            script, env, ready, release = self.make_waiting_backup(pathlib.Path(tmp))
            process = subprocess.Popen(
                ["bash", str(script), "--now"], env=env,
                stdout=subprocess.PIPE, stderr=subprocess.STDOUT, text=True,
            )
            try:
                self.wait_until(ready)
                bot = load_bot()
                self.assertEqual(bot.LOCK_FILE, "/tmp/mc_backup.lock")
                with mock.patch.object(bot, "LOCK_FILE", str(pathlib.Path(tmp) / "backup.lock")):
                    self.assertTrue(bot.backup_running())
            finally:
                release.touch()
                process.communicate(timeout=15)

    @unittest.skipUnless(os.name == "posix" and shutil.which("flock"), "requires POSIX flock")
    def test_second_script_refuses_busy_lock(self):
        with tempfile.TemporaryDirectory() as tmp:
            script, env, ready, release = self.make_waiting_backup(pathlib.Path(tmp))
            first = subprocess.Popen(
                ["bash", str(script), "--now"], env=env,
                stdout=subprocess.PIPE, stderr=subprocess.STDOUT, text=True,
            )
            try:
                self.wait_until(ready)
                second = subprocess.run(
                    ["bash", str(script), "--now"], env=env, capture_output=True, text=True, timeout=10,
                )
                self.assertNotEqual(second.returncode, 0)
                self.assertIn("already running", second.stdout)
                self.assertFalse((pathlib.Path(tmp) / "docker.called").exists())
            finally:
                release.touch()
                first.communicate(timeout=15)

    @staticmethod
    def wait_until(path):
        for _ in range(100):
            if path.exists():
                return
            time.sleep(0.05)
        raise AssertionError(f"backup did not reach waiting point: {path}")

    @staticmethod
    def make_waiting_backup(tmp):
        server = tmp / "minecraft"
        server.mkdir()
        (server / "docker-compose.yml").write_text("services: {}\n", encoding="utf-8")
        env_file = tmp / ".telegram.env"
        env_file.write_text('BOT_TOKEN="123:dummy"\nCHAT_ID="-100111"\n', encoding="utf-8")
        key = tmp / "config" / "backup.passphrase"
        key.parent.mkdir(mode=0o700)
        key.write_text("fixture-key-for-tests\n")
        key.chmod(0o600)
        shutil.copyfile(ROOT / "bot" / "bot_config.py", tmp / "bot_config.py")
        script = tmp / "backup.sh"
        source = (ROOT / "scripts" / "backup.sh").read_text(encoding="utf-8")
        for original, replacement in (
            ("/root/minecraft", str(server)),
            ("/root/backups", str(tmp / "backups")),
            ("/root/bouloulou/.telegram.env", str(env_file)),
            ("/root/bouloulou/bot/bot_config.py", str(tmp / "bot_config.py")),
            ("/tmp/mc_backup.lock", str(tmp / "backup.lock")),
            ("/root/.config/bouloulou/backup.passphrase", str(key)),
        ):
            source = source.replace(original, replacement)
        script.write_text(source, encoding="utf-8")
        bin_dir = tmp / "bin"
        bin_dir.mkdir()
        ready, release = tmp / "ready", tmp / "release"
        for name, body in (
            ("7z", "exit 0"),
            ("gpg", "exit 0"),
            ("curl", f"touch '{ready}'\nwhile [ ! -f '{release}' ]; do sleep 0.05; done\n"
             "echo '{\"ok\":true}'"),
            ("docker", f"touch '{tmp / 'docker.called'}'\nexit 0"),
        ):
            executable = bin_dir / name
            executable.write_text("#!/bin/sh\n" + body + "\n", encoding="utf-8")
            executable.chmod(0o755)
        env = os.environ.copy()
        env["PATH"] = str(bin_dir) + os.pathsep + env.get("PATH", "")
        return script, env, ready, release


class BackupServerStateTests(unittest.TestCase):
    def setUp(self):
        self.temp = tempfile.TemporaryDirectory()
        self.addCleanup(self.temp.cleanup)
        self.root = pathlib.Path(self.temp.name)
        self.server = self.root / "minecraft"
        self.server.mkdir()
        (self.server / "docker-compose.yml").write_text("services: {}\n", encoding="utf-8")
        (self.root / ".telegram.env").write_text(
            'BOT_TOKEN="123:dummy"\nCHAT_ID="-100111"\n', encoding="utf-8"
        )
        self.key = self.root / "config" / "backup.passphrase"
        self.key.parent.mkdir(mode=0o700)
        self.key.write_text("fixture-key-for-tests\n", encoding="utf-8")
        self.key.chmod(0o600)
        self.bin = self.root / "bin"
        self.bin.mkdir()
        shutil.copyfile(ROOT / "bot" / "bot_config.py", self.root / "bot_config.py")
        if os.name == "nt":
            self.write_command("python3", "#!/bin/bash\nexec '" +
                               shell_path(sys.executable) + "' \"$@\"\n")
        self.state = self.root / "state"
        self.calls = self.root / "docker.calls"
        self.env = os.environ.copy()
        self.env["PATH"] = str(self.bin) + os.pathsep + self.env.get("PATH", "")
        self.env["TEST_STATE"] = shell_path(self.state)
        self.env["TEST_CALLS"] = shell_path(self.calls)
        self.env["TEST_STOP_FAIL"] = "0"
        self.env["TEST_START_FAIL"] = "0"
        self.env["TEST_SLEEPS"] = shell_path(self.root / "sleeps")
        self.write_command("docker", """#!/bin/bash
case "$1" in
  inspect)
    echo inspect >> "$TEST_CALLS"
    [ "$(cat "$TEST_STATE")" != unknown ] || exit 1
    [ "$(cat "$TEST_STATE")" = running ] && echo true || echo false ;;
  compose)
    echo "$2" >> "$TEST_CALLS"
    case "$2" in
      stop)
        echo stopped > "$TEST_STATE"
        [ "$TEST_STOP_FAIL" = 0 ] ;;
      start|up)
        [ "$TEST_START_FAIL" = 0 ] || exit 1
        echo running > "$TEST_STATE" ;;
      *) exit 3 ;;
    esac ;;
  *) exit 3 ;;
esac
""")
        self.write_command("curl", '#!/bin/sh\necho \'{"ok":true}\'\n')
        self.write_command("7z", """#!/bin/bash
for arg in "$@"; do
  case "$arg" in
    */minecraft_*.7z) printf 'archive' > "$arg.001" ;;
  esac
done
""")
        self.write_command("gpg", """#!/bin/bash
out=""
input=""
while [ "$#" -gt 0 ]; do
  case "$1" in
    --output) out="$2"; shift 2 ;;
    --passphrase-file|--cipher-algo) shift 2 ;;
    -*) shift ;;
    *) input="$1"; shift ;;
  esac
done
cp "$input" "$out"
""")
        self.write_command("sleep", '#!/bin/sh\nprintf "%s\\n" "$*" >> "$TEST_SLEEPS"\n')
        if os.name == "nt":
            self.write_command("flock", "#!/bin/sh\nexit 0\n")
            self.write_command("stat", """#!/bin/bash
case "$3" in
  */backup.passphrase) [ "$2" = '%a' ] && echo 600 || id -u ;;
  *) echo 700 ;;
esac
""")
        script = (ROOT / "scripts" / "backup.sh").read_text(encoding="utf-8")
        for original, replacement in (
            ("/root/minecraft", shell_path(self.server)),
            ("/root/backups", shell_path(self.root / "backups")),
            ("/root/bouloulou/.telegram.env", shell_path(self.root / ".telegram.env")),
            ("/root/bouloulou/bot/bot_config.py", shell_path(self.root / "bot_config.py")),
            ("/tmp/mc_backup.lock", shell_path(self.root / "backup.lock")),
            ("/root/.config/bouloulou/backup.passphrase", shell_path(self.key)),
        ):
            script = script.replace(original, replacement)
        self.script = self.root / "backup.sh"
        self.script.write_text(script, encoding="utf-8")

    def write_command(self, name, body):
        target = self.bin / name
        target.write_text(body, encoding="utf-8")
        target.chmod(0o755)

    def backup(self, state="running", instant=True, **options):
        self.state.write_text(state, encoding="utf-8")
        self.env.update({key: str(value) for key, value in options.items()})
        args = [shutil.which("bash") if os.name == "posix" else "bash", shell_path(self.script)]
        if instant:
            args.append("--now")
        return run(args, self.root, env=self.env, timeout=20)

    def docker_calls(self):
        return self.calls.read_text(encoding="utf-8").splitlines() if self.calls.exists() else []

    def sleep_calls(self):
        log = self.root / "sleeps"
        return log.read_text(encoding="utf-8").splitlines() if log.exists() else []

    def test_scheduled_warning_waits_exactly_900_seconds(self):
        result = self.backup(instant=False)
        self.assertEqual(result.returncode, 0, result.stdout + result.stderr)
        self.assertEqual(self.sleep_calls(), ["900"])

    def test_instant_backup_skips_warning_wait(self):
        result = self.backup()
        self.assertEqual(result.returncode, 0, result.stdout + result.stderr)
        self.assertEqual(self.sleep_calls(), [])

    def test_running_server_is_restarted_once(self):
        result = self.backup()
        self.assertEqual(result.returncode, 0, result.stdout + result.stderr)
        self.assertEqual(self.docker_calls(), ["inspect", "stop", "start"])
        self.assertEqual(self.state.read_text(encoding="utf-8").strip(), "running")

    def test_stopped_server_stays_stopped(self):
        result = self.backup("stopped")
        self.assertEqual(result.returncode, 0, result.stdout + result.stderr)
        self.assertEqual(self.docker_calls(), ["inspect"])
        self.assertEqual(self.state.read_text(encoding="utf-8").strip(), "stopped")

    def test_unknown_state_fails_before_stop(self):
        result = self.backup("unknown")
        self.assertNotEqual(result.returncode, 0)
        self.assertEqual(self.docker_calls(), ["inspect"])
        self.assertIn("state", result.stdout.lower())

    def test_failed_or_interrupted_stop_recovers_running_server(self):
        result = self.backup(TEST_STOP_FAIL=1)
        self.assertNotEqual(result.returncode, 0)
        self.assertEqual(self.state.read_text(encoding="utf-8").strip(), "running")
        self.assertEqual(self.docker_calls(), ["inspect", "stop", "inspect", "start"])

    def test_failed_restart_is_reported(self):
        result = self.backup(TEST_START_FAIL=1)
        self.assertNotEqual(result.returncode, 0)
        self.assertIn("restart", result.stdout.lower())
        self.assertEqual(self.state.read_text(encoding="utf-8").strip(), "stopped")

    def test_missing_or_invalid_keys_fail_before_server_stop(self):
        env_file = self.root / ".telegram.env"
        for content in ('CHAT_ID="-100111"\n',
                        'BOT_TOKEN="invalid"\nCHAT_ID="-100111"\n',
                        'BOT_TOKEN="123:dummy"\nCHAT_ID="bad"\n'):
            with self.subTest(content=content):
                env_file.write_text(content, encoding="utf-8")
                if self.calls.exists():
                    self.calls.unlink()
                result = self.backup()
                self.assertNotEqual(result.returncode, 0)
                self.assertEqual(self.docker_calls(), [])

    def test_missing_backup_tool_fails_before_server_stop(self):
        for tool in ("7z", "gpg"):
            with self.subTest(tool=tool):
                executable = self.bin / tool
                executable.unlink(missing_ok=True)
                self.env["PATH"] = shell_path(self.bin)
                if self.calls.exists():
                    self.calls.unlink()
                result = self.backup()
                self.assertNotEqual(result.returncode, 0)
                self.assertIn(tool, result.stdout + result.stderr)
                self.assertIn("apt install python3 p7zip-full gnupg", result.stdout + result.stderr)
                self.assertEqual(self.docker_calls(), [])
                self.write_command(tool, "#!/bin/sh\nexit 0\n")

    def test_missing_encryption_key_fails_before_server_stop(self):
        self.key.unlink()
        result = self.backup()
        self.assertNotEqual(result.returncode, 0)
        self.assertIn("key", (result.stdout + result.stderr).lower())
        self.assertEqual(self.docker_calls(), [])

    def test_malicious_env_text_never_executes(self):
        marker = self.root / "injected"
        (self.root / ".telegram.env").write_text(
            'BOT_TOKEN="123:dummy"\nCHAT_ID="-100111"\n'
            f'UNRELATED=$(touch "{shell_path(marker)}")\n', encoding="utf-8"
        )
        result = self.backup()
        self.assertEqual(result.returncode, 0, result.stdout + result.stderr)
        self.assertFalse(marker.exists())

    def test_backup_output_does_not_expose_token_or_extra_env_values(self):
        (self.root / ".telegram.env").write_text(
            'BOT_TOKEN="123:dummy"\nCHAT_ID="-100111"\n'
            'EXTRA="not-for-backup-123"\n', encoding="utf-8"
        )
        result = self.backup()
        self.assertEqual(result.returncode, 0, result.stdout + result.stderr)
        self.assertNotIn("123:dummy", result.stdout + result.stderr)
        self.assertNotIn("not-for-backup-123", result.stdout + result.stderr)

    def test_backup_config_does_not_print_extra_keys_or_token_to_logs(self):
        (self.root / ".telegram.env").write_text(
            'BOT_TOKEN="123:dummy"\nCHAT_ID="-100111"\n'
            'EXTRA=$(echo LEAKED_EXTRA_KEY)\n', encoding="utf-8"
        )
        result = self.backup()
        self.assertEqual(result.returncode, 0, result.stdout + result.stderr)
        self.assertNotIn("123:dummy", result.stdout + result.stderr)
        self.assertNotIn("LEAKED_EXTRA_KEY", result.stdout + result.stderr)

    def test_http_200_telegram_ok_false_is_delivery_failure(self):
        self.write_command("curl", '#!/bin/sh\necho \'{"ok":false}\'\n')
        result = self.backup()
        self.assertNotEqual(result.returncode, 0)
        self.assertIn("Telegram", result.stdout)
        self.assertEqual(len(list((self.root / "backups").glob("minecraft_*/*.gpg"))), 1)

    def test_failed_part_reports_local_backup_path_and_part(self):
        self.write_command("curl", """#!/bin/bash
case "$*" in
  *sendDocument*) echo '{"ok":false}' ;;
  *) echo '{"ok":true}' ;;
esac
""")
        result = self.backup()
        parts = list((self.root / "backups").glob("minecraft_*/*.gpg"))
        self.assertNotEqual(result.returncode, 0)
        self.assertEqual(len(parts), 1)
        self.assertIn(shell_path(parts[0].parent), result.stdout)
        self.assertIn(parts[0].name, result.stdout)

    def test_archive_failure_reports_no_local_backup(self):
        self.write_command("7z", "#!/bin/sh\nexit 1\n")
        result = self.backup()
        self.assertNotEqual(result.returncode, 0)
        self.assertIn("local backup", result.stdout.lower())
        self.assertEqual(list((self.root / "backups").glob("minecraft_*")), [])

    def test_failed_status_message_does_not_relabel_local_copy(self):
        self.write_command("curl", """#!/bin/bash
case "$*" in
  *sendDocument*) echo '{"ok":false}' ;;
  *) echo '{"ok":true}' ;;
esac
""")
        result = self.backup()
        self.assertNotEqual(result.returncode, 0)
        self.assertIn("Local backup", result.stdout)
        self.assertNotIn("Minecraft backup FAILED", result.stdout)


if __name__ == "__main__":
    unittest.main()
