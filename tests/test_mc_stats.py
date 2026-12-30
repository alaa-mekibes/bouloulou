import json
import tempfile
import unittest
from pathlib import Path

from tests import bot_harness  # noqa: F401
import mc_stats


UUID = "442088d4-d1e2-3417-b1cd-dea04af7f4f9"
OTHER_UUID = "5d397a2a-9a34-3485-acc6-bcd2d5439397"


class McStatsTests(unittest.TestCase):
    def setUp(self):
        self.tmp = tempfile.TemporaryDirectory()
        self.root = Path(self.tmp.name)
        self.stats_dir = self.root / "stats"
        self.stats_dir.mkdir()
        self.usercache = self.root / "usercache.json"
        self.usercache.write_text(json.dumps([
            {"uuid": UUID, "name": "alaa", "expiresOn": "2026-03-07 21:01:08 +0000"},
            {"uuid": OTHER_UUID, "name": "chemsou_", "expiresOn": "2026-03-07 19:54:28 +0000"},
        ]), encoding="utf-8")

    def tearDown(self):
        self.tmp.cleanup()

    def write_player(self, uuid, payload):
        (self.stats_dir / f"{uuid}.json").write_text(json.dumps(payload), encoding="utf-8")

    def sample_payload(self):
        return {
            "stats": {
                "minecraft:custom": {
                    "minecraft:deaths": 7,
                    "minecraft:play_time": 36000,
                    "minecraft:total_world_time": 40000,
                    "minecraft:walk_one_cm": 1000,
                    "minecraft:sprint_one_cm": 200,
                    "minecraft:swim_one_cm": 50,
                    "minecraft:fly_one_cm": 25,
                    "minecraft:jump": 12,
                },
                "minecraft:crafted": {
                    "minecraft:oak_planks": 24,
                    "minecraft:stick": 6,
                },
                "minecraft:picked_up": {
                    "minecraft:oak_log": 15,
                    "minecraft:diamond": 5,
                },
                "minecraft:mined": {
                    "minecraft:stone": 100,
                    "minecraft:iron_ore": 5,
                    "minecraft:diamond_ore": 4,
                    "minecraft:deepslate_diamond_ore": 3,
                    "minecraft:ancient_debris": 2,
                },
                "minecraft:killed": {
                    "minecraft:zombie": 9,
                    "minecraft:player": 3,
                },
            },
            "DataVersion": 4671,
        }

    def test_load_player_stats_maps_uuids_and_aggregates(self):
        self.write_player(UUID, self.sample_payload())
        self.write_player(OTHER_UUID, {"stats": {"minecraft:custom": {"minecraft:deaths": 3}}})

        data = mc_stats.load_player_stats(self.stats_dir, self.usercache)

        self.assertEqual(
            {key: value for key, value in data["alaa"].items() if not key.startswith("_")},
            {
                "deaths": 7,
                "playtime_ticks": 36000,
                "distance_cm": 1275,
                "mined": 114,
                "diamonds": 7,
                "debris": 2,
                "mob_kills": 9,
                "player_kills": 3,
                "total_kills": 12,
                "crafted": 30,
                "picked_up": 20,
                "jumps": 12,
            },
        )
        self.assertEqual(data["chemsou_"]["deaths"], 3)
        self.assertEqual(data["chemsou_"]["mined"], 0)

    def test_load_player_stats_keeps_unnamed_and_broken_players(self):
        self.write_player(UUID, self.sample_payload())
        unknown = self.stats_dir / f"{OTHER_UUID}.json"
        unknown.write_text("not json", encoding="utf-8")
        (self.stats_dir / "00000000-0000-0000-0000-000000000000.json").write_text(
            json.dumps({"stats": {"minecraft:custom": {"minecraft:deaths": 99}}}),
            encoding="utf-8",
        )

        data = mc_stats.load_player_stats(self.stats_dir, self.usercache)

        self.assertEqual(set(data), {"alaa", "chemsou_", "00000000"})
        self.assertEqual(data["alaa"]["deaths"], 7)
        self.assertEqual(data["00000000"]["deaths"], 99)
        self.assertEqual(data["chemsou_"]["_status"], "unavailable")

    def test_one_player_per_valid_uuid_even_with_broken_json(self):
        self.usercache.write_text("[]", encoding="utf-8")
        uuids = [f"00000000-0000-4000-8000-{number:012x}" for number in range(11)]
        for uuid in uuids:
            self.write_player(uuid, self.sample_payload())
        (self.stats_dir / f"{uuids[-1]}.json").write_text("{", encoding="utf-8")
        (self.stats_dir / "not-a-uuid.json").write_text("{}", encoding="utf-8")

        data = mc_stats.load_player_stats(self.stats_dir, self.usercache)

        self.assertEqual(len(data), 11)
        self.assertEqual({player["_uuid"] for player in data.values()}, set(uuids))
        broken = next(player for player in data.values() if player["_uuid"] == uuids[-1])
        self.assertEqual(broken["_status"], "unavailable")

    def test_play_time_uses_modern_key_when_both_exist(self):
        self.write_player(UUID, {"stats": {"minecraft:custom": {
            "minecraft:play_time": 2400, "minecraft:play_one_minute": 1200}}})
        self.assertEqual(mc_stats.load_player_stats(self.stats_dir, self.usercache)
                         ["alaa"]["playtime_ticks"], 2400)

    def test_play_time_uses_earlier_namespaced_key(self):
        self.write_player(UUID, {"stats": {"minecraft:custom": {
            "minecraft:play_one_minute": 1200}}})
        self.assertEqual(mc_stats.load_player_stats(self.stats_dir, self.usercache)
                         ["alaa"]["playtime_ticks"], 1200)

    def test_flat_legacy_stats_are_in_ticks_and_centimeters(self):
        self.write_player(UUID, {
            "stat.playOneMinute": 1200, "stat.deaths": 2,
            "stat.mobKills": 3, "stat.playerKills": 1,
            "stat.walkOneCm": 100, "stat.sprintOneCm": 50})
        player = mc_stats.load_player_stats(self.stats_dir, self.usercache)["alaa"]
        self.assertEqual(player["playtime_ticks"], 1200)
        self.assertEqual(player["distance_cm"], 150)
        self.assertEqual(player["deaths"], 2)
        self.assertEqual(player["mob_kills"], 3)
        self.assertEqual(player["_status"], "supported")

    def test_unknown_stats_format_keeps_player(self):
        self.write_player(UUID, {"unfamiliar": {"time": 12}})
        player = mc_stats.load_player_stats(self.stats_dir, self.usercache)["alaa"]
        self.assertEqual(player["_status"], "unsupported")

    def test_top_players_sorts_filters_zero_and_limits(self):
        data = {
            "alaa": {"deaths": 7},
            "chemsou_": {"deaths": 12},
            "peter": {"deaths": 0},
            "samaka": {"deaths": 12},
        }

        self.assertEqual(
            mc_stats.top_players(data, "deaths", limit=2),
            [("chemsou_", 12), ("samaka", 12)],
        )
        self.assertEqual(mc_stats.top_players(data, "mined", limit=5), [])

    def test_find_player_is_case_insensitive(self):
        data = {"alaa": {"deaths": 7}}

        name, stats = mc_stats.find_player(data, "  ALAA  ")

        self.assertEqual(name, "alaa")
        self.assertEqual(stats["deaths"], 7)
        self.assertEqual(mc_stats.find_player(data, "nobody"), (None, None))

    def test_format_value(self):
        self.assertEqual(mc_stats.format_value("deaths", 7), "7")
        self.assertEqual(mc_stats.format_value("playtime_ticks", 36000), "30m")
        self.assertEqual(mc_stats.format_value("playtime_ticks", 90000), "1h 15m")
        self.assertEqual(mc_stats.format_value("distance_cm", 1275), "13 m")
        self.assertEqual(mc_stats.format_value("distance_cm", 150000), "1.50 km")

    def test_paginate_clamps_out_of_range_pages(self):
        rows = [(f"p{i}", i) for i in range(1, 26)]

        self.assertEqual(mc_stats.paginate(rows, 2, 10), (rows[10:20], 2, 3))
        self.assertEqual(mc_stats.paginate(rows, 99, 10), (rows[20:25], 3, 3))
        self.assertEqual(mc_stats.paginate(rows, 0, 10), (rows[:10], 1, 3))


class RenderTests(unittest.TestCase):
    def setUp(self):
        self.data = {
            "alaa": {metric: 0 for metric in mc_stats.METRICS},
            "chemsou_": {metric: 0 for metric in mc_stats.METRICS},
        }
        self.data["alaa"]["deaths"] = 7
        self.data["chemsou_"]["deaths"] = 12

    @staticmethod
    def t(key, **fields):
        return key + "".join(f"[{k}={v}]" for k, v in sorted(fields.items()))

    def test_render_top(self):
        out = mc_stats.render_top(self.data, "deaths", self.t, page=1, size=1)

        self.assertIn("stats.top.title", out)
        self.assertIn("stats.metric.deaths", out)
        self.assertIn("name=chemsou_", out)
        self.assertIn("value=12", out)
        self.assertNotIn("name=alaa", out)
        self.assertIn(
            "stats.top.no_metric",
            mc_stats.render_top(self.data, "mined", self.t, page=1, size=10),
        )

    def test_render_top_page_numbers_rows_across_pages(self):
        data = {
            f"p{i}": {metric: 0 for metric in mc_stats.METRICS}
            for i in range(1, 13)
        }
        for i in range(1, 13):
            data[f"p{i}"]["deaths"] = 20 - i

        out = mc_stats.render_top(data, "deaths", self.t, page=2, size=10)

        self.assertIn("page=2", out)
        self.assertIn("pages=2", out)
        self.assertIn("rank=11", out)
        self.assertIn("name=p11", out)
        self.assertNotIn("name=p1[", out)

    def test_render_compare_highlights_winner_and_handles_missing_player(self):
        self.data["alaa"]["diamonds"] = 7
        self.data["chemsou_"]["diamonds"] = 3

        out = mc_stats.render_compare(self.data, " ALAA ", "chemsou_", self.t)

        self.assertIn("stats.compare.title", out)
        self.assertIn("first=alaa", out)
        self.assertIn("second=chemsou_", out)
        self.assertIn("stats.compare.win_first", out)
        self.assertIn(
            "stats.compare.not_found",
            mc_stats.render_compare(self.data, "nobody", "alaa", self.t),
        )

    def test_render_rank_shows_positions_for_every_metric(self):
        self.data["alaa"]["deaths"] = 7
        self.data["chemsou_"]["deaths"] = 12

        out = mc_stats.render_rank(self.data, "alaa", self.t)

        self.assertIn("stats.rank.title", out)
        self.assertIn("rank=2", out)
        self.assertIn("total=2", out)
        self.assertIn("stats.rank.unranked", out)
        self.assertIn(
            "stats.rank.not_found",
            mc_stats.render_rank(self.data, "nobody", self.t),
        )

    def test_render_profile(self):
        out = mc_stats.render_profile(self.data, " ALAA ", self.t)

        self.assertIn("name=alaa", out)
        self.assertIn("stats.metric.deaths", out)
        self.assertIn("value=7", out)
        self.assertIn("stats.profile.not_found",
                      mc_stats.render_profile(self.data, "nobody", self.t))

    def test_player_list_includes_zero_and_unavailable_players_on_pages(self):
        data = {f"player{i:02}": {"deaths": 0} for i in range(11)}
        data["player10"]["_status"] = "unavailable"
        out = mc_stats.render_players(data, self.t, page=2, size=10)
        self.assertIn("name=player10", out)
        self.assertIn("page=2", out)
        self.assertIn("pages=2", out)
        self.assertIn("stats.players.unavailable", out)

    def test_profile_reports_unavailable_or_unsupported_not_zero(self):
        self.data["alaa"]["_status"] = "unavailable"
        self.data["alaa"]["_updated"] = 0
        out = mc_stats.render_profile(self.data, "alaa", self.t)
        self.assertIn("stats.profile.unavailable", out)
        self.assertNotIn("stats.profile.row", out)
        self.assertIn("1970-01-01", out)
        self.data["alaa"]["_status"] = "unsupported"
        self.assertIn("stats.profile.unsupported",
                      mc_stats.render_profile(self.data, "alaa", self.t))

    def test_player_list_empty_has_clear_message(self):
        self.assertIn("stats.players.empty", mc_stats.render_players({}, self.t))

if __name__ == "__main__":
    unittest.main()
