"""Isolated-repository dashboard updater checks; no installed server is used."""

import hashlib
import json
from pathlib import Path
import shutil
import unittest
import zipfile

from tests import test_update_flow


ROOT = Path(__file__).resolve().parents[1]


class DashboardUpdateTests(unittest.TestCase):
    def setUp(self):
        fixture = test_update_flow.UpdateFlowTests(
            "test_chmod_upgrade_keeps_user_files_and_survives_self_replacement")
        fixture.setUp()
        self.addCleanup(fixture.doCleanups)
        self.f = fixture
        self.dashboard_root = fixture.root / "dashboard"
        self.dashboard_root.mkdir()
        self.releases = self.dashboard_root / "releases"
        self.releases.mkdir()
        self.current = self.dashboard_root / "current"
        self.units = self.dashboard_root / "units"
        self.units.mkdir()
        self.web_unit = self.units / "bouloulou-dashboard.service"
        self.broker_unit = self.units / "bouloulou-dashboard-broker.service"
        self.state = self.dashboard_root / "admin.db"
        self.state.write_bytes(b"existing administrator database")
        self.artifacts = self.dashboard_root / "assets"
        self.artifacts.mkdir()
        self.f.updater = (fixture.updater
                          .replace(str(fixture.root / "dashboard-current"), str(self.current))
                          .replace("/opt/bouloulou-dashboard/releases", str(self.releases))
                          .replace(str(fixture.root / "bouloulou-dashboard.service"), str(self.web_unit))
                          .replace(str(fixture.root / "bouloulou-dashboard-broker.service"), str(self.broker_unit)))
        fixture.commit_release("v1.4.2", "#!/bin/bash\necho old\n")
        self.old_release = self.releases / "old-pair"
        (self.old_release / "broker").mkdir(parents=True)
        (self.old_release / "dashboard").write_bytes(b"old-dashboard")
        (self.old_release / "broker" / "dashboard_broker.py").write_bytes(b"old-broker")
        (self.old_release / "broker" / "server_ops.py").write_bytes(b"old-server-ops")
        (self.old_release / "broker" / "operation_lock.py").write_bytes(b"old-operation-lock")
        self.current.symlink_to(self.old_release, target_is_directory=True)
        self.web_unit.write_bytes(b"old-web-unit")
        self.broker_unit.write_bytes(b"old-broker-unit")
        self.f.env["TEST_ARTIFACTS"] = str(self.artifacts)
        fixture.write_executable("curl", """#!/bin/bash
while [ "$#" -gt 0 ]; do
  if [ "$1" = --output ]; then shift; destination="$1"; fi
  url="$1"
  shift
done
echo "$url" >> "$TEST_CURL_LOG"
cp -- "$TEST_ARTIFACTS/${url##*/}" "$destination"
""")
        fixture.write_executable("systemctl", """#!/bin/bash
case "$1" in
  cat|daemon-reload) exit 0 ;;
  is-active) exit 0 ;;
  show)
    if [ "$3" = ActiveState ]; then
      if [ "$TEST_DASH_STOP_FAIL" = 1 ]; then echo active; else echo inactive; fi
    else
      echo 0
    fi ;;
  restart)
    echo "$*" >> "$TEST_DASH_CALLS"
    if [[ "$2" = *dashboard* ]] && [ "$TEST_DASH_FAIL" = 1 ] &&
       [ "$(cat "$TEST_REPO/VERSION")" = v1.4.3 ]; then exit 1; fi
    if [[ "$2" = *dashboard* ]] && [ "$TEST_DASH_ROLLBACK_FAIL" = 1 ] &&
       [ "$(cat "$TEST_REPO/VERSION")" = v1.4.2 ]; then exit 1; fi ;;
  stop)
    echo "$*" >> "$TEST_DASH_CALLS"
    if [ "$TEST_DASH_STOP_FAIL" = 1 ]; then exit 1; fi ;;
  *) exit 2 ;;
esac
""")
        self.f.env["TEST_DASH_CALLS"] = str(self.dashboard_root / "calls")
        self.f.env["TEST_CURL_LOG"] = str(self.dashboard_root / "downloads")
        self.f.env["TEST_DASH_FAIL"] = "0"
        self.f.env["TEST_DASH_ROLLBACK_FAIL"] = "0"
        self.f.env["TEST_DASH_STOP_FAIL"] = "0"

    def target_release(self, protocol=1):
        tag = "v1.4.3"
        bundle = self.artifacts / f"broker-{tag}.zip"
        with zipfile.ZipFile(bundle, "w") as archive:
            for name in ("dashboard_broker.py", "server_ops.py", "operation_lock.py",
                         "backup_ops.py", "bot_ops.py", "mc_stats.py", "server_settings.py",
                         "bot_config.py", "fake_players.py"):
                archive.writestr(name, b"# fixture\n")
        broker_hash = hashlib.sha256(bundle.read_bytes()).hexdigest()
        pairs = {}
        for arch in ("amd64", "arm64"):
            binary = self.artifacts / f"dashboard-linux-{arch}"
            binary.write_bytes(f"new-{arch}".encode())
            pairs[arch] = {
                "dashboard": {"file": binary.name,
                              "sha256": hashlib.sha256(binary.read_bytes()).hexdigest()},
                "broker": {"file": bundle.name, "sha256": broker_hash},
            }
        manifest = self.artifacts / "manifest.json"
        manifest.write_text(json.dumps({"release": tag, "protocol": protocol,
                                        "artifacts": pairs}), encoding="utf-8")
        pin = hashlib.sha256(manifest.read_bytes()).hexdigest()
        package = self.f.repo / "web" / "packaging"
        (package / "release-pins").mkdir(parents=True)
        shutil.copy2(ROOT / "web" / "packaging" / "verify.py", package / "verify.py")
        (package / "release-pins" / f"{tag}.sha256").write_text(pin + "\n")
        for unit in ("bouloulou-dashboard.service", "bouloulou-dashboard-broker.service"):
            shutil.copy2(ROOT / "web" / "packaging" / unit, package / unit)
        self.f.commit_release(tag, "#!/bin/bash\necho new\n")
        self.f.git("-c", "core.fileMode=false", "checkout", "-q", "--detach", "v1.4.2")
        self.f.files[".telegram.env"] = b"BOT_TOKEN=secret\n"

    def test_mismatched_protocol_refuses_before_checkout(self):
        self.target_release(protocol=2)
        result = self.f.update("v1.4.3")
        self.assertNotEqual(result.returncode, 0)
        self.assertEqual(self.f.git("rev-parse", "HEAD"),
                         self.f.git("rev-parse", "v1.4.2"))
        self.assertEqual(self.current.resolve(), self.old_release)
        self.assertEqual(self.state.read_bytes(), b"existing administrator database")

    def test_malformed_target_version_is_rejected_before_download(self):
        self.target_release()
        self.f.git("checkout", "-q", "-b", "malformed", "v1.4.3")
        (self.f.repo / "VERSION").write_text("v1.4.4 invalid\n")
        pins = self.f.repo / "web/packaging/release-pins"
        shutil.copy2(pins / "v1.4.3.sha256", pins / "v1.4.4 invalid.sha256")
        self.f.git("add", "VERSION", "web/packaging/release-pins/v1.4.4 invalid.sha256")
        self.f.git("commit", "-qm", "malformed VERSION fixture")
        self.f.git("tag", "v1.4.4")
        self.f.git("-c", "core.fileMode=false", "checkout", "-q", "--detach", "v1.4.2")
        result = self.f.update("v1.4.4")
        self.assertNotEqual(result.returncode, 0)
        self.assertFalse((self.dashboard_root / "downloads").exists())
        self.assertEqual(self.f.git("rev-parse", "HEAD"),
                         self.f.git("rev-parse", "v1.4.2"))

    def test_cli_only_update_does_not_fetch_dashboard(self):
        self.current.unlink()
        self.web_unit.unlink()
        self.broker_unit.unlink()
        result = self.f.update("v1.4.1")
        self.assertEqual(result.returncode, 0, result.stdout + result.stderr)
        self.assertEqual(self.f.git("rev-parse", "HEAD"),
                         self.f.git("rev-parse", "v1.4.1"))
        self.f.assert_user_files_intact()

    def test_crlf_target_version_updates_without_dashboard(self):
        self.current.unlink()
        self.web_unit.unlink()
        self.broker_unit.unlink()
        self.f.git("checkout", "-q", "-b", "crlf-version", "v1.4.2")
        (self.f.repo / "VERSION").write_bytes(b"v1.4.4\r\n")
        self.f.git("add", "VERSION")
        self.f.git("commit", "-qm", "CRLF version fixture")
        self.f.git("tag", "v1.4.4")
        self.f.git("checkout", "-q", "--detach", "v1.4.2")
        result = self.f.update("v1.4.4")
        self.assertEqual(result.returncode, 0, result.stdout + result.stderr)
        self.assertEqual(self.f.git("rev-parse", "HEAD"),
                         self.f.git("rev-parse", "v1.4.4"))
        self.f.assert_user_files_intact()

    def test_failed_dashboard_health_restores_pair(self):
        self.target_release()
        self.f.env["TEST_DASH_FAIL"] = "1"
        result = self.f.update("v1.4.3")
        self.assertNotEqual(result.returncode, 0, result.stdout + result.stderr)
        self.assertEqual(self.f.git("rev-parse", "HEAD"),
                         self.f.git("rev-parse", "v1.4.2"))
        self.assertEqual(self.current.resolve(), self.old_release)
        self.assertEqual(self.web_unit.read_bytes(), b"old-web-unit")
        self.assertEqual(self.broker_unit.read_bytes(), b"old-broker-unit")
        self.assertEqual(self.state.read_bytes(), b"existing administrator database")
        self.f.assert_user_files_intact()

    def test_failed_recovery_stops_web_without_breaking_cli_bot_mc(self):
        self.target_release()
        self.f.env["TEST_DASH_FAIL"] = "1"
        self.f.env["TEST_DASH_ROLLBACK_FAIL"] = "1"
        result = self.f.update("v1.4.3")
        self.assertNotEqual(result.returncode, 0)
        calls = (self.dashboard_root / "calls").read_text()
        self.assertIn("stop bouloulou-dashboard.service bouloulou-dashboard-broker.service",
                      calls)
        self.assertEqual(self.f.git("rev-parse", "HEAD"),
                         self.f.git("rev-parse", "v1.4.2"))
        self.assertEqual(self.state.read_bytes(), b"existing administrator database")
        self.f.assert_user_files_intact()

    def test_failed_recovery_stop_reports_unsafe_state(self):
        self.target_release()
        self.f.env["TEST_DASH_FAIL"] = "1"
        self.f.env["TEST_DASH_ROLLBACK_FAIL"] = "1"
        self.f.env["TEST_DASH_STOP_FAIL"] = "1"
        result = self.f.update("v1.4.3")
        self.assertNotEqual(result.returncode, 0)
        self.assertIn("manual", result.stderr.lower())
        self.assertNotIn("web and broker stopped", result.stderr)
        self.assertEqual(self.current.resolve(), self.old_release)
        self.assertEqual(self.state.read_bytes(), b"existing administrator database")

    def test_db_preserved_after_update_and_rollback(self):
        self.target_release()
        result = self.f.update("v1.4.3")
        self.assertEqual(result.returncode, 0, result.stdout + result.stderr)
        self.assertEqual((self.current / "dashboard").read_bytes(), b"new-amd64")
        self.assertEqual(self.state.read_bytes(), b"existing administrator database")
        self.f.assert_user_files_intact()

    def test_staging_pair_installs_without_public_release_download(self):
        self.target_release()
        self.f.env["BOULOLOU_DASHBOARD_ARTIFACT_DIR"] = str(self.artifacts)
        result = self.f.update("v1.4.3")
        self.assertEqual(result.returncode, 0, result.stdout + result.stderr)
        self.assertFalse((self.dashboard_root / "downloads").exists())
        self.assertEqual((self.current / "dashboard").read_bytes(), b"new-amd64")
        self.assertEqual(self.state.read_bytes(), b"existing administrator database")


if __name__ == "__main__":
    unittest.main()
