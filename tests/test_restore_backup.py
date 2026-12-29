import os
import pathlib
import tempfile
import unittest
from types import SimpleNamespace

from tests.test_update_flow import run, shell_path


ROOT = pathlib.Path(__file__).resolve().parents[1]


class RestoreSafetyTests(unittest.TestCase):
    def setUp(self):
        self.temp = tempfile.TemporaryDirectory()
        self.addCleanup(self.temp.cleanup)
        self.root = pathlib.Path(self.temp.name)
        self.backups = self.root / "backups"
        self.backups.mkdir()
        self.server = self.root / "minecraft"
        self.server.mkdir()
        (self.server / "original-world").write_bytes(b"preserve original")
        self.key = self.root / "config" / "backup.passphrase"
        self.key.parent.mkdir(mode=0o700)
        self.key.write_text("fixture-key-for-tests\n")
        self.key.chmod(0o600)
        self.bin = self.root / "bin"
        self.bin.mkdir()
        self.env = dict(os.environ)
        self.env["PATH"] = str(self.bin) + os.pathsep + self.env.get("PATH", "")
        self.env["TEST_ROOT"] = shell_path(self.root)
        self.command("7z", """#!/bin/bash
case "$1" in
  t) exit 0 ;;
  x)
    for arg in "$@"; do case "$arg" in -o*) dest="${arg#-o}";; esac; done
    mkdir -p "$dest/minecraft"
    printf 'services: {}\\n' > "$dest/minecraft/docker-compose.yml" ;;
esac
""")
        self.command("gpg", "#!/bin/bash\nexit 2\n")
        self.command("docker", """#!/bin/bash
case "$1" in
  inspect) echo true ;;
  compose) exit 0 ;;
esac
""")
        if os.name == "nt":
            self.command("stat", """#!/bin/bash
case "$3" in */backup.passphrase) [ "$2" = '%a' ] && echo 600 || id -u ;; *) echo 700 ;; esac
""")
        self.archive = self.backups / "minecraft_2026-12-29_09-00"
        self.archive.mkdir()
        (self.archive / "minecraft.7z.001.gpg").write_bytes(b"encrypted")
        self.script = self.root / "restore_backup.sh"
        if (ROOT / "scripts" / "restore_backup.sh").exists():
            source = (ROOT / "scripts" / "restore_backup.sh").read_text(encoding="utf-8")
            for original, replacement in (
                ("/root/minecraft", shell_path(self.server)),
                ("/root/backups", shell_path(self.backups)),
                ("/root/.config/bouloulou/backup.passphrase", shell_path(self.key)),
            ):
                source = source.replace(original, replacement)
            self.script.write_text(source, encoding="utf-8")

    def restore(self, directory=None, confirm="y\n", env=None):
        result = run(
            ["bash", shell_path(self.script), shell_path(directory or self.archive)],
            self.root, input=confirm.encode(), text=False, env=env or self.env, timeout=20,
        )
        return SimpleNamespace(returncode=result.returncode,
                               stdout=result.stdout.decode(errors="replace"),
                               stderr=result.stderr.decode(errors="replace"))

    def command(self, name, body):
        script = self.bin / name
        script.write_text(body, encoding="utf-8")
        script.chmod(0o755)

    def original_world(self):
        self.assertEqual((self.server / "original-world").read_bytes(), b"preserve original")

    def test_invalid_selection_does_not_change_world(self):
        result = self.restore(self.root)
        self.assertNotEqual(result.returncode, 0)
        self.original_world()

    def test_wrong_key_does_not_change_world(self):
        result = self.restore()
        self.assertNotEqual(result.returncode, 0)
        self.assertIn("decryption failed", result.stderr.lower())
        self.original_world()

    def test_missing_middle_volume_does_not_change_world(self):
        (self.archive / "minecraft.7z.003.gpg").write_bytes(b"encrypted")
        result = self.restore()
        self.assertNotEqual(result.returncode, 0)
        self.assertIn("missing or unexpected", result.stderr.lower())
        self.original_world()

    def test_truncated_part_does_not_change_world(self):
        (self.archive / "minecraft.7z.001.gpg").write_bytes(b"")
        result = self.restore()
        self.assertNotEqual(result.returncode, 0)
        self.assertIn("empty or unsafe", result.stderr.lower())
        self.original_world()

    def test_legacy_plaintext_requires_explicit_warning(self):
        (self.archive / "minecraft.7z.001.gpg").unlink()
        (self.archive / "minecraft.7z.001").write_bytes(b"legacy")
        result = self.restore(confirm="n\n")
        self.assertIn("unencrypted", result.stdout.lower())
        self.original_world()

    def test_extraction_failure_preserves_original_world(self):
        self.command("gpg", """#!/bin/bash
while [ "$1" != --output ]; do shift; done
printf 'archive' > "$2"
""")
        self.command("7z", "#!/bin/bash\nexit 3\n")
        result = self.restore()
        self.assertNotEqual(result.returncode, 0)
        self.assertIn("archive test failed", result.stderr.lower())
        self.original_world()

    def test_failed_swap_recovers_old_world(self):
        self.command("gpg", """#!/bin/bash
while [ "$1" != --output ]; do shift; done
printf 'archive' > "$2"
""")
        self.command("docker", """#!/bin/bash
case "$1" in
  inspect) echo false ;;
  compose) exit 0 ;;
esac
""")
        self.command("mv", """#!/bin/bash
echo "$*" >> "$TEST_ROOT/mv.calls"
case "$*" in
  *'/extract/minecraft '* ) exit 3 ;;
esac
/usr/bin/mv "$@"
""")
        result = self.restore()
        log = self.root / "mv.calls"
        self.assertNotEqual(result.returncode, 0,
                            result.stdout + result.stderr +
                            (log.read_text() if log.exists() else "no mv calls"))
        self.original_world()

    @unittest.skipUnless(os.name == "posix", "requires POSIX signal handling")
    def test_sigterm_during_swap_recovers_old_world(self):
        self.command("gpg", """#!/bin/bash
while [ "$1" != --output ]; do shift; done
printf 'archive' > "$2"
""")
        self.command("docker", """#!/bin/bash
case "$1" in inspect) echo false ;; compose) exit 0 ;; esac
""")
        self.command("mv", """#!/bin/bash
case "$*" in
  *'/extract/minecraft '*) kill -TERM "$PPID"; exit 3 ;;
esac
/usr/bin/mv "$@"
""")
        result = self.restore()
        self.assertNotEqual(result.returncode, 0)
        self.original_world()

    def test_manager_delegates_restore_to_safe_script(self):
        manager = (ROOT / "scripts" / "manager.sh").read_text(encoding="utf-8")
        self.assertIn("restore_backup.sh", manager)
        self.assertNotIn('rm -rf "$MC_DIR"', manager)


if __name__ == "__main__":
    unittest.main()
