import os
import pathlib
import tempfile
import unittest

from tests.test_update_flow import ROOT, run, shell_path


class MinecraftAutostartSetupTests(unittest.TestCase):
    def setUp(self):
        self.temp = tempfile.TemporaryDirectory()
        self.addCleanup(self.temp.cleanup)
        self.root = pathlib.Path(self.temp.name)
        self.bin = self.root / "bin"
        self.bin.mkdir()
        self.project = self.root / "bouloulou"
        self.project.mkdir()
        (self.project / "setup_docker.sh").write_text("#!/bin/bash\nexit 0\n", encoding="utf-8")
        self.mc = self.root / "minecraft"
        self.calls = self.root / "calls"
        source = (ROOT / "scripts" / "setup_server.sh").read_text(encoding="utf-8")
        source = source.replace('if [ "$EUID" -ne 0 ]; then', 'if false; then')
        source = source.replace("/root/bouloulou/setup_docker.sh", shell_path(self.project / "setup_docker.sh"))
        source = source.replace("./setup_docker.sh", shell_path(self.project / "setup_docker.sh"))
        source = source.replace('MC_DIR="/root/minecraft"', f'MC_DIR="{shell_path(self.mc)}"')
        self.script = self.project / "setup_server.sh"
        self.script.write_text(source, encoding="utf-8")
        self.env = os.environ.copy()
        self.env["PATH"] = str(self.bin) + os.pathsep + self.env["PATH"]
        self.env["TEST_CALLS"] = shell_path(self.calls)
        self.write_command("docker", '#!/bin/bash\necho "docker $*" >> "$TEST_CALLS"\nexit 0\n')
        self.write_command("ufw", '#!/bin/bash\nexit 0\n')

    def write_command(self, name, contents):
        path = self.bin / name
        path.write_text(contents, encoding="utf-8")
        path.chmod(0o755)

    def launch(self, answers):
        inp = self.root / "input"
        inp.write_bytes("".join(f"{a}\n" for a in answers).encode())
        with inp.open("rb") as stdin:
            return run(["bash", shell_path(self.script)], self.project,
                       stdin=stdin, env=self.env, timeout=20)

    def test_default_autostart_enabled_uses_unless_stopped(self):
        # version, type, cracked(y), name, world, seed, ram, max players, autostart(default yes)
        result = self.launch(["1.21", "1", "n", "", "", "", "2G", "", ""])
        self.assertEqual(result.returncode, 0, result.stdout + result.stderr)
        compose = (self.mc / "docker-compose.yml").read_text()
        self.assertIn('restart: unless-stopped', compose)
        calls = self.calls.read_text()
        self.assertIn("docker compose up -d", calls)

    def test_autostart_disabled_uses_no_restart_policy(self):
        result = self.launch(["1.21", "1", "n", "", "", "", "2G", "", "n"])
        self.assertEqual(result.returncode, 0, result.stdout + result.stderr)
        compose = (self.mc / "docker-compose.yml").read_text()
        self.assertTrue('restart: "no"' in compose or "restart: no" in compose)
        calls = self.calls.read_text()
        self.assertIn("docker compose up -d", calls)
        self.assertIn("docker update --restart=no minecraft-server", calls)


class BotAutostartSetupTests(unittest.TestCase):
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
        self.write_command("python3", '#!/bin/bash\necho configure >> "$TEST_CALLS"\nexit 0\n')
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

    def test_default_enables_bot_autostart(self):
        # lang, autostart default, backup policy
        result = self.launch(["1", "", "3"])
        self.assertEqual(result.returncode, 0, result.stdout + result.stderr)
        calls = self.calls.read_text()
        self.assertIn("systemctl enable bouloulou.service", calls)
        self.assertIn("systemctl restart bouloulou.service", calls)

    def test_no_disables_bot_autostart(self):
        result = self.launch(["1", "n", "3"])
        self.assertEqual(result.returncode, 0, result.stdout + result.stderr)
        calls = self.calls.read_text()
        self.assertNotIn("systemctl enable bouloulou.service", calls)
        self.assertIn("systemctl disable bouloulou.service", calls)
        self.assertIn("systemctl restart bouloulou.service", calls)


if __name__ == "__main__":
    unittest.main()
