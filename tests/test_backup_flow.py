import os
import io
import pathlib
import shutil
import subprocess
import tempfile
import time
import unittest
from unittest import mock

from tests.bot_harness import load_bot


ROOT = pathlib.Path(__file__).resolve().parents[1]


class BackupLockTests(unittest.TestCase):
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
        script = tmp / "backup.sh"
        source = (ROOT / "backup.sh").read_text(encoding="utf-8")
        for original, replacement in (
            ("/root/minecraft", str(server)),
            ("/root/backups", str(tmp / "backups")),
            ("/root/bouloulou/.telegram.env", str(env_file)),
            ("/tmp/mc_backup.lock", str(tmp / "backup.lock")),
        ):
            source = source.replace(original, replacement)
        script.write_text(source, encoding="utf-8")
        bin_dir = tmp / "bin"
        bin_dir.mkdir()
        ready, release = tmp / "ready", tmp / "release"
        for name, body in (
            ("7z", "exit 0"),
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


if __name__ == "__main__":
    unittest.main()
