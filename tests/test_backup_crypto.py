import os
import shutil
import unittest

from tests.test_backup_flow import BackupServerStateTests, ROOT
from tests.test_update_flow import run


class PlaintextBackupTests(BackupServerStateTests):
    def test_backup_needs_no_encryption_key_or_gpg(self):
        self.write_command("gpg", "#!/bin/sh\nexit 3\n")
        result = self.backup()
        self.assertEqual(result.returncode, 0, result.stdout + result.stderr)
        self.assertEqual(len(list((self.root / "backups").glob("minecraft_*/*.7z"))), 1)

    def test_only_one_plaintext_archive_is_published(self):
        result = self.backup()
        self.assertEqual(result.returncode, 0, result.stdout + result.stderr)
        directories = list((self.root / "backups").glob("minecraft_*"))
        self.assertEqual(len(directories), 1)
        self.assertEqual(len(list(directories[0].iterdir())), 1)
        self.assertEqual(len(list(directories[0].glob("*.7z"))), 1)

    def test_old_formats_survive_plaintext_rotation(self):
        backups = self.root / "backups"
        backups.mkdir()
        encrypted = backups / "minecraft_2001-01-01_00-00"
        encrypted.mkdir()
        (encrypted / "old.7z.001.gpg").write_bytes(b"old-encrypted")
        split = backups / "minecraft_2002-01-01_00-00"
        split.mkdir()
        (split / "old.7z.001").write_bytes(b"old-split")
        for year in range(2010, 2015):
            directory = backups / f"minecraft_{year}-01-01_00-00"
            directory.mkdir()
            (directory / "minecraft.7z").write_bytes(b"old-single")
        result = self.backup()
        self.assertEqual(result.returncode, 0, result.stdout + result.stderr)
        self.assertEqual((encrypted / "old.7z.001.gpg").read_bytes(), b"old-encrypted")
        self.assertEqual((split / "old.7z.001").read_bytes(), b"old-split")
        self.assertEqual(len(list(backups.glob("minecraft_*/*.7z"))), 5)
        self.assertFalse((backups / "minecraft_2010-01-01_00-00").exists())


@unittest.skipUnless(os.name == "posix" and shutil.which("7z"), "requires POSIX 7z")
class RealArchiveTests(BackupServerStateTests):
    def setUp(self):
        super().setUp()
        self.bin.joinpath("7z").unlink(missing_ok=True)
        (self.server / "data").mkdir()
        (self.server / "data" / "server.properties").write_text(
            "rcon.password=fixture-only\n", encoding="utf-8")

    def test_plaintext_round_trip_restores_world(self):
        result = self.backup()
        self.assertEqual(result.returncode, 0, result.stdout + result.stderr)
        archive = next((self.root / "backups").glob("minecraft_*/*.7z"))
        restored = self.root / "restored"
        restored.mkdir()
        extracted = run(["7z", "x", str(archive), "-o" + str(restored), "-y"], self.root)
        self.assertEqual(extracted.returncode, 0, extracted.stderr)
        self.assertEqual((restored / "minecraft/data/server.properties").read_text(),
                         "rcon.password=fixture-only\n")

    def test_plaintext_restore_replaces_world_only_after_validation(self):
        result = self.backup()
        self.assertEqual(result.returncode, 0, result.stdout + result.stderr)
        archive = next((self.root / "backups").glob("minecraft_*/*.7z"))
        (self.server / "data" / "server.properties").write_text("changed\n", encoding="utf-8")
        source = (ROOT / "scripts" / "restore_backup.sh").read_text(encoding="utf-8")
        source = source.replace("/root/minecraft", str(self.server))
        source = source.replace("/root/backups", str(self.root / "backups"))
        source = source.replace("/run/lock/bouloulou-operation.lock",
                                str(self.root / "operation.lock"))
        source = source.replace("/root/bouloulou/bot/operation_lock.py",
                                str(self.root / "operation_lock.py"))
        script = self.root / "restore_backup.sh"
        script.write_text(source, encoding="utf-8")
        restored = run(["bash", str(script), str(archive.parent)], self.root,
                       input="y\n", env=self.env, timeout=30)
        self.assertEqual(restored.returncode, 0, restored.stdout + restored.stderr)
        self.assertEqual((self.server / "data" / "server.properties").read_text(),
                         "rcon.password=fixture-only\n")


if __name__ == "__main__":
    unittest.main()
