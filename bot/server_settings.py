"""Apply the default no-idle-pause policy without replacing other server settings."""

import os
import re
import stat
import sys
import tempfile
from pathlib import Path


def disable_default_pause(filename):
    path = Path(filename)
    if path.is_symlink() or not path.is_file():
        return False
    original = path.read_text(encoding="utf-8")
    matches = list(re.finditer(r"(?m)^pause-when-empty-seconds=60(?=\r?$)", original))
    if len(matches) != 1:
        return False
    updated = (original[:matches[0].start()] + "pause-when-empty-seconds=-1" +
               original[matches[0].end():])
    info = path.stat()
    temporary = None
    try:
        with tempfile.NamedTemporaryFile(
                mode="w", encoding="utf-8", newline="", dir=path.parent,
                prefix=".server.properties.", delete=False) as output:
            temporary = output.name
            output.write(updated)
            os.fchown(output.fileno(), info.st_uid, info.st_gid)
            os.fchmod(output.fileno(), stat.S_IMODE(info.st_mode))
        os.replace(temporary, path)
    finally:
        if temporary and os.path.exists(temporary):
            os.unlink(temporary)
    return True


if __name__ == "__main__":
    try:
        if disable_default_pause(sys.argv[1]):
            print("[i] Disabled the default Minecraft idle pause. Restart the server to apply it.")
    except (OSError, UnicodeError) as error:
        print(f"[-] Could not update Minecraft idle pause: {error}", file=sys.stderr)
        sys.exit(1)
