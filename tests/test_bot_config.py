import json
import os
import stat
import sys
import tempfile
import unittest
import io
from pathlib import Path
from unittest import mock

from tests import bot_harness  # noqa: F401
import bot_config


class BotConfigTests(unittest.TestCase):
    def setUp(self):
        self.temp = tempfile.TemporaryDirectory()
        self.addCleanup(self.temp.cleanup)
        self.env = Path(self.temp.name) / ".telegram.env"
        self.env.write_text(
            'BOT_TOKEN="123:abc-DEF"\nCHAT_ID="-100111"\n'
            'GROUP_CHAT_ID="-100222"\nTG_ADMIN_IDS="42,43"\n', encoding="utf-8")

    def test_load_existing_quotes_without_executing_shell_text(self):
        self.assertEqual(bot_config.load_env(self.env), {
            "BOT_TOKEN": "123:abc-DEF", "CHAT_ID": "-100111",
            "GROUP_CHAT_ID": "-100222", "TG_ADMIN_IDS": "42,43",
        })

    def test_backup_credentials_accepts_existing_quoted_format(self):
        self.assertEqual(bot_config.backup_credentials(self.env),
                         ("123:abc-DEF", "-100111"))

    def test_backup_credentials_reject_missing_and_invalid_values(self):
        for text in ('CHAT_ID="-100111"\n', 'BOT_TOKEN="invalid"\nCHAT_ID="-100111"\n',
                     'BOT_TOKEN="123:abc-DEF"\nCHAT_ID="not-a-chat"\n'):
            with self.subTest(text=text):
                self.env.write_text(text, encoding="utf-8")
                with self.assertRaises(ValueError):
                    bot_config.backup_credentials(self.env)

    def test_blank_reconfiguration_keeps_credentials_and_group(self):
        result = bot_config.configure(self.env)
        self.assertEqual(result["BOT_TOKEN"], "123:abc-DEF")
        self.assertEqual(result["CHAT_ID"], "-100111")
        self.assertEqual(result["GROUP_CHAT_ID"], "-100222")
        self.assertEqual(result["TG_ADMIN_IDS"], "42,43")

    def test_empty_group_clears_only_optional_group(self):
        result = bot_config.configure(self.env, group_chat_id="")
        self.assertNotIn("GROUP_CHAT_ID", result)
        self.assertEqual(bot_config.load_env(self.env)["BOT_TOKEN"], "123:abc-DEF")

    def test_bad_ids_token_and_injection_cannot_change_existing_file(self):
        original = self.env.read_bytes()
        for changes in (
            {"chat_id": "not-an-id"}, {"group_chat_id": "42\nEVIL=yes"},
            {"token": '123:evil"quote'}, {"token": "new token"},
            {"token": ""}, {"group_chat_id": "abc"}, {"chat_id": "9;rm"},
        ):
            with self.subTest(changes=changes), self.assertRaises(ValueError):
                bot_config.configure(self.env, **changes)
            self.assertEqual(self.env.read_bytes(), original)

    def test_atomic_replace_failure_keeps_old_file(self):
        original = self.env.read_bytes()
        with mock.patch.object(bot_config.os, "replace", side_effect=OSError("no disk")):
            with self.assertRaises(OSError):
                bot_config.configure(self.env, group_chat_id="-100333")
        self.assertEqual(self.env.read_bytes(), original)
        self.assertEqual(list(self.env.parent.iterdir()), [self.env])

    def test_new_file_is_private_and_preserves_unknown_keys(self):
        with mock.patch.object(bot_config.os, "fchmod", wraps=bot_config.os.fchmod) as chmod:
            bot_config.configure(self.env, group_chat_id="-100333")
        chmod.assert_called_once_with(mock.ANY, 0o600)
        if sys.platform != "win32":
            self.assertEqual(stat.S_IMODE(os.stat(self.env).st_mode), 0o600)
        self.assertEqual(bot_config.load_env(self.env)["TG_ADMIN_IDS"], "42,43")
        self.assertEqual(bot_config.load_env(self.env)["GROUP_CHAT_ID"], "-100333")

    def test_initial_setup_requires_token_and_chat_id(self):
        fresh = self.env.parent / "initial.env"
        with self.assertRaises(ValueError):
            bot_config.configure(fresh, chat_id="-100111")
        self.assertFalse(fresh.exists())
        bot_config.configure(fresh, token="123:abc-DEF", chat_id="-100111")
        self.assertEqual(bot_config.load_env(fresh)["BOT_TOKEN"], "123:abc-DEF")

    def test_interactive_group_edit_never_prints_token(self):
        output = io.StringIO()
        with mock.patch("builtins.input", return_value="-100333"), \
                mock.patch("sys.stdout", output):
            self.assertEqual(bot_config.main(["set-group", str(self.env)]), 0)
        self.assertNotIn("123:abc-DEF", output.getvalue())
        self.assertEqual(bot_config.load_env(self.env)["GROUP_CHAT_ID"], "-100333")

    def test_interactive_configure_keeps_credentials_when_blank(self):
        with mock.patch.object(bot_config.getpass, "getpass", return_value=""), \
                mock.patch("builtins.input", side_effect=[""]), \
                mock.patch("sys.stdout", io.StringIO()):
            self.assertEqual(bot_config.main(["configure", str(self.env)]), 0)
        saved = bot_config.load_env(self.env)
        self.assertEqual(saved["BOT_TOKEN"], "123:abc-DEF")
        self.assertEqual(saved["CHAT_ID"], "-100111")
        self.assertEqual(saved["GROUP_CHAT_ID"], "-100222")

    def test_interactive_configure_uses_single_chat_prompt_and_warns_backups(self):
        prompts = []
        def fake_input(prompt=""):
            prompts.append(prompt)
            return ""
        with mock.patch.object(bot_config.getpass, "getpass", return_value=""), \
                mock.patch("builtins.input", side_effect=fake_input), \
                mock.patch("sys.stdout", io.StringIO()):
            self.assertEqual(bot_config.main(["configure", str(self.env)]), 0)
        self.assertEqual(len(prompts), 1)
        self.assertIn("backup", prompts[0].lower())
        self.assertIn("chat", prompts[0].lower())

    def test_backup_config_does_not_print_extra_keys_or_token_to_logs(self):
        output = io.StringIO()
        with mock.patch("sys.stdout", output):
            self.assertEqual(bot_config.backup_credentials(self.env), ("123:abc-DEF", "-100111"))
        self.assertEqual(output.getvalue(), "")

    def test_configure_backup_policy_restricts_by_default(self):
        path = Path(self.temp.name) / "backup_players.json"
        self.assertEqual(bot_config.main(["backup-policy", str(path), "players", "alex, sam, alex"]), 0)
        self.assertEqual(json.loads(path.read_text(encoding="utf-8")),
                         {"backup_players": ["alex", "sam"], "configured": True, "allow_all": False})

    def test_configure_backup_policy_supports_everyone_and_none(self):
        path = Path(self.temp.name) / "backup_players.json"
        self.assertEqual(bot_config.main(["backup-policy", str(path), "everyone"]), 0)
        self.assertEqual(json.loads(path.read_text(encoding="utf-8")),
                         {"backup_players": [], "configured": True, "allow_all": True})
        self.assertEqual(bot_config.main(["backup-policy", str(path), "none"]), 0)
        self.assertEqual(json.loads(path.read_text(encoding="utf-8")),
                         {"backup_players": [], "configured": True, "allow_all": False})

    def test_configure_backup_policy_rejects_invalid_names(self):
        path = Path(self.temp.name) / "backup_players.json"
        self.assertEqual(bot_config.main(["backup-policy", str(path), "players", "bad name"]), 1)
        self.assertFalse(path.exists())


if __name__ == "__main__":
    unittest.main()
