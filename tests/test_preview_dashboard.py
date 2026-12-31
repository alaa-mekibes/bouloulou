from pathlib import Path
import os
import shutil
import socket
import subprocess
import tempfile
import time
import unittest


SCRIPT = Path(__file__).resolve().parents[1] / "scripts" / "preview_dashboard.sh"


class PreviewDashboardScriptTests(unittest.TestCase):
    def test_launcher_is_bash_valid_and_documents_lifecycle(self):
        if os.name != "posix":
            self.skipTest("Preview launcher runs on Ubuntu")
        if not shutil.which("bash"):
            self.skipTest("Bash is required")
        check = subprocess.run(["bash", "-n", str(SCRIPT)], capture_output=True, text=True)
        self.assertEqual(check.returncode, 0, check.stderr)
        help_result = subprocess.run(["bash", str(SCRIPT), "--help"],
                                     capture_output=True, text=True)
        self.assertEqual(help_result.returncode, 0, help_result.stderr)
        for action in ("start", "restart", "stop", "status"):
            self.assertIn(action, help_result.stdout)

    def test_preview_has_separate_port_and_never_uses_sudo(self):
        content = SCRIPT.read_text(encoding="utf-8")
        self.assertIn("127.0.0.1:8788", content)
        self.assertNotIn("127.0.0.1:8787", content)
        self.assertNotIn("sudo ", content)
        self.assertIn("SO_REUSEADDR", content)

    @unittest.skipUnless(hasattr(socket, "AF_UNIX") and os.name == "posix", "Unix sockets required")
    def test_stop_removes_only_stale_owned_socket(self):
        with tempfile.TemporaryDirectory() as home:
            root = Path(home) / ".local/share/bouloulou-preview-8788"
            run = root / "run"
            run.mkdir(parents=True)
            (root / ".preview-owned").touch()
            path = str(run / "broker.sock")
            with socket.socket(socket.AF_UNIX) as listener:
                listener.bind(path)
            started = time.monotonic()
            result = subprocess.run(["bash", str(SCRIPT), "--remote", "stop"],
                                    env={**os.environ, "HOME": home},
                                    capture_output=True, text=True)
            self.assertEqual(result.returncode, 0, result.stderr)
            self.assertFalse(Path(path).exists())
            self.assertLess(time.monotonic() - started, 2)
