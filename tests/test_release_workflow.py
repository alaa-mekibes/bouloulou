import pathlib
import unittest


ROOT = pathlib.Path(__file__).resolve().parents[1]


class ReleaseWorkflowTests(unittest.TestCase):
    def test_shell_scripts_use_lf(self):
        self.assertEqual(
            (ROOT / ".gitattributes").read_text(encoding="utf-8").strip(),
            "*.sh text eol=lf",
        )

    def test_gitlab_tag_ci_checks_version(self):
        source = (ROOT / ".gitlab-ci.yml").read_text(encoding="utf-8")
        self.assertIn('CI_COMMIT_BRANCH == "main"', source)
        self.assertIn("CI_COMMIT_TAG", source)
        self.assertIn('$(cat VERSION)', source)
        self.assertIn('"$CI_COMMIT_TAG"', source)

    def test_ci_runs_full_suite(self):
        for name in (".gitlab-ci.yml", ".github/workflows/tests.yml"):
            with self.subTest(name=name):
                source = (ROOT / name).read_text(encoding="utf-8")
                self.assertIn("python3 -B -m unittest discover -s tests -q", source)
                self.assertIn("bash -n", source)
                self.assertIn("py_compile", source)

    def test_ci_has_no_deployment_or_secret_dependency(self):
        for name in (".gitlab-ci.yml", ".github/workflows/tests.yml"):
            with self.subTest(name=name):
                source = (ROOT / name).read_text(encoding="utf-8").lower()
                for forbidden in ("ssh ", "scp ", "secrets.", "docker login", "deploy"):
                    self.assertNotIn(forbidden, source)


if __name__ == "__main__":
    unittest.main()
