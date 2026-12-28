import unittest
from datetime import datetime
from unittest import mock

from tests.bot_harness import load_bot


class AmbientTests(unittest.TestCase):
    def setUp(self):
        self.bot = load_bot()

    def run_resync_once(self, online):
        with mock.patch.object(self.bot.time, "sleep", side_effect=[None, StopIteration]), \
                mock.patch.object(self.bot, "backup_running", return_value=False), \
                mock.patch.object(self.bot, "refresh_online", return_value=online), \
                mock.patch.object(self.bot, "save_state"), \
                mock.patch.object(self.bot, "random_ambient_tick") as tick:
            with self.assertRaises(StopIteration):
                self.bot.resync_loop()
        return tick

    def test_resync_only_ticks_after_successful_online_refresh(self):
        self.run_resync_once({"alaa"}).assert_called_once_with()
        self.run_resync_once(None).assert_not_called()

    def test_tg_send_records_only_confirmed_delivery(self):
        with mock.patch.object(self.bot.time, "time", return_value=200), \
                mock.patch.object(self.bot, "tg_api", return_value={"ok": True}):
            self.bot.tg_send("hi")
        self.assertEqual(self.bot._ambient_last_activity, 200)
        with mock.patch.object(self.bot.time, "time", return_value=300), \
                mock.patch.object(self.bot, "tg_api", return_value={"ok": False}):
            self.bot.tg_send("no")
        self.assertEqual(self.bot._ambient_last_activity, 200)

    def test_game_send_requires_successful_exit_even_with_empty_stdout(self):
        success = mock.Mock(returncode=0, stdout="")
        failed = mock.Mock(returncode=1, stdout="")
        with mock.patch.object(self.bot.time, "time", return_value=200), \
                mock.patch.object(self.bot.subprocess, "run", return_value=success):
            self.assertTrue(self.bot.game_say("hi"))
        self.assertEqual(self.bot._ambient_last_activity, 200)
        with mock.patch.object(self.bot.time, "time", return_value=300), \
                mock.patch.object(self.bot.subprocess, "run", return_value=failed):
            self.assertFalse(self.bot.game_say("no"))
        self.assertEqual(self.bot._ambient_last_activity, 200)

    def run_due_tick(self, game, telegram):
        now = 1_000_000
        state = {
            "last_tick": now - 60, "target": 20, "budget": 25,
            "day": datetime.now().strftime("%Y-%m-%d"),
            "sent_today": 1, "players": ["alaa"],
            "present_since": now - 1000, "last_join_at": now - 1000,
            "last_sent_at": now - 1000,
        }
        self.bot._ambient_cache = state
        with mock.patch.object(self.bot.time, "time", return_value=now), \
                mock.patch.object(self.bot, "get_online", return_value={"alaa"}), \
                mock.patch.object(self.bot, "is_fake_player", return_value=False), \
                mock.patch.object(self.bot, "pick_line", return_value=("game", "tg")), \
                mock.patch.object(self.bot, "game_say", return_value=game), \
                mock.patch.object(self.bot, "tg_send", return_value=telegram), \
                mock.patch.object(self.bot, "_ambient_save"), \
                mock.patch.object(self.bot.random, "random", return_value=0):
            self.bot.random_ambient_tick()
        return state

    def test_first_tick_never_credits_time_from_previous_process(self):
        now = 1_000_000
        state = {"last_tick": now - 100, "target": 1000, "budget": 5,
                 "players": ["alaa"], "present_since": now - 1000}
        self.bot._ambient_cache = state
        with mock.patch.object(self.bot.time, "time", return_value=now), \
                mock.patch.object(self.bot, "get_online", return_value={"alaa"}), \
                mock.patch.object(self.bot, "is_fake_player", return_value=False), \
                mock.patch.object(self.bot, "_ambient_save"):
            self.bot.random_ambient_tick()
        self.assertEqual(state["budget"], 5)

    def test_total_failure_keeps_due_budget_and_records_no_delivery(self):
        state = self.run_due_tick(False, None)
        self.assertEqual(state["sent_today"], 1)
        self.assertGreaterEqual(state["budget"], 25)
        self.assertEqual(state.get("history", []), [])
        self.assertGreater(state["retry_at"], 1_000_000)

    def test_partial_success_records_only_successful_channels(self):
        for game, telegram, expected in (
            (True, None, ["game"]), (False, {"ok": True}, ["telegram"])
        ):
            with self.subTest(channels=expected):
                self.bot = load_bot()
                state = self.run_due_tick(game, telegram)
                self.assertEqual(state["sent_today"], 2)
                self.assertEqual(state["budget"], 0)
                self.assertEqual(state["history"][-1]["channels"], expected)


if __name__ == "__main__":
    unittest.main()
