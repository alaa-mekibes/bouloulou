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
        source = (ROOT / "update.sh").read_text(encoding="utf-8")
        match = re.search(r"^DIRTY=\$\((.+?)\)\s*$", source, re.M)
        if not match:
            raise AssertionError("update.sh has no DIRTY guard line")
        cls.guard = shlex.split(match.group(1))

    def test_guard_ignores_executable_bit(self):
        self.assertIn("-c", self.guard)
        self.assertIn("core.fileMode=false", self.guard)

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

    def test_readme_documents_the_workaround(self):
        readme = (ROOT / "README.md").read_text(encoding="utf-8")
        self.assertEqual(readme.count("git config core.fileMode false"), 2)


if __name__ == "__main__":
    unittest.main()
