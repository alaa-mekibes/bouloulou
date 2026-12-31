import os
import json
import signal
from pathlib import Path
import shutil
import subprocess
import sys
import tempfile
import time
import types
import unittest
from unittest import mock

from bot import server_ops
from bot import operation_lock


ROOT = Path(__file__).resolve().parents[1]


class LockingTests(unittest.TestCase):
    def setUp(self):
        self.temp = tempfile.TemporaryDirectory()
        self.addCleanup(self.temp.cleanup)
        self.root = Path(self.temp.name)
        self.server = self.root / "minecraft"
        self.server.mkdir()
        (self.server / "docker-compose.yml").write_text("services: {}\n")
        self.common = self.root / "operation.lock"
        self.legacy = self.root / "backup.lock"

    def broker(self, action="server.restart"):
        with mock.patch.object(server_ops, "MC_DIR", self.server), \
             mock.patch.object(server_ops, "OPERATION_LOCK", self.common, create=True), \
             mock.patch.object(server_ops, "_execute", side_effect=self.fake_docker):
            return server_ops.run(action, {})

    @staticmethod
    def fake_docker(argv, timeout=15):
        if argv[:2] == ["docker", "ps"]:
            return subprocess.CompletedProcess(argv, 0, "minecraft-server\n", "")
        raise AssertionError("power command must not execute while locked")

    def test_failed_lock_leaves_state_unchanged(self):
        fake_fcntl = types.SimpleNamespace(LOCK_EX=2, LOCK_NB=4, LOCK_UN=8,
                                           flock=mock.Mock(side_effect=BlockingIOError()))
        owner = os.geteuid() if os.name == "posix" else 0
        with mock.patch.dict(sys.modules, {"fcntl": fake_fcntl}), \
             mock.patch.object(operation_lock.os, "O_NOFOLLOW", 0, create=True), \
             mock.patch.object(operation_lock.os, "O_NONBLOCK", 0, create=True), \
             mock.patch.object(operation_lock.os, "O_CLOEXEC", 0, create=True), \
             mock.patch.object(operation_lock.os, "geteuid", lambda: owner, create=True), \
             mock.patch.object(operation_lock, "_check_file",
                               wraps=operation_lock._check_file if os.name == "posix"
                               else lambda *_: None):
            result = self.broker()
        self.assertEqual(result["error"]["code"], "busy")
        self.assertFalse((self.root / "docker.called").exists())


@unittest.skipUnless(os.name == "posix" and shutil.which("flock"),
                     "requires POSIX flock")
class CrossInterfaceTests(LockingTests):
    def setUp(self):
        super().setUp()
        self.bin = self.root / "bin"
        self.bin.mkdir()
        self.env = os.environ.copy()
        self.env["PATH"] = str(self.bin) + os.pathsep + self.env.get("PATH", "")
        self.write_command("docker", "#!/bin/sh\nprintf '%s\\n' \"$*\" >> \"$DOCKER_CALLS\"\n"
                           "if [ \"$1\" = inspect ]; then echo true; fi\n")
        self.env["DOCKER_CALLS"] = str(self.root / "docker.calls")
        self.write_command("curl", '#!/bin/sh\necho \'{"ok":true}\'\n')
        self.write_command("7z", "#!/bin/sh\n"
                           "if [ \"$1\" = t ]; then touch \"$READY\"; "
                           "while [ ! -f \"$RELEASE\" ]; do sleep .05; done; fi\n"
                           "if [ \"$1\" = x ]; then "
                           "for arg in \"$@\"; do case \"$arg\" in -o*) "
                           "mkdir -p \"${arg#-o}/minecraft\"; "
                           "touch \"${arg#-o}/minecraft/docker-compose.yml\";; esac; done; fi\n"
                           "if [ \"$1\" = a ]; then "
                           "for arg in \"$@\"; do case \"$arg\" in */minecraft_*.7z) "
                           "printf archive > \"$arg\";; esac; done; fi\n")
        self.env["READY"] = str(self.root / "ready")
        self.env["RELEASE"] = str(self.root / "release")
        self.env_file = self.root / ".telegram.env"
        self.env_file.write_text('BOT_TOKEN="123:dummy"\nCHAT_ID="-100111"\n')
        shutil.copyfile(ROOT / "bot" / "bot_config.py", self.root / "bot_config.py")
        self.backups = self.root / "backups"
        self.backups.mkdir()
        self.selected = self.backups / "minecraft_2026-12-30_12-00"
        self.selected.mkdir()
        (self.selected / "world.7z").write_bytes(b"archive")
        self.backup_script = self.fixture("backup.sh")
        self.restore_script = self.fixture("restore_backup.sh")
        helper = (ROOT / "bot" / "operation_lock.py").read_text().replace(
            "/run/lock/bouloulou-operation.lock", str(self.common))
        (self.root / "operation_lock.py").write_text(helper)
        cli_source = (ROOT / "bot" / "server_ops.py").read_text().replace(
            'Path("/root/minecraft")', f'Path("{self.server}")'
        ).replace("/run/lock/bouloulou-operation.lock", str(self.common))
        self.cli_script = self.root / "server_ops.py"
        self.cli_script.write_text(cli_source)
        for helper in ("backup_ops.py", "bot_ops.py", "fake_players.py", "mc_stats.py", "server_settings.py"):
            shutil.copyfile(ROOT / "bot" / helper, self.root / helper)

    def write_command(self, name, text):
        path = self.bin / name
        path.write_text(text)
        path.chmod(0o755)

    def fixture(self, name):
        source = (ROOT / "scripts" / name).read_text()
        for original, replacement in (
            ("/run/lock/bouloulou-operation.lock", str(self.common)),
            ("/tmp/mc_backup.lock", str(self.legacy)),
            ("/root/minecraft", str(self.server)),
            ("/root/backups", str(self.backups)),
            ("/root/bouloulou/.telegram.env", str(self.env_file)),
            ("/root/bouloulou/bot/bot_config.py", str(self.root / "bot_config.py")),
            ("/root/bouloulou/bot/operation_lock.py", str(self.root / "operation_lock.py")),
        ):
            source = source.replace(original, replacement)
        path = self.root / name
        path.write_text(source)
        return path

    def launch(self, path, *args, input=None):
        process = subprocess.Popen(["bash", str(path), *map(str, args)], env=self.env,
                                   stdin=subprocess.PIPE if input else subprocess.DEVNULL,
                                   stdout=subprocess.PIPE, stderr=subprocess.PIPE, text=True,
                                   start_new_session=True)
        self.addCleanup(self.stop_process, process)
        return process

    @staticmethod
    def stop_process(process):
        if process.poll() is None:
            os.killpg(process.pid, signal.SIGKILL)
            process.communicate(timeout=5)

    def wait_ready(self):
        for _ in range(100):
            if (self.root / "ready").exists():
                return
            time.sleep(.05)
        self.fail("fake command did not reach its pause point")

    def broker_success(self):
        with mock.patch.object(server_ops, "MC_DIR", self.server), \
             mock.patch.object(server_ops, "OPERATION_LOCK", self.common), \
             mock.patch.object(server_ops, "_execute", return_value=subprocess.CompletedProcess(
                 [], 0, "minecraft-server\n", "")):
            self.assertTrue(server_ops.run("server.restart", {})["ok"])

    def test_hostile_lock_entries_fail_without_truncation_or_mutation(self):
        victim = self.root / "victim"
        victim.write_text("leave this intact\n")
        self.common.symlink_to(victim)
        for script, args in ((self.backup_script, ("--now",)),
                             (self.restore_script, (self.selected,))):
            with self.subTest(script=script.name):
                attempt = subprocess.run(["bash", str(script), *map(str, args)],
                                         env=self.env, capture_output=True, text=True, timeout=5)
                self.assertNotEqual(attempt.returncode, 0)
                self.assertEqual(victim.read_text(), "leave this intact\n")
                self.assertFalse((self.root / "docker.calls").exists())
        self.assertEqual(self.broker()["error"]["code"], "unavailable")
        self.common.unlink()
        self.common.hardlink_to(victim)
        self.assertEqual(self.broker()["error"]["code"], "unavailable")
        self.assertEqual(victim.read_text(), "leave this intact\n")

    def test_untrusted_owner_permissions_and_nonregular_entries_are_rejected(self):
        self.common.write_text("sentinel")
        with mock.patch.object(os, "geteuid", return_value=os.geteuid() + 1):
            self.assertEqual(self.broker()["error"]["code"], "unavailable")
        self.common.chmod(0o666)
        self.assertEqual(self.broker()["error"]["code"], "unavailable")
        self.common.unlink()
        self.common.mkdir()
        self.assertEqual(self.broker()["error"]["code"], "unavailable")
        attempt = subprocess.run(["bash", str(self.backup_script), "--now"],
                                 env=self.env, capture_output=True, text=True, timeout=5)
        self.assertNotEqual(attempt.returncode, 0)
        self.assertFalse((self.root / "docker.calls").exists())

    def test_group_writable_nonsticky_lock_directory_is_rejected(self):
        directory = self.root / "group-writable"
        directory.mkdir()
        directory.chmod(0o770)
        self.common = directory / "operation.lock"
        self.assertEqual(self.broker()["error"]["code"], "unavailable")

    def test_backup_signal_holds_lock_through_cleanup_restart(self):
        self.write_command("docker", """#!/bin/bash
case "$1 $2" in
  'inspect -f') [ -f "$STOP_RELEASE" ] && echo false || echo true ;;
  'compose stop') touch "$STOP_READY"; while [ ! -f "$STOP_RELEASE" ]; do sleep .05; done ;;
  'compose start') touch "$READY"; while [ ! -f "$RELEASE" ]; do sleep .05; done ;;
esac
""")
        self.env["STOP_READY"] = str(self.root / "stop.ready")
        self.env["STOP_RELEASE"] = str(self.root / "stop.release")
        backup = self.launch(self.backup_script, "--now")
        try:
            for _ in range(100):
                if (self.root / "stop.ready").exists():
                    break
                time.sleep(.05)
            else:
                self.fail("backup did not reach stop")
            backup.send_signal(signal.SIGTERM)
            (self.root / "stop.release").touch()
            self.wait_ready()
            self.assertEqual(self.broker()["error"]["code"], "busy")
            legacy = subprocess.run(["flock", "-n", str(self.legacy), "true"],
                                    capture_output=True, timeout=5)
            self.assertNotEqual(legacy.returncode, 0)
        finally:
            (self.root / "stop.release").touch()
            (self.root / "release").touch()
            backup.communicate(timeout=15)
        self.assertEqual(backup.returncode, 143)
        self.broker_success()

    def test_restore_rollback_holds_lock_until_recovery_finishes(self):
        (self.server / "original-world").write_text("unchanged")
        self.write_command("docker", """#!/bin/bash
case "$1 $2" in
  'inspect -f') [ -f "$STOPPED" ] && echo false || echo true ;;
  'compose stop') touch "$STOPPED" ;;
  'compose up')
    if [ ! -f "$UP_FAILED" ]; then touch "$UP_FAILED"; exit 1; fi
    touch "$READY"
    while [ ! -f "$RELEASE" ]; do sleep .05; done ;;
esac
""")
        self.env["STOPPED"] = str(self.root / "stopped")
        self.env["UP_FAILED"] = str(self.root / "up.failed")
        self.write_command("7z", """#!/bin/bash
case "$1" in
  t) exit 0 ;;
  x) for arg in "$@"; do case "$arg" in -o*) mkdir -p "${arg#-o}/minecraft"
       touch "${arg#-o}/minecraft/docker-compose.yml";; esac; done ;;
esac
""")
        restore = self.launch(self.restore_script, self.selected, input=True)
        try:
            restore.stdin.write("y\n")
            restore.stdin.flush()
            self.wait_ready()
            self.assertEqual(self.broker()["error"]["code"], "busy")
        finally:
            (self.root / "release").touch()
            restore.communicate(timeout=15)
        self.assertNotEqual(restore.returncode, 0)
        self.assertEqual((self.server / "original-world").read_text(), "unchanged")
        self.broker_success()

    def test_backup_lock_blocks_cli_and_broker_restart(self):
        self.write_command("curl", "#!/bin/sh\ntouch \"$READY\"\n"
                           "while [ ! -f \"$RELEASE\" ]; do sleep .05; done\n"
                           "echo '{\"ok\":true}'\n")
        backup = self.launch(self.backup_script, "--now")
        try:
            self.wait_ready()
            self.assertEqual(self.broker()["error"]["code"], "busy")
            cli = subprocess.run([sys.executable, str(self.cli_script),
                                  "server.restart"], capture_output=True, text=True,
                                 timeout=5, env=self.env)
            self.assertNotEqual(cli.returncode, 0)
            self.assertEqual(json.loads(cli.stdout)["error"]["code"], "busy")
        finally:
            (self.root / "release").touch()
            output, errors = backup.communicate(timeout=15)
            self.assertEqual(backup.returncode, 0, output + errors)

    def test_restore_blocks_backup_and_restart(self):
        restore = self.launch(self.restore_script, self.selected, input=True)
        try:
            self.wait_ready()
            self.assertEqual(self.broker()["error"]["code"], "busy")
            backup = subprocess.run(["bash", str(self.backup_script), "--now"],
                                    env=self.env, capture_output=True, text=True, timeout=5)
            self.assertNotEqual(backup.returncode, 0)
            self.assertFalse((self.root / "docker.calls").exists())
        finally:
            (self.root / "release").touch()
            output, errors = restore.communicate(input="n\n", timeout=15)
            self.assertEqual(restore.returncode, 0, output + errors)

    def test_backup_still_holds_legacy_lock(self):
        self.write_command("curl", "#!/bin/sh\ntouch \"$READY\"\n"
                           "while [ ! -f \"$RELEASE\" ]; do sleep .05; done\n"
                           "echo '{\"ok\":true}'\n")
        backup = self.launch(self.backup_script, "--now")
        try:
            self.wait_ready()
            attempt = subprocess.run(["flock", "-n", str(self.legacy), "true"],
                                     capture_output=True, timeout=5)
            self.assertNotEqual(attempt.returncode, 0)
        finally:
            (self.root / "release").touch()
            output, errors = backup.communicate(timeout=15)
            self.assertEqual(backup.returncode, 0, output + errors)
