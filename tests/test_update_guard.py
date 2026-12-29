import os
import pathlib
import re
import shlex
import subprocess
import tempfile
import unittest

ROOT = pathlib.Path(__file__).resolve().parents[1]


def git(args, cwd):
    return subprocess.run(args, cwd=cwd, check=True, capture_output=True, text=True).stdout


class UpdateGuardTests(unittest.TestCase):
    @classmethod
    def setUpClass(cls):
        source = (ROOT / "scripts" / "update.sh").read_text(encoding="utf-8")
        match = re.search(r"^DIRTY=\$\((.+?)\)\s*$", source, re.M)
        if not match:
            raise AssertionError("update.sh has no DIRTY guard line")
        cls.guard = shlex.split(match.group(1))
        checkout = re.search(r"^if ! (.+?) checkout --detach \"\$TARGET_COMMIT\"; then$", source, re.M)
        if not checkout:
            raise AssertionError("update.sh has no checkout line")
        cls.checkout = shlex.split(checkout.group(1))
        rollback = re.search(r"^  if ! (.+?) checkout --detach \"\$OLD_COMMIT\"", source, re.M)
        if not rollback:
            raise AssertionError("update.sh has no rollback checkout line")
        cls.rollback = shlex.split(rollback.group(1))

    def test_guard_ignores_executable_bit(self):
        self.assertIn("-c", self.guard)
        self.assertIn("core.fileMode=false", self.guard)

    def test_checkout_and_rollback_ignore_executable_bit(self):
        for command in (self.checkout, self.rollback):
            with self.subTest(command=command):
                self.assertIn("-c", command)
                self.assertIn("core.fileMode=false", command)

    def test_guard_still_detects_content_changes(self):
        with tempfile.TemporaryDirectory() as tmp:
            git(["git", "init", "-q"], tmp)
            git(["git", "config", "user.email", "test@example.com"], tmp)
            git(["git", "config", "user.name", "Test"], tmp)
            script = pathlib.Path(tmp) / "manager.sh"
            script.write_text("#!/bin/bash\necho one\n", encoding="utf-8")
            os.chmod(script, 0o644)
            git(["git", "add", "manager.sh"], tmp)
            git(["git", "commit", "-qm", "init"], tmp)

            # Windows has no POSIX executable bit, so only Linux can reproduce
            # the chmod-only dirty state that users see on their Ubuntu server.
            if os.name == "posix":
                os.chmod(script, 0o755)
                linux_view = git(
                    ["git", "-c", "core.fileMode=true", "status", "--porcelain",
                     "--untracked-files=no"], tmp)
                self.assertIn("manager.sh", linux_view)
                self.assertEqual(git(self.guard, tmp).strip(), "")

            script.write_text("#!/bin/bash\necho two\n", encoding="utf-8")
            self.assertIn("manager.sh", git(self.guard, tmp))

    @unittest.skipUnless(os.name == "posix", "requires POSIX executable bit")
    def test_checkout_succeeds_with_chmod_only_local_change(self):
        with tempfile.TemporaryDirectory() as tmp:
            git(["git", "init", "-q"], tmp)
            git(["git", "config", "user.email", "test@example.com"], tmp)
            git(["git", "config", "user.name", "Test"], tmp)
            git(["git", "config", "core.fileMode", "true"], tmp)
            script = pathlib.Path(tmp) / "manager.sh"
            script.write_text("#!/bin/bash\necho one\n", encoding="utf-8")
            os.chmod(script, 0o644)
            git(["git", "add", "manager.sh"], tmp)
            git(["git", "commit", "-qm", "v1"], tmp)
            git(["git", "tag", "v1"], tmp)

            script.write_text("#!/bin/bash\necho two\n", encoding="utf-8")
            git(["git", "add", "manager.sh"], tmp)
            git(["git", "commit", "-qm", "v2"], tmp)
            git(["git", "tag", "v2"], tmp)
            git(["git", "checkout", "-q", "--detach", "v1"], tmp)

            os.chmod(script, 0o755)
            self.assertEqual(git(self.guard, tmp).strip(), "")
            with self.assertRaises(subprocess.CalledProcessError):
                git(["git", "checkout", "--detach", "v2"], tmp)

            git(self.checkout + ["checkout", "--detach", "v2"], tmp)
            self.assertEqual(script.read_text(encoding="utf-8"), "#!/bin/bash\necho two\n")


if __name__ == "__main__":
    unittest.main()
