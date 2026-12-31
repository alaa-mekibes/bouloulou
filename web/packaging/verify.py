"""Fail-closed verifier for an opt-in, release-pinned dashboard artifact pair."""

import hashlib
import json
from pathlib import Path
import re
import sys
import zipfile


BROKER_FILES = {'dashboard_broker.py', 'server_ops.py', 'operation_lock.py', 'backup_ops.py', 'bot_ops.py', 'mc_stats.py', 'server_settings.py', 'bot_config.py', 'fake_players.py'}
HASH = re.compile(r"[0-9a-f]{64}\Z")
TAG = re.compile(r"v[0-9]+\.[0-9]+\.[0-9]+\Z")


def digest(path):
    hasher = hashlib.sha256()
    with path.open("rb") as stream:
        for block in iter(lambda: stream.read(65536), b""):
            hasher.update(block)
    return hasher.hexdigest()


def verify(tag, architecture, trusted_pin, directory):
    if not TAG.fullmatch(tag) or architecture not in {"amd64", "arm64"}:
        raise ValueError("unsupported release or architecture")
    directory = Path(directory)
    trusted_pin = Path(trusted_pin).read_text(encoding="ascii").strip()
    if not HASH.fullmatch(trusted_pin):
        raise ValueError("missing or malformed trusted manifest pin")
    manifest_path = directory / "manifest.json"
    if digest(manifest_path) != trusted_pin:
        raise ValueError("manifest provenance check failed")
    manifest = json.loads(manifest_path.read_text(encoding="utf-8"))
    if (type(manifest) is not dict or set(manifest) != {"release", "protocol", "artifacts"}
            or manifest["release"] != tag or type(manifest["protocol"]) is not int
            or manifest["protocol"] != 1):
        raise ValueError("incompatible artifact manifest")
    artifacts = manifest["artifacts"]
    if not isinstance(artifacts, dict) or set(artifacts) != {"amd64", "arm64"}:
        raise ValueError("manifest must contain both supported architectures")
    pair = artifacts[architecture]
    if not isinstance(pair, dict) or set(pair) != {"dashboard", "broker"}:
        raise ValueError("incomplete artifact pair")
    expected_names = {
        "dashboard": f"dashboard-linux-{architecture}",
        "broker": f"broker-{tag}.zip",
    }
    for kind, expected_name in expected_names.items():
        item = pair[kind]
        if (not isinstance(item, dict) or set(item) != {"file", "sha256"}
                or item["file"] != expected_name or not isinstance(item["sha256"], str)
                or not HASH.fullmatch(item["sha256"])):
            raise ValueError("invalid artifact metadata")
        path = directory / expected_name
        if path.is_symlink() or not path.is_file() or path.stat().st_size > 40 * 1024 * 1024:
            raise ValueError("missing or oversized artifact")
        if digest(path) != item["sha256"]:
            raise ValueError("artifact checksum mismatch")
    with zipfile.ZipFile(directory / expected_names["broker"]) as archive:
        members = archive.infolist()
        if (len(members) != len(BROKER_FILES)
                or {member.filename for member in members} != BROKER_FILES
                or any(member.file_size > 256 * 1024
                       or (member.external_attr >> 16) & 0o170000 not in (0, 0o100000)
                       for member in members)):
            raise ValueError("broker bundle contains unexpected files")
        for member in members:
            if len(archive.read(member)) != member.file_size:
                raise ValueError("broker bundle is invalid")
    return expected_names


def main(argv):
    if len(argv) != 5 or argv[0] != "verify":
        print("usage: verify.py verify TAG ARCH TRUSTED_SHA256 DIRECTORY", file=sys.stderr)
        return 2
    try:
        verify(*argv[1:])
    except (OSError, ValueError, UnicodeError, KeyError, TypeError,
            zipfile.BadZipFile) as error:
        print(f"dashboard artifact verification failed: {error}", file=sys.stderr)
        return 1
    return 0


if __name__ == "__main__":
    sys.exit(main(sys.argv[1:]))
