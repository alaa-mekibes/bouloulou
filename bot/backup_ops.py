"""Inventory supported local Minecraft backup archives."""

import datetime
import os
from pathlib import Path
import re
import secrets
import stat
import subprocess
import threading
import time

try:
    from . import operation_lock
except ImportError:
    import operation_lock


BACKUP_DIR = Path("/root/backups")
BACKUP_ID = re.compile(
    r"minecraft_(\d{4}-\d{2}-\d{2})_(\d{2})-(\d{2})(?:-(\d{2}))?\Z"
)
RESTORE_SCRIPT = "/root/bouloulou/scripts/restore_backup.sh"
_confirmations = {}
_confirmation_lock = threading.Lock()


def _identity(archive):
    stat = archive.stat()
    return stat.st_dev, stat.st_ino, stat.st_size, stat.st_mtime_ns


def select_backup(backup_id):
    if not isinstance(backup_id, str):
        raise ValueError("Invalid backup selection.")
    match = BACKUP_ID.fullmatch(backup_id)
    if match is None:
        raise ValueError("Invalid backup selection.")
    try:
        datetime.datetime.strptime(
            match[1] + " " + match[2] + ":" + match[3] + ":" + (match[4] or "00"),
            "%Y-%m-%d %H:%M:%S",
        )
        directory = BACKUP_DIR / backup_id
        if directory.is_symlink() or not directory.is_dir():
            raise ValueError("Backup directory is unavailable.")
        archive = directory / (backup_id + ".7z")
        if archive.is_symlink() or not archive.is_file() or archive.stat().st_size <= 0:
            raise ValueError("Backup archive is unavailable.")
        volumes = [path for path in directory.iterdir()
                   if path.name.endswith(".7z") or ".7z." in path.name]
        if volumes != [archive]:
            raise ValueError("Only one new-format archive is supported.")
        return archive
    except OSError as exc:
        raise ValueError("Backup directory is unavailable.") from exc


def list_backups():
    if not BACKUP_DIR.exists():
        return []
    result = []
    for directory in BACKUP_DIR.iterdir():
        try:
            archive = select_backup(directory.name)
        except ValueError:
            continue
        result.append({"id": directory.name, "size_bytes": archive.stat().st_size})
    return sorted(result, key=lambda item: item["id"], reverse=True)


def validate_restore(backup_id):
    archive = select_backup(backup_id)
    before = _identity(archive)
    try:
        result = subprocess.run(
            ["/bin/bash", RESTORE_SCRIPT, "--validate", str(archive.parent)],
            capture_output=True, text=True, timeout=3600,
        )
    except (OSError, subprocess.TimeoutExpired) as exc:
        raise ValueError("Backup validation failed; the world is unchanged.") from exc
    if result.returncode or select_backup(backup_id) != archive or _identity(archive) != before:
        raise ValueError("Backup validation failed; the world is unchanged.")
    now = time.monotonic()
    with _confirmation_lock:
        for key, (_, _, expires) in list(_confirmations.items()):
            if expires <= now:
                del _confirmations[key]
        if len(_confirmations) >= 16:
            raise ValueError("Too many pending restore confirmations.")
        token = secrets.token_urlsafe(32)
        _confirmations[token] = (backup_id, before, now + 120)
    return token


def consume_restore(backup_id, token):
    if not isinstance(token, str) or len(token) > 128:
        raise ValueError("Restore confirmation is invalid or expired.")
    with _confirmation_lock:
        pending = _confirmations.pop(token, None)
    if pending is None or pending[0] != backup_id or pending[2] <= time.monotonic():
        raise ValueError("Restore confirmation is invalid or expired.")
    archive = select_backup(backup_id)
    if _identity(archive) != pending[1]:
        raise ValueError("The backup changed; validate it again before restoring.")
    return archive


def delete_backup(backup_id):
    # CLI and broker share this locked, identity-checked deletion.
    try:
        with operation_lock.acquire(operation_lock.LOCK_PATH) as lock_fd:
            if lock_fd is None:
                raise ValueError("Another server operation is in progress.")
            archive = select_backup(backup_id)
            identity = _identity(archive)
            flags = os.O_RDONLY | os.O_DIRECTORY | os.O_NOFOLLOW | os.O_CLOEXEC
            parent_fd = os.open(BACKUP_DIR, flags)
            try:
                directory_fd = os.open(backup_id, flags, dir_fd=parent_fd)
                try:
                    filename = backup_id + ".7z"
                    if os.listdir(directory_fd) != [filename]:
                        raise ValueError("Backup directory contains other files.")
                    file_fd = os.open(filename, os.O_RDONLY | os.O_NOFOLLOW |
                                      os.O_CLOEXEC, dir_fd=directory_fd)
                    try:
                        entry = os.fstat(file_fd)
                        if not stat.S_ISREG(entry.st_mode) or entry.st_nlink != 1 or (
                                entry.st_dev, entry.st_ino, entry.st_size,
                                entry.st_mtime_ns) != identity:
                            raise ValueError("The backup changed; nothing was deleted.")
                    finally:
                        os.close(file_fd)
                    os.unlink(filename, dir_fd=directory_fd)
                    os.rmdir(backup_id, dir_fd=parent_fd)
                finally:
                    os.close(directory_fd)
            finally:
                os.close(parent_fd)
    except OSError as exc:
        raise ValueError("Could not safely delete the backup.") from exc


def main(argv=None):
    import sys
    argv = sys.argv[1:] if argv is None else argv
    if argv == ["list"]:
        for item in list_backups():
            print(item["id"])
        return 0
    if len(argv) == 2 and argv[0] == "delete":
        try:
            delete_backup(argv[1])
        except ValueError as exc:
            print("[-] " + str(exc), file=sys.stderr)
            return 1
        print("[+] Deleted backup " + argv[1])
        return 0
    print("Usage: backup_ops.py list | delete BACKUP_ID", file=sys.stderr)
    return 2


if __name__ == "__main__":
    import sys
    sys.exit(main())
