import json
import os
from pathlib import Path
import subprocess
import tempfile
import unittest
from unittest.mock import patch

from bot import bot_config, bot_ops, dashboard_broker, server_ops


class BotFixture(unittest.TestCase):
    def setUp(self):
        temp = tempfile.TemporaryDirectory()
        self.addCleanup(temp.cleanup)
        self.root = Path(temp.name)
        self.app = self.root / "bouloulou"
        self.app.mkdir()
        self.language = self.app / "language"
        for code, word in (("en", "Hello"), ("ar", "مرحبا")):
            folder = self.language / code
            folder.mkdir(parents=True)
            (folder / "responses.json").write_text(json.dumps({"hi": word}), encoding="utf-8")
            (folder / "texts.json").write_text(json.dumps({code: True}), encoding="utf-8")
        self.env = self.app / ".telegram.env"
        bot_config.configure(self.env, token="123:abc-DEF", chat_id="42")
        self.service = self.root / "bouloulou.service"
        self.service.write_text("Description=Minecraft + Telegram bot (en)\n", encoding="utf-8")
        self.policy = self.app / "backup_players.json"
        self.rules = self.app / "fake_players.json"
        for name, value in (
            ("APP_DIR", self.app), ("ENV_FILE", self.env),
            ("BACKUP_POLICY", self.policy), ("FAKE_RULES", self.rules),
            ("LANGUAGE_DIR", self.language), ("SERVICE_FILE", self.service),
        ):
            override = patch.object(bot_ops, name, value)
            override.start()
            self.addCleanup(override.stop)
        self.uid = os.getuid()
        for target, value in ((dashboard_broker, "dashboard_uid"),):
            override = patch.object(target, value, return_value=self.uid)
            override.start()
            self.addCleanup(override.stop)

    def systemctl(self, returncode=0, stdout="active\n"):
        return patch.object(bot_ops.subprocess, "run", return_value=subprocess.CompletedProcess(
            [], returncode, stdout, ""))


class BotSettingsTests(BotFixture):
    def test_masked_settings_never_return_token_and_detect_language(self):
        result = bot_ops.settings_get_masked()
        self.assertNotIn("token", result)
        self.assertNotIn("123:abc-DEF", json.dumps(result))
        self.assertTrue(result["token_configured"])
        self.assertEqual(result["chat_id"], "42")
        self.assertEqual(result["language"], "en")
        self.assertEqual(result["languages"], ["ar", "en"])

    def test_restart_and_status_use_fixed_service_commands(self):
        with self.systemctl(0, "active\n") as run:
            self.assertEqual(bot_ops.status(), {"installed": True, "running": True})
            self.assertEqual(bot_ops.restart(), {"restarted": True})
        self.assertEqual(run.call_args_list[0].args[0],
                         ["systemctl", "is-active", "bouloulou.service"])
        self.assertEqual(run.call_args_list[1].args[0],
                         ["systemctl", "restart", "bouloulou.service"])

    def test_absent_bot_blocks_mutations_without_service_calls(self):
        self.service.unlink()
        self.env.unlink()
        with patch.object(bot_ops.subprocess, "run") as run:
            self.assertEqual(bot_ops.status(), {"installed": False, "running": False})
            for call in (
                lambda: bot_ops.restart(),
                lambda: bot_ops.configure_existing(chat_id="7"),
                lambda: bot_ops.backup_permissions_set("none"),
                lambda: bot_ops.fake_players_edit("add", "names", "Bot"),
            ):
                with self.subTest(call=call), self.assertRaises(bot_ops.BotError) as raised:
                    call()
                self.assertEqual(raised.exception.code, "not_installed")
        run.assert_not_called()

    def test_token_change_requires_confirmation_and_is_not_printed(self):
        with self.assertRaises(bot_ops.BotError) as raised:
            bot_ops.configure_existing(token="999:new_TOKEN")
        self.assertEqual(raised.exception.code, "confirmation_required")
        self.assertNotIn("new_TOKEN", str(raised.exception))
        with patch.object(bot_ops, "_systemctl",
                          return_value=subprocess.CompletedProcess([], 0, "", "")) as systemctl:
            result = bot_ops.configure_existing(token="999:new_TOKEN", confirm_token=True)
        self.assertEqual(result["restarted"], True)
        systemctl.assert_called_once_with("restart", "bouloulou.service")
        saved = bot_config.load_env(self.env)
        self.assertEqual(saved["BOT_TOKEN"], "999:new_TOKEN")
        self.assertNotIn("new_TOKEN", json.dumps(result))

    def test_configure_language_writes_templates_then_restarts_once(self):
        with patch.object(bot_ops, "_systemctl",
                          return_value=subprocess.CompletedProcess([], 0, "", "")) as systemctl:
            result = bot_ops.configure_existing(language="ar", group_chat_id="")
        self.assertTrue(result["restarted"])
        systemctl.assert_called_once_with("restart", "bouloulou.service")
        self.assertEqual(json.loads((self.app / "responses.json").read_text(encoding="utf-8")),
                         {"hi": "مرحبا"})
        self.assertEqual(bot_config.load_env(self.env)["CHAT_ID"], "42")
        self.assertNotIn("GROUP_CHAT_ID", bot_config.load_env(self.env))

    def test_invalid_language_or_write_failure_keeps_previous_configuration(self):
        before_env = self.env.read_bytes()
        with self.assertRaises(bot_ops.BotError):
            bot_ops.configure_existing(language="../en")
        self.assertEqual(self.env.read_bytes(), before_env)
        self.assertFalse((self.app / "responses.json").exists())
        with patch.object(bot_config, "configure", side_effect=OSError("disk")):
            with self.assertRaises(bot_ops.BotError):
                bot_ops.configure_existing(language="ar")
        self.assertFalse((self.app / "responses.json").exists())
        self.assertEqual(self.env.read_bytes(), before_env)

    def test_failed_service_restart_does_not_hide_saved_configuration(self):
        with self.systemctl(1, "failed\n"):
            with self.assertRaises(bot_ops.BotError) as raised:
                bot_ops.configure_existing(chat_id="99")
        self.assertEqual(raised.exception.code, "operation_failed")
        self.assertEqual(bot_config.load_env(self.env)["CHAT_ID"], "99")


class PermissionsRulesTests(BotFixture):
    def test_policy_modes_and_players_match_bot_semantics(self):
        self.assertEqual(bot_ops.backup_permissions_get()["mode"], "none")
        for mode, players, expected in (
            ("everyone", None, "everyone"),
            ("none", None, "none"),
            ("players", ["alex", "sam"], "players"),
        ):
            result = bot_ops.backup_permissions_set(mode, players)
            self.assertEqual(result["mode"], expected)
            if mode == "players":
                self.assertEqual(result["players"], ["alex", "sam"])
        self.assertEqual(json.loads(self.policy.read_text(encoding="utf-8"))["configured"], True)

    def test_invalid_policy_file_is_not_overwritten(self):
        self.policy.write_text("{broken", encoding="utf-8")
        with self.assertRaises(bot_ops.BotError):
            bot_ops.backup_permissions_get()
        with self.assertRaises(bot_ops.BotError):
            bot_ops.backup_permissions_set("none")
        self.assertEqual(self.policy.read_text(encoding="utf-8"), "{broken")

    def test_fake_rule_edits_share_validation_and_preserve_invalid_file(self):
        self.assertEqual(bot_ops.fake_players_list()["rules"]["names"], [])
        added = bot_ops.fake_players_edit("add", "patterns", r"^Bot[0-9]+$")
        self.assertTrue(added["changed"])
        self.assertEqual(added["rules"]["patterns"], [r"^Bot[0-9]+$"])
        with self.assertRaises(bot_ops.BotError):
            bot_ops.fake_players_edit("add", "patterns", "[")
        with self.assertRaises(bot_ops.BotError):
            bot_ops.fake_players_edit("add", "names", "")
        self.rules.write_text("{broken", encoding="utf-8")
        with self.assertRaises(bot_ops.BotError):
            bot_ops.fake_players_edit("add", "names", "Bot")
        self.assertEqual(self.rules.read_text(encoding="utf-8"), "{broken")


class BotBrokerTests(BotFixture):
    def request(self, action, args=None, version=4):
        return {"version": version, "action": action,
                "args": {} if args is None else args}

    def test_v4_dispatch_and_older_versions_fail_closed(self):
        with patch.object(bot_ops, "status", return_value={"installed": False,
                                                          "running": False}) as status:
            for version in (1, 2, 3):
                response = dashboard_broker.dispatch(
                    self.request("bot.status", version=version), self.uid)
                self.assertEqual(response["error"]["code"], "incompatible_version")
            self.assertTrue(dashboard_broker.dispatch(
                self.request("bot.status"), self.uid)["ok"])
        status.assert_called_once_with()

    def test_broker_rejects_malformed_and_unconfirmed_sensitive_requests(self):
        with patch.object(server_ops.bot_ops, "configure_existing") as configure:
            for args, expected in (
                ({"token": "999:new_TOKEN"}, "confirmation_required"),
                ({"token": "bad"}, "bad_request"),
                ({"token": "999:new_TOKEN", "confirm_token": "yes"}, "bad_request"),
                ({"chat_id": "42;stop"}, "bad_request"),
                ({"language": "../en"}, "bad_request"),
                ({"unknown": True}, "bad_request"),
                ({}, "bad_request"),
            ):
                response = dashboard_broker.dispatch(
                    self.request("bot.configure_existing", args), self.uid)
                self.assertEqual(response["error"]["code"], expected)
            configure.assert_not_called()
            response = dashboard_broker.dispatch(self.request(
                "bot.configure_existing",
                {"token": "999:new_TOKEN", "confirm_token": True}), self.uid)
            self.assertTrue(response["ok"])
        configure.assert_called_once()

    def test_server_ops_v4_routes_policy_and_rules(self):
        result = server_ops.run("backup_permissions.set", {
            "mode": "players", "players": ["alex", "alex"]})
        self.assertTrue(result["ok"])
        self.assertEqual(result["result"]["players"], ["alex"])
        result = server_ops.run("fake_players.add", {"kind": "names", "value": "Bot"})
        self.assertTrue(result["ok"])
        self.assertEqual(result["result"]["rules"]["names"], ["Bot"])
        result = server_ops.run("fake_players.remove", {"kind": "names", "value": "BOT"})
        self.assertTrue(result["ok"])
        self.assertEqual(result["result"]["rules"]["names"], [])


class LanguageAndPolicyHelpersTests(BotFixture):
    def test_language_activation_rolls_back_if_replace_fails(self):
        bot_config.activate_language(self.app, self.language, "en")
        before = {name: (self.app / name).read_bytes() for name in bot_config.LANGUAGE_FILES}
        real_replace = os.replace
        calls = []

        def fail_second(source, destination):
            calls.append(destination)
            if len(calls) == 2:
                raise OSError("disk full")
            return real_replace(source, destination)

        with patch.object(bot_config.os, "replace", side_effect=fail_second):
            with self.assertRaises(ValueError):
                bot_config.activate_language(self.app, self.language, "ar")
        self.assertEqual({name: (self.app / name).read_bytes()
                          for name in bot_config.LANGUAGE_FILES}, before)

    def test_language_rejects_symlinks_and_bad_json(self):
        bad = self.language / "bad"
        bad.mkdir()
        (bad / "responses.json").write_text("[]", encoding="utf-8")
        (bad / "texts.json").write_text("{}", encoding="utf-8")
        outside = self.root / "outside"
        outside.write_text("{}", encoding="utf-8")
        link = self.language / "evil"
        link.mkdir()
        (link / "responses.json").symlink_to(outside)
        (link / "texts.json").write_text("{}", encoding="utf-8")
        self.assertEqual(bot_config.list_languages(self.language), ["ar", "en"])
        for code in ("bad", "evil", "../en"):
            with self.assertRaises(ValueError):
                bot_config.activate_language(self.app, self.language, code)

    def test_cli_policy_edit_and_language_commands(self):
        self.assertEqual(bot_config.main(["backup-policy", str(self.policy), "players", "alex"]), 0)
        self.assertEqual(bot_config.main(["backup-player-add", str(self.policy), "sam"]), 0)
        self.assertEqual(bot_config.main(["backup-player-remove", str(self.policy), "alex"]), 0)
        self.assertEqual(bot_config.read_backup_policy(self.policy)["players"], ["sam"])
        self.assertEqual(bot_config.main(["activate-language", str(self.app), "ar"]), 0)
        self.assertEqual(bot_config.current_language(str(self.app), self.language), "ar")


if __name__ == "__main__":
    unittest.main()
