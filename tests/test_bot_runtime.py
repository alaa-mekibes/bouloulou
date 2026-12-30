import json
import unittest
from pathlib import Path
from unittest import mock

from tests.bot_harness import load_bot


ROOT = Path(__file__).resolve().parents[1]


class BotWorldStatsTests(unittest.TestCase):
    def setUp(self):
        self.bot = load_bot()

    def test_deaths_use_world_stats_even_if_private_file_has_other_values(self):
        with mock.patch.object(self.bot, "vanilla_stats", return_value={
            "sam": {"deaths": 2}, "alaa": {"deaths": 7}, "zero": {"deaths": 0},
        }), mock.patch.object(self.bot, "load_json", return_value={
            "deaths": {"sam": 99},
        }), mock.patch.object(self.bot, "txt", side_effect=lambda key, **fields: f"{key}:{fields}"):
            self.assertEqual(self.bot.deaths_top(3), [("alaa", 7), ("sam", 2)])
            self.assertIn("alaa", self.bot.text_deaths())
            with mock.patch.object(self.bot, "game_say") as say:
                self.bot.handle_chat_command("alaa", "!deaths")
            self.assertIn("alaa", say.call_args.args[0])

    def test_missing_world_stats_have_no_death_totals(self):
        with mock.patch.object(self.bot, "vanilla_stats", return_value={}), \
                mock.patch.object(self.bot, "load_json", return_value={"deaths": {"old": 5}}):
            self.assertEqual(self.bot.deaths_top(), [])
            with mock.patch.object(self.bot, "txt", side_effect=lambda key, **fields: key):
                self.assertEqual(self.bot.text_deaths(), "deaths.empty")

    def test_death_announcement_does_not_pass_a_count(self):
        with mock.patch.object(self.bot, "is_known", return_value=True), \
                mock.patch.object(self.bot, "mark_online"), \
                mock.patch.object(self.bot, "save_json") as save_json, \
                mock.patch.object(self.bot, "announce") as announce:
            self.bot.handle_log_line("[12:00:00] [Server thread/INFO]: alaa fell from a high place")
        self.assertTrue(announce.called)
        save_json.assert_not_called()
        self.assertNotIn("count", announce.call_args.kwargs)

    def test_death_templates_do_not_reference_an_event_count(self):
        for lang in ("en", "ar"):
            with self.subTest(language=lang):
                data = json.loads((ROOT / "language" / lang / "responses.json").read_text(encoding="utf-8"))
                for key, category in data["categories"].items():
                    if key.startswith("death_"):
                        self.assertNotIn("{count}", category.get("description", ""), key)
                        for line in category["lines"]:
                            for text in line.values():
                                if isinstance(text, str):
                                    self.assertNotIn("{count}", text, key)

    def test_weekly_not_registered_or_available_in_menu(self):
        with mock.patch.object(self.bot, "txt", side_effect=lambda key, **fields: key), \
                mock.patch.object(self.bot, "tg_api") as api:
            self.bot.register_commands()
            buttons = self.bot.menu_buttons()
        commands = json.loads(api.call_args.args[1]["commands"])
        self.assertNotIn("weekly", {command["command"] for command in commands})
        self.assertNotIn("weekly", {button["callback_data"] for row in buttons for button in row})
        self.assertIn("players", {command["command"] for command in commands})
        self.assertIn("players:1", {button["callback_data"] for row in buttons for button in row})

    def test_old_weekly_callback_does_not_send_a_report(self):
        cb = {"id": "cb", "data": "weekly", "message": {
            "chat": {"id": self.bot.MAIN_CHAT}, "message_id": 1,
        }}
        with mock.patch.object(self.bot, "tg_answer_callback"), \
                mock.patch.object(self.bot, "tg_send") as send, \
                mock.patch.object(self.bot, "mc_stats") as stats:
            self.bot.handle_callback(cb)
        send.assert_not_called()
        stats.write_snapshot.assert_not_called()

    def test_stats_commands_do_not_write_snapshots(self):
        with mock.patch.object(self.bot, "vanilla_stats", return_value={
            "alaa": {"deaths": 1},
        }), mock.patch.object(self.bot, "vanilla_stats_dir", return_value="fixture"), \
             mock.patch.object(self.bot.mc_stats, "write_snapshot", create=True) as write_snapshot, \
                mock.patch.object(self.bot, "txt", side_effect=lambda key, **fields: key):
            self.bot.text_top("deaths")
            self.bot.text_player("alaa")
        write_snapshot.assert_not_called()


if __name__ == "__main__":
    unittest.main()
