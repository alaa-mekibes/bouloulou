import tempfile
import unittest
import os
from pathlib import Path
from unittest import mock

from tests import bot_harness  # noqa: F401
import mc_stats


class WorldLayoutTests(unittest.TestCase):
    def setUp(self):
        self.tmp = tempfile.TemporaryDirectory()
        self.addCleanup(self.tmp.cleanup)
        self.data = Path(self.tmp.name) / "minecraft" / "data"
        self.data.mkdir(parents=True)

    def test_legacy_layout_uses_custom_level_name(self):
        (self.data / "server.properties").write_text(
            "# world settings\nlevel-name=old_world\n", encoding="utf-8")
        stats = self.data / "old_world" / "stats"
        players = self.data / "old_world" / "playerdata"
        stats.mkdir(parents=True)
        players.mkdir()

        found_stats, found_players, checked = mc_stats.discover_world_paths(self.data)

        self.assertEqual(found_stats, stats)
        self.assertEqual(found_players, players)
        self.assertEqual(checked, (self.data / "old_world" / "players" / "stats", stats))

    def test_new_layout_takes_priority_even_when_empty(self):
        modern = self.data / "world" / "players"
        (modern / "stats").mkdir(parents=True)
        (modern / "data").mkdir()
        (self.data / "world" / "stats").mkdir()
        (self.data / "world" / "playerdata").mkdir()

        found_stats, found_players, _ = mc_stats.discover_world_paths(self.data)

        self.assertEqual(found_stats, modern / "stats")
        self.assertEqual(found_players, modern / "data")

    def test_missing_world_reports_checked_paths_without_creating_it(self):
        messages = []

        found_stats, found_players, checked = mc_stats.discover_world_paths(
            self.data, log=messages.append)

        self.assertIsNone(found_stats)
        self.assertIsNone(found_players)
        self.assertEqual(len(checked), 2)
        self.assertEqual(checked[-1], self.data / "world" / "stats")
        self.assertEqual(len(messages), 1)
        self.assertTrue(all(str(path) in messages[0] for path in checked))
        self.assertFalse((self.data / "world").exists())

    def test_bot_uses_configured_data_dir_and_reports_missing_stats(self):
        bot = bot_harness.load_bot()
        with mock.patch.object(bot, "MINECRAFT_PATH", str(self.data)), \
             mock.patch.object(bot, "MC_USERCACHE", str(self.data / "usercache.json")), \
             mock.patch.object(bot, "PLAYER_NAMES_FILE", str(self.data.parent.parent / "names.json")), \
             mock.patch.object(bot, "log") as log:
            self.assertEqual(bot.vanilla_stats(), {})
        self.assertIn(str(self.data / "world" / "stats"), log.call_args.args[0])

    def test_bot_retries_half_written_stats_even_with_unchanged_mtime(self):
        bot = bot_harness.load_bot()
        stats = self.data / "world" / "stats"
        stats.mkdir(parents=True)
        uuid = "442088d4-d1e2-3417-b1cd-dea04af7f4f9"
        file = stats / f"{uuid}.json"
        file.write_text("{", encoding="utf-8")
        timestamp = file.stat().st_mtime_ns
        with mock.patch.object(bot, "MINECRAFT_PATH", str(self.data)), \
             mock.patch.object(bot, "MC_USERCACHE", str(self.data / "usercache.json")), \
             mock.patch.object(bot, "PLAYER_NAMES_FILE", str(self.data.parent.parent / "names.json")):
            self.assertEqual(next(iter(bot.vanilla_stats().values()))["_status"], "unavailable")
            file.write_text('{"stats":{"minecraft:custom":{"minecraft:deaths":2}}}',
                            encoding="utf-8")
            os.utime(file, ns=(timestamp, timestamp))
            self.assertEqual(next(iter(bot.vanilla_stats().values()))["deaths"], 2)
