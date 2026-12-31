"""Shared, safe operation lock for Python and the root-run shell scripts."""

from contextlib import contextmanager
import os
from pathlib import Path
import stat
import sys


LOCK_PATH = Path("/run/lock/bouloulou-operation.lock")


def _check_file(fd, path):
    parent = path.parent.stat()
    if (not stat.S_ISDIR(parent.st_mode) or parent.st_uid != os.geteuid() or
            parent.st_mode & (stat.S_IWGRP | stat.S_IWOTH) and
            not parent.st_mode & stat.S_ISVTX):
        raise OSError("Unsafe operation lock directory.")
    opened = os.fstat(fd)
    named = path.lstat()
    if (not stat.S_ISREG(opened.st_mode) or opened.st_uid != os.geteuid() or
            opened.st_nlink != 1 or opened.st_mode & (stat.S_IWGRP | stat.S_IWOTH) or
            (opened.st_dev, opened.st_ino) != (named.st_dev, named.st_ino) or
            not stat.S_ISREG(named.st_mode)):
        raise OSError("Unsafe operation lock file.")


def _open_file(path):
    path = Path(path)
    flags = os.O_RDWR | os.O_NONBLOCK | os.O_CLOEXEC | os.O_NOFOLLOW
    try:
        fd = os.open(path, flags | os.O_CREAT | os.O_EXCL, 0o600)
    except FileExistsError:
        fd = os.open(path, flags)
    try:
        _check_file(fd, path)
        return fd
    except BaseException:
        os.close(fd)
        raise


@contextmanager
def acquire(path=LOCK_PATH):
    import fcntl

    fd = _open_file(path)
    try:
        try:
            fcntl.flock(fd, fcntl.LOCK_EX | fcntl.LOCK_NB)
        except BlockingIOError:
            yield None
        else:
            try:
                yield fd
            finally:
                fcntl.flock(fd, fcntl.LOCK_UN)
    finally:
        os.close(fd)


def _message(mode, unsafe=False):
    if mode == "backup":
        print("Backup already running or another server operation is in progress, aborting."
              if not unsafe else "Unsafe operation lock; backup aborted.")
    else:
        print("[-] Another server operation is in progress." if not unsafe else
              "[-] Unsafe operation lock; restore aborted.", file=sys.stderr)


def main(argv=None):
    import fcntl

    argv = sys.argv[1:] if argv is None else argv
    if len(argv) == 2 and argv[0] == "verify":
        try:
            fd = int(argv[1])
            if fd < 3:
                return 1
            _check_file(fd, LOCK_PATH)
            fcntl.flock(fd, fcntl.LOCK_EX | fcntl.LOCK_NB)
            return 0
        except (OSError, ValueError):
            return 1
    if len(argv) < 3 or argv[0] != "run" or argv[1] not in ("backup", "restore"):
        return 1
    _, mode, script, *arguments = argv
    try:
        with acquire(LOCK_PATH) as fd:
            if fd is None:
                _message(mode)
                return 1
            os.set_inheritable(fd, True)
            env = os.environ.copy()
            env["BOULOULOU_OPERATION_FD"] = str(fd)
            os.execve("/bin/bash", ["/bin/bash", script, *arguments], env)
    except OSError:
        _message(mode, unsafe=True)
        return 1
    return 1


if __name__ == "__main__":
    sys.exit(main())
