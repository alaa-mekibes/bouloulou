"""Artifact production is opt-in and never bundles runtime credentials."""

import hashlib
import json
import os
from pathlib import Path
import subprocess
import sys
import tempfile
import unittest
import zipfile


ROOT = Path(__file__).resolve().parents[1]
BUILDER = ROOT / "web/packaging/build.py"
VERIFIER = ROOT / "web/packaging/verify.py"


class DashboardAssetsTests(unittest.TestCase):
    def setUp(self):
        self.temporary = tempfile.TemporaryDirectory()
        self.addCleanup(self.temporary.cleanup)
        self.workspace = Path(self.temporary.name)
        self.source = self.workspace / "source"
        bot = self.source / "bot"
        bot.mkdir(parents=True)
        (self.source / "web").mkdir()
        for name in ('dashboard_broker.py', 'server_ops.py', 'operation_lock.py', 'backup_ops.py', 'bot_ops.py', 'mc_stats.py', 'server_settings.py', 'bot_config.py', 'fake_players.py'):
            (bot / name).write_text("# test source\n")
        (bot / ".telegram.env").write_text("BOT_TOKEN=private\n")
        (self.source / ".telegram.env").write_text("CHAT_ID=private\n")
        self.output = self.workspace / "out"
        self.fake_go = self.workspace / "go"
        self.fake_go.write_text(
            "#!/bin/sh\n"
            "if [ \"$1\" != build ]; then exit 4; fi\n"
            "while [ \"$#\" -gt 0 ]; do\n"
            "  if [ \"$1\" = -o ]; then shift; printf 'ELF-%s' \"$GOARCH\" > \"$1\"; exit 0; fi\n"
            "  shift\n"
            "done\nexit 5\n"
        )
        self.fake_go.chmod(0o755)

    def build(self):
        return subprocess.run(
            [sys.executable, str(BUILDER), "--source", str(self.source),
             "--output", str(self.output), "--tag", "v2.0.0", "--go", str(self.fake_go)],
            capture_output=True, text=True, check=False,
        )

    def test_artifact_manifest_pairs_binary_and_broker(self):
        result = self.build()
        self.assertEqual(result.returncode, 0, result.stderr)
        manifest = json.loads((self.output / "manifest.json").read_text())
        self.assertEqual((manifest["release"], manifest["protocol"]), ("v2.0.0", 1))
        for arch in ("amd64", "arm64"):
            pin = self.output / "manifest.sha256"
            verified = subprocess.run(
                [sys.executable, str(VERIFIER), "verify", "v2.0.0", arch,
                 str(pin), str(self.output)], capture_output=True, text=True,
            )
            self.assertEqual(verified.returncode, 0, verified.stderr)
            self.assertEqual((self.output / f"dashboard-linux-{arch}").read_bytes(),
                             f"ELF-{arch}".encode())
        digest = hashlib.sha256((self.output / "manifest.json").read_bytes()).hexdigest()
        self.assertEqual((self.output / "manifest.sha256").read_text().strip(), digest)

    def test_bundle_excludes_runtime_secrets(self):
        result = self.build()
        self.assertEqual(result.returncode, 0, result.stderr)
        with zipfile.ZipFile(self.output / "broker-v2.0.0.zip") as archive:
            self.assertEqual(sorted(archive.namelist()),
                             ['backup_ops.py', 'bot_config.py', 'bot_ops.py', 'dashboard_broker.py', 'fake_players.py', 'mc_stats.py', 'operation_lock.py', 'server_ops.py', 'server_settings.py'])
            self.assertNotIn(b"private", b"".join(archive.read(n) for n in archive.namelist()))

    def test_verifier_rejects_missing_second_architecture(self):
        result = self.build()
        self.assertEqual(result.returncode, 0, result.stderr)
        manifest_path = self.output / "manifest.json"
        manifest = json.loads(manifest_path.read_text())
        del manifest["artifacts"]["arm64"]
        manifest_path.write_text(json.dumps(manifest))
        (self.output / "manifest.sha256").write_text(
            hashlib.sha256(manifest_path.read_bytes()).hexdigest() + "\n")
        verified = subprocess.run(
            [sys.executable, str(VERIFIER), "verify", "v2.0.0", "amd64",
             str(self.output / "manifest.sha256"), str(self.output)],
            capture_output=True, text=True,
        )
        self.assertNotEqual(verified.returncode, 0)


if __name__ == "__main__":
    unittest.main()
