import json
import tempfile
import unittest
from pathlib import Path
from unittest import mock

from tests.bot_harness import load_bot


class BackupPermissionTests(unittest.TestCase):
    def setUp(self):
        self.bot = load_bot()
        self.temp = tempfile.TemporaryDirectory()
        self.addCleanup(self.temp.cleanup)
        self.players_file = Path(self.temp.name) / "backup_players.json"
        self.bot.BACKUP_PLAYERS_FILE = str(self.players_file)
        self.bot._backup_players = {"mtime": None, "data": [], "allow_all": False, "configured": False}

    def write(self, data):
        self.players_file.write_text(json.dumps(data), encoding="utf-8")

    def test_legacy_empty_list_allows_everyone(self):
        self.write({"backup_players": []})
        self.assertEqual(self.bot.get_backup_players_policy(), {"players": [], "allow_all": True, "configured": False})

    def test_configured_empty_list_denies_everyone(self):
        self.write({"backup_players": [], "configured": True, "allow_all": False})
        self.assertEqual(self.bot.get_backup_players_policy(), {"players": [], "allow_all": False, "configured": True})

    def test_allow_all_true_allows_everyone(self):
        self.write({"backup_players": [], "configured": True, "allow_all": True})
        self.assertEqual(self.bot.get_backup_players_policy(), {"players": [], "allow_all": True, "configured": True})

    def test_named_players_only_allow_listed(self):
        self.write({"backup_players": ["alex"], "configured": True, "allow_all": False})
        self.assertEqual(self.bot.get_backup_players_policy(), {"players": ["alex"], "allow_all": False, "configured": True})


class BackupCommandAuthTests(unittest.TestCase):
    def setUp(self):
        self.bot = load_bot()
        self.temp = tempfile.TemporaryDirectory()
        self.addCleanup(self.temp.cleanup)
        self.players_file = Path(self.temp.name) / "backup_players.json"
        self.bot.BACKUP_PLAYERS_FILE = str(self.players_file)
        self.bot._backup_players = {"mtime": None, "data": [], "allow_all": False, "configured": False}

    def test_backup_denied_when_configured_empty(self):
        self.players_file.write_text(json.dumps({"backup_players": [], "configured": True, "allow_all": False}), encoding="utf-8")
        with mock.patch.object(self.bot, "announce") as announce, \
             mock.patch.object(self.bot, "request_backup") as request_backup:
            self.bot.handle_chat_command("steve", "!backup")
        announce.assert_called_once_with("backup_denied", player="steve")
        request_backup.assert_not_called()

    def test_backup_allowed_for_named_player(self):
        self.players_file.write_text(json.dumps({"backup_players": ["steve"], "configured": True, "allow_all": False}), encoding="utf-8")
        with mock.patch.object(self.bot, "announce"), \
             mock.patch.object(self.bot, "request_backup", return_value="countdown") as request_backup, \
             mock.patch.object(self.bot, "game_say"):
            self.bot.handle_chat_command("steve", "!backup")
        request_backup.assert_called_once_with("steve")

    def test_missing_backup_tools_are_reported_in_game(self):
        self.players_file.write_text(json.dumps({"backup_players": ["steve"], "configured": True,
                                                "allow_all": False}), encoding="utf-8")
        with mock.patch.object(self.bot, "request_backup", return_value="missing_tools"), \
                mock.patch.object(self.bot, "game_say") as say:
            self.bot.handle_chat_command("steve", "!backup")
        self.assertIn("p7zip-full", say.call_args.args[0])
        self.assertNotIn("gnupg", say.call_args.args[0])


if __name__ == "__main__":
    unittest.main()
