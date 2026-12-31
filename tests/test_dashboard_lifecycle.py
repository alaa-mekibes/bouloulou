"""Rootless checks for the opt-in dashboard installation boundary."""

import hashlib
import json
import os
from pathlib import Path
import sqlite3
import subprocess
import sys
import tempfile
import unittest
import zipfile
import shutil


ROOT = Path(__file__).resolve().parents[1]
VERIFY = ROOT / "web" / "packaging" / "verify.py"
SCRIPT = ROOT / "scripts" / "dashboard.sh"


class DashboardLifecycleTests(unittest.TestCase):
    @classmethod
    def setUpClass(cls):
        go = os.environ.get("BOULOLOU_TEST_GO") or shutil.which("go")
        if not go:
            cls.binary = None
            return
        cls.build_dir = tempfile.TemporaryDirectory()
        result = subprocess.run(
            [go, "build", "-o", str(Path(cls.build_dir.name) / "dashboard"),
             "./cmd/dashboard"],
            cwd=ROOT / "web", capture_output=True, text=True, check=False,
        )
        if result.returncode:
            cls.build_dir.cleanup()
            raise RuntimeError("dashboard fixture build failed: " + result.stderr[:500])
        cls.binary = Path(cls.build_dir.name) / "dashboard"

    @classmethod
    def tearDownClass(cls):
        if cls.binary is not None:
            cls.build_dir.cleanup()

    def setUp(self):
        self.directory = tempfile.TemporaryDirectory()
        self.addCleanup(self.directory.cleanup)
        self.root = Path(self.directory.name)

    def fixture(self, arch="amd64", protocol=1):
        tag = "v1.5.2"
        binaries = {name: self.root / f"dashboard-linux-{name}"
                    for name in ("amd64", "arm64")}
        bundle = self.root / f"broker-{tag}.zip"
        for binary in binaries.values():
            binary.write_bytes(b"fixture executable")
        with zipfile.ZipFile(bundle, "w") as archive:
            for name in ('dashboard_broker.py', 'server_ops.py', 'operation_lock.py', 'backup_ops.py', 'bot_ops.py', 'mc_stats.py', 'server_settings.py', 'bot_config.py', 'fake_players.py'):
                archive.writestr(name, b"# fixture\n")
        sha = lambda p: hashlib.sha256(p.read_bytes()).hexdigest()
        manifest = self.root / "manifest.json"
        manifest.write_text(json.dumps({
            "release": tag,
            "protocol": protocol,
            "artifacts": {name: {
                "dashboard": {"file": binary.name, "sha256": sha(binary)},
                "broker": {"file": bundle.name, "sha256": sha(bundle)},
            } for name, binary in binaries.items()},
        }), encoding="utf-8")
        pin = self.root / "trusted.sha256"
        pin.write_text(sha(manifest) + "\n", encoding="ascii")
        return tag, arch, pin

    def verify(self, tag, arch, pin):
        return subprocess.run(
            [sys.executable, str(VERIFY), "verify", tag, arch, str(pin), str(self.root)],
            capture_output=True, text=True, check=False,
        )

    def test_cli_only_never_downloads_dashboard(self):
        fake = self.root / "curl"
        fake.write_text("#!/bin/sh\nprintf called > '" + str(self.root / "downloaded") + "'\nexit 9\n")
        fake.chmod(0o755)
        result = subprocess.run(
            ["bash", "-c", f"source '{SCRIPT}'; dashboard_status"],
            capture_output=True, text=True, check=False,
            env={**os.environ, "PATH": f"{self.root}:{os.environ['PATH']}"},
        )
        self.assertNotEqual(result.returncode, 9)
        self.assertFalse((self.root / "downloaded").exists())
        self.assertFalse((self.root / "manifest.json").exists())

    def test_install_refuses_unsupported_arch_and_bad_checksum(self):
        tag, arch, pin = self.fixture()
        self.assertEqual(self.verify(tag, arch, pin).returncode, 0)
        self.assertNotEqual(self.verify(tag, "riscv64", pin).returncode, 0)
        (self.root / f"dashboard-linux-{arch}").write_bytes(b"tampered")
        self.assertNotEqual(self.verify(tag, arch, pin).returncode, 0)

    def test_password_not_in_argv_or_logs(self):
        command = f"""
source '{SCRIPT}'
runuser() {{ printf '%s\\n' "$*" > '{self.root}/args'; cat > '{self.root}/stdin'; }}
dashboard_run_admin reset 'unique_secret_not_in_args' '{self.root}/test.db'
"""
        result = subprocess.run(["bash", "-c", command], capture_output=True, text=True)
        self.assertNotIn("unique_secret_not_in_args", result.stdout + result.stderr)
        self.assertNotIn("unique_secret_not_in_args", (self.root / "args").read_text())
        self.assertEqual((self.root / "stdin").read_text(), "unique_secret_not_in_args\n")

    def test_interrupted_install_preserves_prior_db_and_bot(self):
        db = self.root / "admin.db"
        bot = self.root / "bouloulou.service"
        db.write_bytes(b"existing administrator")
        bot.write_bytes(b"existing bot")
        release_root = self.root / "bll"
        pin = release_root / "web/packaging/release-pins/v1.5.2.sha256"
        pin.parent.mkdir(parents=True)
        pin.write_text("0" * 64 + "\n", encoding="ascii")
        (release_root / "VERSION").write_text("v1.5.2\n")
        command = f"""
source '{SCRIPT}'
DASHBOARD_ROOT='{release_root}'
DASHBOARD_STATE='{self.root}'
DASHBOARD_CACHE='{self.root}/cache'
DASHBOARD_RELEASES='{self.root}/releases'
DASHBOARD_CURRENT='{self.root}/current'
DASHBOARD_UNITS='{self.root}/units'
DASHBOARD_CONFIG='{self.root}/port.conf'
dashboard_fetch_pair() {{ :; }}
useradd() {{ echo unexpected-useradd >&2; return 91; }}
dashboard_install
"""
        result = subprocess.run(["bash", "-c", command], capture_output=True, text=True)
        self.assertNotEqual(result.returncode, 0)
        self.assertNotIn("unexpected-useradd", result.stderr)
        self.assertEqual(db.read_bytes(), b"existing administrator")
        self.assertEqual(bot.read_bytes(), b"existing bot")
        units = self.root / "units"
        units.mkdir()
        for name in ("bouloulou-dashboard.service",
                     "bouloulou-dashboard-broker.service"):
            (units / name).write_text("new dashboard unit")
        (self.root / "port.conf").write_text("BOULOLOU_LISTEN=127.0.0.1:8787\n")
        (self.root / "current").symlink_to(self.root / "release")
        rollback = subprocess.run(
            ["bash", "-c", f"""
source '{SCRIPT}'
DASHBOARD_STATE='{self.root}'
DASHBOARD_UNITS='{units}'
DASHBOARD_CURRENT='{self.root}/current'
DASHBOARD_CONFIG='{self.root}/port.conf'
systemctl() {{
    if [ "$1" = show ]; then echo inactive; return 0; fi
    if [ "$1" = is-active ]; then return 1; fi
    return 0
}}
dashboard_rollback_install
"""], capture_output=True, text=True)
        self.assertEqual(rollback.returncode, 0, rollback.stderr)
        self.assertFalse((units / "bouloulou-dashboard.service").exists())
        self.assertFalse((self.root / "current").is_symlink())
        self.assertEqual(db.read_bytes(), b"existing administrator")
        self.assertEqual(bot.read_bytes(), b"existing bot")

    def test_failed_stop_keeps_installed_units_and_current_pair(self):
        units = self.root / "units"
        units.mkdir()
        for name in ("bouloulou-dashboard.service",
                     "bouloulou-dashboard-broker.service"):
            (units / name).write_text("installed")
        config = self.root / "port.conf"
        config.write_text("BOULOLOU_LISTEN=127.0.0.1:8787\n")
        current = self.root / "current"
        current.symlink_to(self.root / "pair")
        result = subprocess.run(["bash", "-c", f"""
source '{SCRIPT}'
DASHBOARD_UNITS='{units}'
DASHBOARD_CURRENT='{current}'
DASHBOARD_CONFIG='{config}'
systemctl() {{
    if [ "$1" = show ]; then echo active; return 0; fi
    if [ "$1" = is-active ]; then return 0; fi
    return 1
}}
dashboard_rollback_install
"""], capture_output=True, text=True)
        self.assertNotEqual(result.returncode, 0)
        self.assertIn("manual", result.stderr.lower())
        self.assertTrue(current.is_symlink())
        self.assertTrue(config.exists())
        self.assertTrue((units / "bouloulou-dashboard.service").exists())

    def test_failed_download_removes_only_new_cache(self):
        release_root = self.root / "bll"
        pin = release_root / "web/packaging/release-pins/v1.5.2.sha256"
        pin.parent.mkdir(parents=True)
        pin.write_text("0" * 64 + "\n")
        (release_root / "VERSION").write_text("v1.5.2\n")
        cache = self.root / "cache"
        cache.mkdir()
        (cache / "keep").write_text("old content")
        result = subprocess.run(["bash", "-c", f"""
source '{SCRIPT}'
DASHBOARD_ROOT='{release_root}'
DASHBOARD_CACHE='{cache}'
DASHBOARD_UNITS='{self.root}/units'
DASHBOARD_CURRENT='{self.root}/current'
DASHBOARD_CONFIG='{self.root}/port.conf'
dashboard_fetch_pair() {{ return 7; }}
dashboard_install
"""], capture_output=True, text=True)
        self.assertNotEqual(result.returncode, 0)
        self.assertEqual((cache / "keep").read_text(), "old content")
        self.assertEqual(list(cache.glob(".download.*")), [])

    def test_pinned_offline_staging_pair_never_uses_public_download(self):
        tag, arch, pin = self.fixture()
        destination = self.root / "download"
        destination.mkdir()
        result = subprocess.run(["bash", "-c", f"""
source '{SCRIPT}'
BOULOLOU_DASHBOARD_ARTIFACT_DIR='{self.root}'
curl() {{ echo "public download attempted" >&2; return 99; }}
dashboard_fetch_pair '{tag}' '{arch}' '{destination}'
"""], capture_output=True, text=True)
        self.assertEqual(result.returncode, 0, result.stderr)
        self.assertNotIn("public download attempted", result.stderr)
        verified = subprocess.run(
            [sys.executable, str(VERIFY), "verify", tag, arch, str(pin),
             str(destination)], capture_output=True, text=True,
        )
        self.assertEqual(verified.returncode, 0, verified.stderr)

    def test_interrupt_after_config_keeps_db_and_cleans_partial_install(self):
        tag, _, pin = self.fixture()
        release_root = self.root / "bll"
        trusted = release_root / f"web/packaging/release-pins/{tag}.sha256"
        trusted.parent.mkdir(parents=True)
        shutil.copy2(pin, trusted)
        shutil.copy2(VERIFY, trusted.parent.parent / "verify.py")
        (release_root / "VERSION").write_text(tag + "\n")
        state = self.root / "state"
        state.mkdir()
        (state / "keep").write_text("retained")
        result = subprocess.run(["bash", "-c", f"""
source '{SCRIPT}'
DASHBOARD_ROOT='{release_root}'
DASHBOARD_CACHE='{self.root}/cache'
DASHBOARD_STATE='{state}'
DASHBOARD_RELEASES='{self.root}/releases'
DASHBOARD_UNITS='{self.root}/units'
DASHBOARD_CURRENT='{self.root}/current'
DASHBOARD_CONFIG='{self.root}/port.conf'
getent() {{ return 0; }}
install() {{
    local -a args=()
    while [ "$#" -gt 0 ]; do
        if [ "$1" = -o ] || [ "$1" = -g ]; then shift 2
        else args+=("$1"); shift; fi
    done
    command install "${{args[@]}}"
}}
dashboard_fetch_pair() {{
    cp '{self.root}/manifest.json' "$3/"
    cp '{self.root}/dashboard-linux-amd64' "$3/"
    cp '{self.root}/broker-{tag}.zip' "$3/"
}}
dashboard_run_admin() {{ kill -TERM "$BASHPID"; }}
systemctl() {{
    if [ "$1" = show ]; then echo inactive; return 0; fi
    return 0
}}
dashboard_install
"""], input="temporary-password-123\n", capture_output=True, text=True)
        self.assertNotEqual(result.returncode, 0)
        self.assertEqual((state / "keep").read_text(), "retained")
        self.assertFalse((self.root / "current").is_symlink())
        self.assertFalse((self.root / "port.conf").exists())
        self.assertEqual(list((self.root / "cache").glob(".download.*")), [])
        self.assertEqual(list((self.root / "releases").glob(".install.*")), [])

    def test_reset_revokes_sessions(self):
        if self.binary is None:
            self.skipTest("Go toolchain unavailable; Go auth/CLI suite covers reset")
        db = self.root / "admin.db"
        subprocess.run([str(self.binary), "admin", "bootstrap", "--db", str(db)],
                       input="original-password-123\n", text=True, check=True)
        with sqlite3.connect(db) as conn:
            conn.execute("INSERT INTO sessions VALUES(?, 1, ?, 1, 9999999999)",
                         ("old-token-hash", "csrf"))
            conn.commit()
        command = f"""
source '{SCRIPT}'
DASHBOARD_BIN='{self.binary}'
runuser() {{ shift 3; "$@"; }}
dashboard_run_admin reset 'replacement-password-456' '{db}'
"""
        result = subprocess.run(["bash", "-c", command], capture_output=True, text=True)
        self.assertEqual(result.returncode, 0, result.stderr)
        with sqlite3.connect(db) as conn:
            self.assertEqual(conn.execute("SELECT count(*) FROM sessions").fetchone()[0], 0)

    def test_unbootstrapped_database_requires_another_password_prompt(self):
        if self.binary is None:
            self.skipTest("Go toolchain unavailable; Go auth/CLI suite covers bootstrap")
        db = self.root / "admin.db"
        failed = subprocess.run(
            [str(self.binary), "admin", "reset", "--db", str(db)],
            input="valid-password-123\n", text=True, capture_output=True, check=False,
        )
        self.assertNotEqual(failed.returncode, 0)
        self.assertTrue(db.exists())
        result = subprocess.run(
            ["bash", "-c", f"source '{SCRIPT}'; dashboard_needs_bootstrap '{db}'"],
            capture_output=True, text=True, check=False,
        )
        self.assertEqual(result.returncode, 0, result.stderr)

    def test_existing_admin_database_skips_bootstrap_and_corrupt_db_fails(self):
        if self.binary is None:
            self.skipTest("Go toolchain unavailable; Go auth/CLI suite covers bootstrap")
        db = self.root / "admin.db"
        subprocess.run([str(self.binary), "admin", "bootstrap", "--db", str(db)],
                       input="existing-password-123\n", text=True, check=True)
        command = f"source '{SCRIPT}'; dashboard_needs_bootstrap '{db}'"
        existing = subprocess.run(["bash", "-c", command], capture_output=True, text=True)
        self.assertEqual(existing.returncode, 1, existing.stderr)
        db.write_bytes(b"not a database")
        corrupt = subprocess.run(["bash", "-c", command], capture_output=True, text=True)
        self.assertEqual(corrupt.returncode, 2, corrupt.stderr)

    def test_uninstall_keeps_state_by_default(self):
        db = self.root / "admin.db"
        db.write_bytes(b"keep this database")
        command = f"""
source '{SCRIPT}'
DASHBOARD_STATE='{self.root}'
DASHBOARD_UNITS='{self.root}/units'
DASHBOARD_RELEASES='{self.root}/releases'
DASHBOARD_CURRENT='{self.root}/current'
DASHBOARD_CONFIG='{self.root}/port.conf'
systemctl() {{ :; }}
dashboard_uninstall no
"""
        result = subprocess.run(["bash", "-c", command], capture_output=True, text=True)
        self.assertEqual(result.returncode, 0, result.stderr)
        self.assertEqual(db.read_bytes(), b"keep this database")

    def test_port_accepts_loopback_only(self):
        for value, allowed in (("8787", True), ("0", False), ("65536", False),
                               ("127.0.0.1:8787", False), ("hello", False)):
            result = subprocess.run(
                ["bash", "-c", f"source '{SCRIPT}'; dashboard_validate_port '{value}'"],
                capture_output=True, text=True, check=False,
            )
            self.assertEqual(result.returncode == 0, allowed, value)

    def test_submenu_has_working_exit_without_installer_side_effects(self):
        command = f"""
source '{SCRIPT}'
dashboard_install() {{ echo unexpected-install; return 91; }}
printf '0\\n' | dashboard_menu
"""
        result = subprocess.run(["bash", "-c", command], capture_output=True, text=True)
        self.assertEqual(result.returncode, 0, result.stderr)
        self.assertIn("Dashboard", result.stdout)
        self.assertNotIn("unexpected-install", result.stdout)

    def test_port_change_reverts_on_service_restart_failure(self):
        config = self.root / "port.conf"
        config.write_text("BOULOLOU_LISTEN=127.0.0.1:8787\n", encoding="ascii")
        command = f"""
source '{SCRIPT}'
DASHBOARD_CONFIG='{config}'
systemctl() {{ return 1; }}
dashboard_set_port 8899
"""
        result = subprocess.run(["bash", "-c", command], capture_output=True, text=True)
        self.assertNotEqual(result.returncode, 0)
        self.assertEqual(config.read_text(encoding="ascii"),
                         "BOULOLOU_LISTEN=127.0.0.1:8787\n")

    def test_bundle_rejects_symlink_and_unexpected_modules(self):
        tag, arch, pin = self.fixture()
        with zipfile.ZipFile(self.root / f"broker-{tag}.zip", "w") as archive:
            archive.writestr("dashboard_broker.py", b"ok")
            archive.writestr("../.telegram.env", b"secret")
        manifest = self.root / "manifest.json"
        data = json.loads(manifest.read_text())
        data["artifacts"][arch]["broker"]["sha256"] = hashlib.sha256(
            (self.root / f"broker-{tag}.zip").read_bytes()).hexdigest()
        manifest.write_text(json.dumps(data))
        pin.write_text(hashlib.sha256(manifest.read_bytes()).hexdigest() + "\n")
        self.assertNotEqual(self.verify(tag, arch, pin).returncode, 0)


if __name__ == "__main__":
    unittest.main()
