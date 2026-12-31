"""Build paired, checksummed dashboard assets; never publish a release."""

import argparse
import hashlib
import json
import os
from pathlib import Path
import re
import subprocess
import sys
import zipfile


TAG = re.compile(r"v[0-9]+\.[0-9]+\.[0-9]+\Z")
ARCHITECTURES = ("amd64", "arm64")
MODULES = ('dashboard_broker.py', 'server_ops.py', 'operation_lock.py', 'backup_ops.py', 'bot_ops.py', 'mc_stats.py', 'server_settings.py', 'bot_config.py', 'fake_players.py')


def sha256(path):
    digest = hashlib.sha256()
    with path.open("rb") as source:
        for block in iter(lambda: source.read(65536), b""):
            digest.update(block)
    return digest.hexdigest()


def build(source, output, tag, go):
    if not TAG.fullmatch(tag):
        raise ValueError("release must be a vMAJOR.MINOR.PATCH tag")
    version = source / "VERSION"
    if version.is_file() and version.read_text(encoding="utf-8").strip() != tag:
        raise ValueError("release tag does not match VERSION")
    if output.exists() and any(output.iterdir()):
        raise ValueError("output directory must be empty")
    for name in MODULES:
        if not (source / "bot" / name).is_file():
            raise ValueError(f"missing broker module: {name}")
    if not (source / "web").is_dir():
        raise ValueError("missing Go module directory")
    output.mkdir(parents=True, exist_ok=True)
    broker = output / f"broker-{tag}.zip"
    with zipfile.ZipFile(broker, "w") as archive:
        for name in MODULES:
            info = zipfile.ZipInfo(name, (1980, 1, 1, 0, 0, 0))
            info.external_attr = 0o100644 << 16
            info.compress_type = zipfile.ZIP_DEFLATED
            archive.writestr(info, (source / "bot" / name).read_bytes())

    artifacts = {}
    for architecture in ARCHITECTURES:
        binary = output / f"dashboard-linux-{architecture}"
        env = {**os.environ, "GOOS": "linux", "GOARCH": architecture,
               "CGO_ENABLED": "0"}
        subprocess.run(
            [go, "build", "-trimpath", "-ldflags=-buildid=", "-o",
             str(binary), "./cmd/dashboard"],
            cwd=source / "web", env=env, check=True,
        )
        artifacts[architecture] = {
            "dashboard": {"file": binary.name, "sha256": sha256(binary)},
            "broker": {"file": broker.name, "sha256": sha256(broker)},
        }
    manifest = output / "manifest.json"
    manifest.write_text(json.dumps({"release": tag, "protocol": 1,
                                    "artifacts": artifacts},
                                   sort_keys=True, separators=(",", ":")) + "\n",
                        encoding="utf-8")
    (output / "manifest.sha256").write_text(sha256(manifest) + "\n", encoding="ascii")


def main(argv):
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("--source", required=True, type=Path)
    parser.add_argument("--output", required=True, type=Path)
    parser.add_argument("--tag", required=True)
    parser.add_argument("--go", default="go")
    args = parser.parse_args(argv)
    try:
        build(args.source.resolve(), args.output.resolve(), args.tag, args.go)
    except (ValueError, OSError, subprocess.CalledProcessError) as error:
        print(f"dashboard artifact build failed: {error}", file=sys.stderr)
        return 1
    return 0


if __name__ == "__main__":
    sys.exit(main(sys.argv[1:]))
