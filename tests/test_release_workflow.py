import pathlib
import unittest


ROOT = pathlib.Path(__file__).resolve().parents[1]


class ReleaseWorkflowTests(unittest.TestCase):
    def test_release_version_consistent(self):
        version = "v1.4.0"
        self.assertEqual((ROOT / "VERSION").read_text(encoding="utf-8").strip(), version)
        self.assertIn(f'RELEASE_TAG="{version}"', (ROOT / "install.sh").read_text(encoding="utf-8"))
        for name in ("README.md", "README.ar.md"):
            with self.subTest(name=name):
                source = (ROOT / name).read_text(encoding="utf-8")
                self.assertIn(f"/{version}/install.sh", source)
                self.assertIn(f"docs/releases/{version}.md", source)
        self.assertTrue((ROOT / "docs" / "releases" / f"{version}.md").is_file())

    def test_maintainer_workflow_guards(self):
        source = (ROOT / "AGENTS.md").read_text(encoding="utf-8")
        self.assertIn("## Release workflow (maintainer)", source)
        section = source.split("## Release workflow (maintainer)", 1)[1]
        for required in (
            "staging",
            "origin",
            "GitLab",
            "CI",
            "menu 7",
            "confirmation",
            "Never move",
            "Never push a failed tag",
            "never `--tags`",
        ):
            with self.subTest(required=required):
                self.assertIn(required, section)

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
