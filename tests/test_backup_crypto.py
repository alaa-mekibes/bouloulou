import os
import pathlib
import shutil
import tempfile
import unittest

from tests.test_backup_flow import BackupServerStateTests, ROOT
from tests.test_update_flow import run, shell_path


class EncryptedBackupTests(BackupServerStateTests):
    def test_missing_key_never_stops_minecraft(self):
        self.key.unlink()
        result = self.backup()
        self.assertNotEqual(result.returncode, 0)
        self.assertEqual(self.docker_calls(), [])

    def test_failed_encryption_publishes_no_plaintext(self):
        self.write_command("gpg", "#!/bin/sh\nexit 3\n")
        result = self.backup()
        self.assertNotEqual(result.returncode, 0)
        backups = self.root / "backups"
        self.assertFalse(list(backups.glob("minecraft_*")))
        self.assertFalse(list(backups.glob(".minecraft_*")))
        self.assertFalse((backups / ".snapshot").exists())

    def test_only_encrypted_parts_are_published(self):
        result = self.backup()
        self.assertEqual(result.returncode, 0, result.stdout + result.stderr)
        directories = list((self.root / "backups").glob("minecraft_*"))
        self.assertEqual(len(directories), 1)
        self.assertTrue(list(directories[0].glob("*.7z.001.gpg")))
        self.assertFalse(list(directories[0].glob("*.7z.001")))

    def test_legacy_backups_survive_rotation(self):
        backups = self.root / "backups"
        backups.mkdir()
        legacy = backups / "minecraft_2001-01-01_00-00"
        legacy.mkdir()
        (legacy / "old.7z.001").write_bytes(b"legacy")
        for year in range(2010, 2015):
            old = backups / f"minecraft_{year}-01-01_00-00"
            old.mkdir()
            (old / "old.7z.001.gpg").write_bytes(b"old-encrypted")
        result = self.backup()
        self.assertEqual(result.returncode, 0, result.stdout + result.stderr)
        self.assertEqual((legacy / "old.7z.001").read_bytes(), b"legacy")
        self.assertEqual(len(list(backups.glob("minecraft_*/*.gpg"))), 5,
                         result.stdout + result.stderr)


@unittest.skipUnless(os.name == "posix" and shutil.which("7z") and shutil.which("gpg"),
                     "requires POSIX 7z and GnuPG")
class RealCryptoTests(BackupServerStateTests):
    def setUp(self):
        super().setUp()
        self.bin.joinpath("7z").unlink(missing_ok=True)
        self.bin.joinpath("gpg").unlink(missing_ok=True)
        gnupg_home = self.root / "gnupg"
        gnupg_home.mkdir(mode=0o700)
        self.env["GNUPGHOME"] = str(gnupg_home)
        self.key.write_text("real-crypto-fixture-secret\n", encoding="utf-8")
        (self.server / "data").mkdir()
        (self.server / "data" / "server.properties").write_text("rcon.password=fixture-only\n")

    def test_encrypted_round_trip_restores_secret(self):
        result = self.backup()
        self.assertEqual(result.returncode, 0, result.stdout + result.stderr)
        archive = next((self.root / "backups").glob("minecraft_*/*.7z.001.gpg"))
        self.assertNotIn(b"fixture-only", archive.read_bytes())
        self.assertFalse(list(archive.parent.glob("*.7z.001")))
        restored = self.root / "restored"
        restored.mkdir()
        decrypted = self.root / "decrypted.7z.001"
        decrypt = run(
            ["gpg", "--batch", "--yes", "--pinentry-mode", "loopback",
             "--passphrase-file", str(self.key), "--output", str(decrypted),
             "--decrypt", str(archive)], self.root, env=self.env,
        )
        self.assertEqual(decrypt.returncode, 0, decrypt.stderr)
        extracted = run(["7z", "x", str(decrypted), "-o" + str(restored), "-y"], self.root)
        self.assertEqual(extracted.returncode, 0, extracted.stderr)
        self.assertEqual((restored / "minecraft/data/server.properties").read_text(),
                         "rcon.password=fixture-only\n")

    def test_encrypted_restore_replaces_world_only_after_validation(self):
        result = self.backup()
        self.assertEqual(result.returncode, 0, result.stdout + result.stderr)
        archive = next((self.root / "backups").glob("minecraft_*/*.7z.001.gpg"))
        (self.server / "data" / "server.properties").write_text("changed\n")
        source = (ROOT / "scripts" / "restore_backup.sh").read_text(encoding="utf-8")
        for old, new in (
            ("/root/minecraft", str(self.server)),
            ("/root/backups", str(self.root / "backups")),
            ("/root/.config/bouloulou/backup.passphrase", str(self.key)),
        ):
            source = source.replace(old, new)
        script = self.root / "restore_backup.sh"
        script.write_text(source, encoding="utf-8")
        restored = run(["bash", str(script), str(archive.parent)], self.root,
                       input="y\n", env=self.env, timeout=30)
        self.assertEqual(restored.returncode, 0, restored.stdout + restored.stderr)
        self.assertEqual((self.server / "data" / "server.properties").read_text(),
                         "rcon.password=fixture-only\n")

    def test_wrong_passphrase_preserves_world(self):
        result = self.backup()
        self.assertEqual(result.returncode, 0, result.stdout + result.stderr)
        archive = next((self.root / "backups").glob("minecraft_*/*.7z.001.gpg"))
        (self.server / "original-world").write_bytes(b"unchanged")
        self.key.write_text("wrong-passphrase\n")
        source = (ROOT / "scripts" / "restore_backup.sh").read_text(encoding="utf-8")
        for old, new in (
            ("/root/minecraft", str(self.server)),
            ("/root/backups", str(self.root / "backups")),
            ("/root/.config/bouloulou/backup.passphrase", str(self.key)),
        ):
            source = source.replace(old, new)
        script = self.root / "restore_backup.sh"
        script.write_text(source, encoding="utf-8")
        restored = run(["bash", str(script), str(archive.parent)], self.root,
                       input="y\n", env=self.env, timeout=30)
        self.assertNotEqual(restored.returncode, 0)
        self.assertEqual((self.server / "original-world").read_bytes(), b"unchanged")


if __name__ == "__main__":
    unittest.main()
