import tempfile
from contextlib import nullcontext
from pathlib import Path
import unittest
from unittest.mock import patch
import subprocess

from bot import backup_ops, dashboard_broker, server_ops


class BackupInventoryTests(unittest.TestCase):
    def setUp(self):
        temp = tempfile.TemporaryDirectory()
        self.addCleanup(temp.cleanup)
        self.backups = Path(temp.name)
        override = patch.object(backup_ops, "BACKUP_DIR", self.backups)
        override.start()
        self.addCleanup(override.stop)

    def test_lists_only_single_new_format_archives(self):
        supported = self.backups / "minecraft_2026-12-31_07-00"
        supported.mkdir()
        (supported / "minecraft_2026-12-31_07-00.7z").write_bytes(b"example")
        legacy = self.backups / "minecraft_2026-12-30_07-00"
        legacy.mkdir()
        (legacy / "minecraft_2026-12-30_07-00.7z.001").write_bytes(b"split")
        different = self.backups / "minecraft_2026-12-29_07-00"
        different.mkdir()
        (different / "other.7z").write_bytes(b"wrong")
        symlinked = self.backups / "minecraft_2026-12-28_07-00"
        symlinked.mkdir()
        (symlinked / "minecraft_2026-12-28_07-00.7z").symlink_to(
            supported / "minecraft_2026-12-31_07-00.7z")
        results = backup_ops.list_backups()
        self.assertEqual(results, [{"id": supported.name, "size_bytes": 7}])

    def test_rejects_traversal_and_symlinked_backup_directory(self):
        target = self.backups / "minecraft_2026-12-31_07-00"
        target.mkdir()
        (target / (target.name + ".7z")).write_bytes(b"safe")
        link = self.backups / "minecraft_2026-12-30_07-00"
        link.symlink_to(target, target_is_directory=True)
        for bad in ("../minecraft_2026-12-31_07-00", "minecraft_x",
                    link.name, "minecraft_2026-12-31_07-00/file"):
            with self.subTest(bad=bad), self.assertRaises(ValueError):
                backup_ops.select_backup(bad)
        self.assertEqual(backup_ops.select_backup(target.name),
                         target / (target.name + ".7z"))


class BackupDispatchTests(unittest.TestCase):
    def test_inventory_and_schedule_do_not_require_installed_server(self):
        with patch.object(server_ops, "MC_DIR", Path("/no/minecraft")), \
                patch.object(backup_ops, "list_backups", return_value=[
                    {"id": "minecraft_2026-12-31_07-00", "size_bytes": 7},
                ]), patch.object(server_ops, "_execute", return_value=
                        subprocess.CompletedProcess([], 0,
                            "Current schedule: Daily at 07:00\n", "")) as execute:
            self.assertEqual(server_ops.run("backup.list", {})["result"]["backups"][0]["size_bytes"], 7)
            self.assertEqual(server_ops.run("backup.schedule_get", {})["result"]["schedule"], "daily")
        execute.assert_called_once_with(
            ["/bin/bash", "/root/bouloulou/scripts/backup_schedule.sh", "show"])

    def test_schedule_set_accepts_only_presets(self):
        with patch.object(server_ops, "_execute", return_value=
                subprocess.CompletedProcess([], 0, "[✓] Automatic backups: disabled.", "")) as execute:
            self.assertEqual(server_ops.run("backup.schedule_set", {"schedule": "disabled"})[
                "result"]["schedule"], "disabled")
            execute.assert_called_once_with(
                ["/bin/bash", "/root/bouloulou/scripts/backup_schedule.sh", "set", "4"])
            for value in ("5", "custom", True, "../backup.sh"):
                self.assertEqual(server_ops.run("backup.schedule_set", {
                    "schedule": value})["error"]["code"], "bad_request")
            execute.assert_called_once()

    def test_create_uses_fixed_script_and_reports_archive_created(self):
        archive = {"id": "minecraft_2026-12-31_07-01", "size_bytes": 9}
        with patch.object(server_ops, "_execute", return_value=
                subprocess.CompletedProcess([], 0, "Created", "")) as execute,                 patch.object(backup_ops, "list_backups", side_effect=[[], [archive]]):
            result = server_ops.run("backup.create", {})
        self.assertEqual(result["result"]["created"], archive["id"])
        execute.assert_called_once_with(
            ["/bin/bash", "/root/bouloulou/scripts/backup.sh", "--now"], timeout=3600)
        with patch.object(server_ops, "_execute", return_value=
                subprocess.CompletedProcess([], 1, "notification failed", "")),                 patch.object(backup_ops, "list_backups", side_effect=[[], [archive]]):
            result = server_ops.run("backup.create", {})
        self.assertEqual(result["result"]["created"], archive["id"])
        self.assertIn("warning", result["result"])
        with patch.object(server_ops, "_execute", return_value=
                subprocess.CompletedProcess([], 1, "failed", "")),                 patch.object(backup_ops, "list_backups", side_effect=[[], []]):
            self.assertEqual(server_ops.run("backup.create", {})["error"]["code"],
                             "operation_failed")
        self.assertEqual(server_ops.run("backup.create", {"extra": True})["error"]["code"],
                         "bad_request")

    def test_restore_and_delete_dispatch_validate_then_execute(self):
        name = "minecraft_2026-12-31_07-00"
        archive = Path("/tmp") / name / (name + ".7z")
        with patch.object(backup_ops, "validate_restore", return_value="token1234567890123456789012") as validate:
            result = server_ops.run("backup.restore_validate", {"id": name})
        self.assertEqual(result["result"]["token"], "token1234567890123456789012")
        validate.assert_called_once_with(name)
        with patch.object(backup_ops, "consume_restore", return_value=archive) as consume,                 patch.object(server_ops, "_execute", return_value=
                        subprocess.CompletedProcess([], 0, "", "")) as execute:
            result = server_ops.run("backup.restore", {
                "id": name, "token": "token1234567890123456789012",
            })
        self.assertEqual(result["result"]["restored"], name)
        consume.assert_called_once_with(name, "token1234567890123456789012")
        execute.assert_called_once_with(
            ["/bin/bash", backup_ops.RESTORE_SCRIPT, "--confirmed", str(archive.parent)],
            timeout=3600)
        with patch.object(backup_ops, "consume_restore", side_effect=ValueError("expired")):
            result = server_ops.run("backup.restore", {
                "id": name, "token": "token1234567890123456789012",
            })
        self.assertEqual(result["error"]["code"], "bad_request")
        for args in ({"id": "../backup"}, {"id": name, "token": "short"},
                     {"id": name, "token": "token1234567890123456789012", "extra": 1}):
            self.assertEqual(server_ops.run("backup.restore", args)["error"]["code"],
                             "bad_request")
        with patch.object(backup_ops, "delete_backup") as delete:
            self.assertEqual(server_ops.run("backup.delete", {"id": name})["result"]["deleted"], name)
        delete.assert_called_once_with(name)
        with patch.object(backup_ops, "delete_backup",
                          side_effect=ValueError("Another server operation is in progress.")):
            self.assertEqual(server_ops.run("backup.delete", {"id": name})["error"]["code"],
                             "busy")
        self.assertEqual(server_ops.run("backup.delete", {"id": "bad"})["error"]["code"],
                         "bad_request")

    def test_broker_requires_v3_and_rejects_extraneous_arguments(self):
        with patch.object(dashboard_broker, "dashboard_uid", return_value=42), \
                patch.object(dashboard_broker.server_ops, "run", return_value={
                    "ok": True, "result": {"backups": []},
                }) as run:
            base = {"action": "backup.list", "args": {}}
            self.assertEqual(dashboard_broker.dispatch(
                dict(base, version=2), 42)["error"]["code"], "incompatible_version")
            self.assertEqual(dashboard_broker.dispatch(
                dict(base, version=3), 42)["result"], {"backups": []})
            self.assertEqual(dashboard_broker.dispatch({
                "version": 3, "action": "backup.schedule_set",
                "args": {"schedule": "custom"},
            }, 42)["error"]["code"], "bad_request")
            run.assert_called_once_with("backup.list", {})
            for action in ("backup.create", "backup.restore_validate",
                           "backup.restore", "backup.delete"):
                args = {"id": "minecraft_2026-12-31_07-00",
                        "token": "token1234567890123456789012"}
                if action == "backup.create":
                    args = {}
                self.assertEqual(dashboard_broker.dispatch({
                    "version": 2, "action": action, "args": args,
                }, 42)["error"]["code"], "incompatible_version")
            self.assertEqual(dashboard_broker.dispatch({
                "version": 3, "action": "backup.delete", "args": {"id": "../minecraft"},
            }, 42)["error"]["code"], "bad_request")
            self.assertEqual(dashboard_broker.dispatch({
                "version": 3, "action": "backup.restore", "args": {
                    "id": "minecraft_2026-12-31_07-00", "token": "short",
                },
            }, 42)["error"]["code"], "bad_request")


class RestoreConfirmationTests(unittest.TestCase):
    def setUp(self):
        temp = tempfile.TemporaryDirectory()
        self.addCleanup(temp.cleanup)
        self.root = Path(temp.name)
        self.name = "minecraft_2026-12-31_07-00"
        archive_dir = self.root / self.name
        archive_dir.mkdir()
        self.archive = archive_dir / (self.name + ".7z")
        self.archive.write_bytes(b"archive")
        self.override = patch.object(backup_ops, "BACKUP_DIR", self.root)
        self.override.start()
        self.addCleanup(self.override.stop)
        backup_ops._confirmations.clear()
        self.addCleanup(backup_ops._confirmations.clear)

    def test_validation_issues_one_use_token_bound_to_archive_identity(self):
        with patch.object(backup_ops.subprocess, "run", return_value=
                          subprocess.CompletedProcess([], 0, "", "")) as process:
            token = backup_ops.validate_restore(self.name)
        process.assert_called_once()
        self.assertEqual(backup_ops.consume_restore(self.name, token), self.archive)
        with self.assertRaises(ValueError):
            backup_ops.consume_restore(self.name, token)
        with patch.object(backup_ops.subprocess, "run", return_value=
                          subprocess.CompletedProcess([], 0, "", "")):
            changed = backup_ops.validate_restore(self.name)
        self.archive.write_bytes(b"changed archive")
        with self.assertRaises(ValueError):
            backup_ops.consume_restore(self.name, changed)

    def test_expired_or_failed_validation_never_authorizes_restore(self):
        with patch.object(backup_ops.subprocess, "run", return_value=
                          subprocess.CompletedProcess([], 1, "", "")):
            with self.assertRaises(ValueError):
                backup_ops.validate_restore(self.name)
        self.assertFalse(backup_ops._confirmations)
        with patch.object(backup_ops.subprocess, "run", return_value=
                          subprocess.CompletedProcess([], 0, "", "")), \
                patch.object(backup_ops.time, "monotonic", return_value=100):
            token = backup_ops.validate_restore(self.name)
        with patch.object(backup_ops.time, "monotonic", return_value=221):
            with self.assertRaises(ValueError):
                backup_ops.consume_restore(self.name, token)

    def test_delete_removes_only_selected_supported_backup(self):
        other = self.root / "minecraft_2026-12-30_07-00"
        other.mkdir()
        (other / (other.name + ".7z.001")).write_bytes(b"legacy")
        with patch.object(backup_ops.operation_lock, "acquire",
                          return_value=nullcontext(3)):
            backup_ops.delete_backup(self.name)
            with self.assertRaises(ValueError):
                backup_ops.delete_backup(other.name)
        self.assertFalse(self.archive.exists())
        self.assertEqual((other / (other.name + ".7z.001")).read_bytes(), b"legacy")

    def test_delete_rejects_busy_lock_and_extra_files_without_mutation(self):
        with patch.object(backup_ops.operation_lock, "acquire",
                          return_value=nullcontext(None)):
            with self.assertRaises(ValueError):
                backup_ops.delete_backup(self.name)
        self.assertTrue(self.archive.exists())
        (self.archive.parent / "other.txt").write_text("keep")
        with patch.object(backup_ops.operation_lock, "acquire",
                          return_value=nullcontext(3)):
            with self.assertRaises(ValueError):
                backup_ops.delete_backup(self.name)
        self.assertTrue(self.archive.exists())


if __name__ == "__main__":
    unittest.main()
