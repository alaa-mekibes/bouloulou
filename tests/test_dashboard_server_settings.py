from contextlib import nullcontext
import hashlib
import json
import os
from pathlib import Path
import tempfile
import unittest
from unittest.mock import patch
import urllib.error

from bot import dashboard_broker, server_ops, server_settings


PROPERTIES = """# server settings
motd=Old Server
max-players=20
pvp=true
unrelated-key=keep me
view-distance=10
"""

COMPOSE = """version: "3.8"
services:
  minecraft:
    image: itzg/minecraft-server:latest
    environment:
      EULA: "TRUE"
      MOTD: "Old Server"
      MAX_PLAYERS: "20"
      OTHER: "keep"
    volumes:
      - ./data:/data
"""


class SettingsFixture(unittest.TestCase):
    def setUp(self):
        temp = tempfile.TemporaryDirectory()
        self.addCleanup(temp.cleanup)
        self.root = Path(temp.name)
        self.properties = self.root / "server.properties"
        self.compose = self.root / "compose.yml"
        self.version_file = self.root / "VERSION"
        self.properties.write_text(PROPERTIES, encoding="utf-8")
        self.compose.write_text(COMPOSE, encoding="utf-8")
        os.chmod(self.properties, 0o640)
        self.version_file.write_text("v1.5.2\n", encoding="utf-8")
        for name, value in (("PROPERTIES", self.properties),
                            ("COMPOSE", self.compose),
                            ("VERSION_FILE", self.version_file)):
            override = patch.object(server_settings, name, value)
            override.start()
            self.addCleanup(override.stop)
        lock = patch.object(server_settings.operation_lock, "acquire",
                            return_value=nullcontext(3))
        lock.start()
        self.addCleanup(lock.stop)

    def change(self, **updates):
        current = server_settings.settings_get()
        values = dict(current["settings"])
        values.update(updates)
        return values, current["version"]


class SettingsTests(SettingsFixture):
    def test_get_returns_typed_values_and_defaults_without_writing(self):
        before = (self.properties.read_bytes(), self.compose.read_bytes())
        result = server_settings.settings_get()
        self.assertEqual(result["settings"]["motd"], "Old Server")
        self.assertEqual(result["settings"]["difficulty"], "easy")
        self.assertIs(result["settings"]["allow-nether"], True)
        self.assertEqual(len(result["version"]), 64)
        self.assertFalse(result["restart_required"])
        self.assertEqual((self.properties.read_bytes(), self.compose.read_bytes()), before)

    def test_validate_previews_and_apply_updates_properties_and_compose(self):
        values, version = self.change(motd="New Server", **{"max-players": 30, "pvp": False,
                                                             "view-distance": 12})
        preview = server_settings.settings_validate(values, version)
        self.assertTrue(preview["restart_required"])
        changes = {item["key"]: (item["old"], item["new"]) for item in preview["changes"]}
        self.assertEqual(changes["motd"], ("Old Server", "New Server"))
        self.assertEqual(changes["max-players"], (20, 30))
        self.assertEqual(changes["pvp"], (True, False))
        self.assertEqual(self.properties.read_text(encoding="utf-8"), PROPERTIES)
        self.assertEqual(self.compose.read_text(encoding="utf-8"), COMPOSE)

        applied = server_settings.settings_apply(values, version)
        self.assertEqual(applied["changes"], preview["changes"])
        self.assertTrue(applied["restart_required"])
        properties = self.properties.read_text(encoding="utf-8")
        self.assertIn("motd=New Server", properties)
        self.assertIn("max-players=30", properties)
        self.assertIn("pvp=false", properties)
        self.assertIn("view-distance=12", properties)
        self.assertIn("unrelated-key=keep me", properties)
        self.assertEqual(os.stat(self.properties).st_mode & 0o777, 0o640)
        compose = self.compose.read_text(encoding="utf-8")
        self.assertIn('MOTD: "New Server"', compose)
        self.assertIn('MAX_PLAYERS: "30"', compose)
        self.assertIn('OTHER: "keep"', compose)
        self.assertIn("image: itzg/minecraft-server:latest", compose)
        self.assertEqual(server_settings.settings_get()["settings"], preview["settings"])
        self.assertEqual(server_settings.settings_get()["version"], applied["version"])
        noop = server_settings.settings_apply(preview["settings"], applied["version"])
        self.assertEqual(noop["changes"], [])
        self.assertFalse(noop["restart_required"])

    def test_stale_version_and_invalid_values_never_write(self):
        values, version = self.change(**{"max-players": 25})
        self.compose.write_text(COMPOSE.replace('OTHER: "keep"', 'OTHER: "changed"'), encoding="utf-8")
        with self.assertRaises(server_settings.SettingsError) as caught:
            server_settings.settings_apply(values, version)
        self.assertEqual(caught.exception.code, "conflict")
        self.assertIn("max-players=20", self.properties.read_text(encoding="utf-8"))
        fresh = server_settings.settings_get()
        bad_values = dict(fresh["settings"], **{"max-players": 0})
        before = (self.properties.read_bytes(), self.compose.read_bytes())
        for values, version, code in (
            (bad_values, fresh["version"], "bad_request"),
            (dict(fresh["settings"], unknown="x"), fresh["version"], "bad_request"),
            (dict(fresh["settings"], pvp="true"), fresh["version"], "bad_request"),
            ({"motd": "A\nB"}, fresh["version"], "bad_request"),
            ({"motd": "Valid"}, "not-a-version", "bad_request"),
        ):
            with self.subTest(values=values, code=code):
                with self.assertRaises(server_settings.SettingsError) as caught:
                    server_settings.settings_apply(values, version)
                self.assertEqual(caught.exception.code, code)
        self.assertEqual((self.properties.read_bytes(), self.compose.read_bytes()), before)

    def test_malformed_duplicate_or_ambiguous_files_fail_closed(self):
        self.properties.write_text(PROPERTIES + "motd=duplicate\n", encoding="utf-8")
        with self.assertRaises(server_settings.SettingsError) as caught:
            server_settings.settings_get()
        self.assertEqual(caught.exception.code, "invalid_config")
        self.properties.write_text("pvp=maybe\n", encoding="utf-8")
        with self.assertRaises(server_settings.SettingsError):
            server_settings.settings_get()
        self.properties.write_text("motd=fine\n", encoding="utf-8")
        self.compose.write_text(COMPOSE.replace(
            '      MAX_PLAYERS: "20"\n',
            '      MAX_PLAYERS: "20"\n      MOTD: "dup"\n'), encoding="utf-8")
        with self.assertRaises(server_settings.SettingsError):
            server_settings.settings_get()

    def test_missing_properties_is_unavailable(self):
        self.properties.unlink()
        with self.assertRaises(server_settings.SettingsError) as caught:
            server_settings.settings_get()
        self.assertEqual(caught.exception.code, "unavailable")

    def test_compose_failure_rolls_back_properties(self):
        values, version = self.change(motd="Atomic Server")
        real_replace = server_settings._replace_file
        calls = []

        def replace(path, data, info):
            calls.append(path)
            if len(calls) == 2:
                raise OSError("disk full")
            real_replace(path, data, info)

        with patch.object(server_settings, "_replace_file", side_effect=replace):
            with self.assertRaises(server_settings.SettingsError) as caught:
                server_settings.settings_apply(values, version)
        self.assertEqual(caught.exception.code, "unavailable")
        self.assertEqual(self.properties.read_text(encoding="utf-8"), PROPERTIES)
        self.assertEqual(self.compose.read_text(encoding="utf-8"), COMPOSE)
        self.assertEqual(len(calls), 3)


class ReleaseCheckTests(SettingsFixture):
    class Response:
        def __init__(self, payload):
            self.payload = payload
            self.status = 200

        def read(self, limit):
            return self.payload[:limit]

        def __enter__(self):
            return self

        def __exit__(self, *args):
            return False

    def test_release_check_available_current_and_unknown(self):
        cases = (
            ("v1.6.0", "available"),
            ("v1.5.2", "current"),
            ("v1.5.1", "current"),
        )
        for tag, status in cases:
            with self.subTest(tag=tag), patch.object(
                    server_settings.urllib.request, "urlopen",
                    return_value=self.Response(json.dumps({"tag_name": tag}).encode())) as urlopen:
                result = server_settings.update_availability()
                self.assertEqual(result["status"], status)
                self.assertEqual(result["latest"], tag)
                request = urlopen.call_args.args[0]
                self.assertEqual(request.get_method(), "GET")
                self.assertEqual(urlopen.call_args.kwargs["timeout"], 5)
        with patch.object(server_settings.urllib.request, "urlopen",
                          side_effect=urllib.error.URLError("offline")):
            self.assertEqual(server_settings.update_availability()["status"], "unknown")
        with patch.object(server_settings.urllib.request, "urlopen",
                          return_value=self.Response(b"not json")):
            self.assertEqual(server_settings.update_availability()["status"], "unknown")
        self.version_file.unlink()
        with patch.object(server_settings.urllib.request, "urlopen") as urlopen:
            self.assertEqual(server_settings.update_availability()["status"], "unknown")
            urlopen.assert_not_called()


class SettingsBrokerTests(SettingsFixture):
    def setUp(self):
        super().setUp()
        uid = patch.object(dashboard_broker, "dashboard_uid", return_value=os.getuid())
        uid.start()
        self.addCleanup(uid.stop)
        self.uid = os.getuid()

    def request(self, action, args=None, version=5):
        return {"version": version, "action": action,
                "args": {} if args is None else args}

    def test_v5_requires_exact_version_and_valid_schema(self):
        with patch.object(server_ops, "run", return_value={"ok": True,
                                                          "result": {"version": "v1.5.2"}}) as run:
            self.assertEqual(dashboard_broker.dispatch(
                self.request("bouloulou.version", version=4), self.uid)["error"]["code"],
                "incompatible_version")
            self.assertTrue(dashboard_broker.dispatch(
                self.request("bouloulou.version"), self.uid)["ok"])
            for args in ({}, {"settings": [], "version": "a" * 64},
                         {"settings": {"motd": "x"}}, {"settings": {"motd": "x"}, "version": 3}):
                self.assertEqual(dashboard_broker.dispatch(
                    self.request("server.settings_validate", args), self.uid)["error"]["code"],
                    "bad_request")
            self.assertEqual(run.call_count, 1)

    def test_server_ops_routes_and_errors(self):
        values, version = self.change(motd="Routed Server")
        with patch.object(server_ops.server_settings, "settings_validate",
                          return_value={"changes": []}) as validate:
            result = server_ops.run("server.settings_validate",
                                    {"settings": {"motd": "Routed Server"}, "version": version})
            self.assertTrue(result["ok"])
            validate.assert_called_once_with({"motd": "Routed Server"}, version)
        with patch.object(server_ops.server_settings, "settings_apply",
                          side_effect=server_settings.SettingsError("conflict", "stale")):
            result = server_ops.run("server.settings_apply",
                                    {"settings": {"motd": "Routed Server"}, "version": version})
            self.assertEqual(result["error"], {"code": "conflict", "message": "stale"})
        with patch.object(server_ops.server_settings, "update_availability",
                          return_value={"status": "unknown"}) as check:
            result = server_ops.run("bouloulou.update_availability", {})
            self.assertTrue(result["ok"])
            check.assert_called_once_with()
        self.assertEqual(server_ops.run("bouloulou.version", {"path": "/"})["error"]["code"],
                         "bad_request")
        self.assertEqual(server_ops.run("server.settings_get", {})["ok"], True)


if __name__ == "__main__":
    unittest.main()
