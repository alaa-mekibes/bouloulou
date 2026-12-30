import json
import unittest
from pathlib import Path

from tests import bot_harness  # noqa: F401
import bot_ui

ROOT = Path(__file__).resolve().parents[1]


class MenuTextTests(unittest.TestCase):
    @staticmethod
    def format_template(value):
        return value.format(bot="Bouloulou", line="---")

    def test_menu_text_prefers_refreshed_layout_and_fills_placeholders(self):
        texts = {"menu.text": "old {bot}", "menu.text.v2": "new {bot} / {line}"}

        self.assertEqual(
            bot_ui.menu_text(lambda key: texts.get(key), self.format_template),
            "new Bouloulou / ---",
        )

    def test_menu_text_falls_back_to_legacy_layout(self):
        texts = {"menu.text": "old {bot}"}

        self.assertEqual(
            bot_ui.menu_text(lambda key: texts.get(key), self.format_template),
            "old Bouloulou",
        )


class TopCallbackTests(unittest.TestCase):
    @staticmethod
    def t(key, **fields):
        return key

    def test_parse_top_menu_callback(self):
        self.assertEqual(bot_ui.parse_top_callback("top:menu"), ("menu", None, None))

    def test_parse_top_category_callback(self):
        self.assertEqual(
            bot_ui.parse_top_callback("top:diamonds:2"),
            ("category", "diamonds", 2),
        )

    def test_parse_top_callback_rejects_bad_values(self):
        for data in ("top:nope:1", "top:deaths:abc", "top:deaths:0", "anything", "top:deaths"):
            with self.subTest(data=data):
                self.assertIsNone(bot_ui.parse_top_callback(data))

    def test_category_buttons_use_every_supported_metric(self):
        buttons = bot_ui.top_category_buttons(self.t)
        flat = [button for row in buttons for button in row]

        self.assertEqual(
            [button["callback_data"] for button in flat],
            [
                "top:deaths:1",
                "top:total_kills:1",
                "top:mob_kills:1",
                "top:playtime_ticks:1",
                "top:diamonds:1",
                "top:mined:1",
                "top:debris:1",
                "top:crafted:1",
                "top:picked_up:1",
                "top:distance_cm:1",
                "top:jumps:1",
            ],
        )
        self.assertIn("stats.metric.total_kills", [button["text"] for button in flat])

    def test_page_buttons_include_navigation_and_categories(self):
        buttons = bot_ui.top_page_buttons(self.t, "diamonds", 2, 3)
        flat = [button for row in buttons for button in row]

        self.assertEqual(
            [button["callback_data"] for button in flat],
            ["top:diamonds:1", "top:menu", "top:diamonds:3"],
        )
        self.assertEqual(flat[1]["text"], "stats.top.categories")

    def test_page_buttons_omit_edges(self):
        first = [b for row in bot_ui.top_page_buttons(self.t, "deaths", 1, 3) for b in row]
        last = [b for row in bot_ui.top_page_buttons(self.t, "deaths", 3, 3) for b in row]

        self.assertEqual([b["callback_data"] for b in first], ["top:menu", "top:deaths:2"])
        self.assertEqual([b["callback_data"] for b in last], ["top:deaths:2", "top:menu"])

    def test_player_pages_have_navigation(self):
        first = bot_ui.player_page_buttons(self.t, 1, 2)
        last = bot_ui.player_page_buttons(self.t, 2, 2)
        self.assertEqual(first[0][0]["callback_data"], "players:2")
        self.assertEqual(last[0][0]["callback_data"], "players:1")


class ActorAttributionTests(unittest.TestCase):
    def test_actor_label_prefers_username(self):
        self.assertEqual(
            bot_ui.actor_label({"username": "alaa", "first_name": "Alaa"}, "fallback"),
            "@alaa",
        )

    def test_actor_label_falls_back_to_first_name(self):
        self.assertEqual(
            bot_ui.actor_label({"first_name": "Alaa"}, "fallback"),
            "Alaa",
        )

    def test_actor_label_uses_fallback_when_no_name_exists(self):
        self.assertEqual(bot_ui.actor_label({}, "fallback"), "fallback")

    def test_attribution_key_matches_each_category(self):
        expected = {
            "deaths": "stats.actor.deaths",
            "total_kills": "stats.actor.total_kills",
            "mob_kills": "stats.actor.mob_kills",
            "player_kills": "stats.actor.player_kills",
            "playtime_ticks": "stats.actor.playtime_ticks",
            "diamonds": "stats.actor.diamonds",
            "mined": "stats.actor.mined",
            "debris": "stats.actor.debris",
            "crafted": "stats.actor.crafted",
            "picked_up": "stats.actor.picked_up",
            "distance_cm": "stats.actor.distance_cm",
            "jumps": "stats.actor.jumps",
        }

        for metric, key in expected.items():
            with self.subTest(metric=metric):
                self.assertEqual(bot_ui.attribution_key(metric), key)

    def test_attribution_key_falls_back_to_general(self):
        self.assertEqual(bot_ui.attribution_key(None), "stats.actor.general")
        self.assertEqual(bot_ui.attribution_key("unknown"), "stats.actor.general")


class LanguageKeyTests(unittest.TestCase):
    REQUIRED = (
        "menu.text.v2",
        "cmd.compare",
        "cmd.rank",
        "cmd.myprofile",
        "stats.metric.total_kills",
        "stats.metric.player_kills",
        "stats.top.menu_title",
        "stats.top.menu_hint",
        "stats.top.categories",
        "stats.top.prev",
        "stats.top.next",
        "stats.compare.title",
        "stats.compare.row",
        "stats.compare.not_found",
        "stats.compare.win_first",
        "stats.compare.win_second",
        "stats.compare.tie",
        "stats.usage_compare",
        "stats.rank.title",
        "stats.rank.row",
        "stats.rank.not_found",
        "stats.rank.position",
        "stats.rank.unranked",
        "stats.usage_rank",
        "stats.usage_myprofile",
        "stats.actor.general",
        "stats.actor.deaths",
        "stats.actor.total_kills",
        "stats.actor.mob_kills",
        "stats.actor.player_kills",
        "stats.actor.playtime_ticks",
        "stats.actor.diamonds",
        "stats.actor.mined",
        "stats.actor.debris",
        "stats.actor.crafted",
        "stats.actor.picked_up",
        "stats.actor.distance_cm",
        "stats.actor.jumps",
    )

    def test_both_languages_have_stats_ui_keys(self):
        for code in ("en", "ar"):
            with self.subTest(language=code):
                path = ROOT / "language" / code / "texts.json"
                data = json.loads(path.read_text(encoding="utf-8"))
                self.assertEqual([key for key in self.REQUIRED if key not in data], [])


if __name__ == "__main__":
    unittest.main()
