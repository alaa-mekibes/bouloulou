import json
import io
import tempfile
import unittest
from pathlib import Path
from unittest import mock

from tests import bot_harness  # noqa: F401
import fake_players
from tests.bot_harness import load_bot


class FakePlayerTests(unittest.TestCase):
    def setUp(self):
        self.temp = tempfile.TemporaryDirectory()
        self.addCleanup(self.temp.cleanup)
        self.path = Path(self.temp.name) / "fake_players.json"

    def test_compile_accepts_all_four_kinds_case_insensitively_and_strings(self):
        compiled = fake_players.compile_rules({
            "names": "Bot", "prefixes": ["NPC_"], "suffixes": ["_FAKE"],
            "patterns": ["^Test\\d+$"],
        })
        self.assertIn("bot", compiled["names"])
        self.assertEqual(compiled["prefixes"], ("npc_",))
        self.assertEqual(compiled["suffixes"], ("_fake",))
        self.assertTrue(compiled["patterns"][0].search("TEST8"))

    def test_invalid_data_and_regex_raise(self):
        for payload in ([], {"names": 5}, {"suffixes": [1]},
                        {"patterns": "["}, {"patterns": [""]}):
            with self.subTest(payload=payload), self.assertRaises(ValueError):
                fake_players.compile_rules(payload)

    def test_bot_keeps_previous_rules_on_invalid_json_and_regex(self):
        bot = load_bot()
        bot.FAKE_PLAYERS_FILE = str(self.path)
        self.path.write_text(json.dumps({"names": ["Bot"]}), encoding="utf-8")
        bot.reload_fake_players(force=True)
        self.assertTrue(bot.is_fake_player("BOT"))
        self.path.write_text("not json", encoding="utf-8")
        bot.reload_fake_players(force=True)
        self.assertTrue(bot.is_fake_player("BOT"))
        self.path.write_text(json.dumps({"patterns": ["["]}), encoding="utf-8")
        bot.reload_fake_players(force=True)
        self.assertTrue(bot.is_fake_player("BOT"))
        self.path.write_text(json.dumps({"prefixes": ["npc_"]}), encoding="utf-8")
        bot.reload_fake_players(force=True)
        self.assertFalse(bot.is_fake_player("BOT"))
        self.assertTrue(bot.is_fake_player("NPC_001"))

    def test_edit_four_kinds_preserves_other_fields_and_duplicate_case(self):
        self.path.write_text(json.dumps({"_help": "custom", "custom": 9}), encoding="utf-8")
        for kind, value in (("names", "Bot"), ("prefixes", "NPC_"),
                            ("suffixes", "_FAKE"), ("patterns", r"^X[$]$")):
            self.assertTrue(fake_players.edit_rule(self.path, kind, "add", value))
            duplicate = value if kind == "patterns" else value.swapcase()
            self.assertFalse(fake_players.edit_rule(self.path, kind, "add", duplicate))
            data = json.loads(self.path.read_text(encoding="utf-8"))
            self.assertEqual(data["custom"], 9)
            self.assertEqual(data["_help"], "custom")
            self.assertIn(value, data[kind])
            self.assertTrue(fake_players.edit_rule(self.path, kind, "remove", value))
            self.assertFalse(fake_players.edit_rule(self.path, kind, "remove", value))

    def test_invalid_edit_and_failed_replace_leave_file_intact(self):
        self.path.write_text('{"names":["Bot"]}', encoding="utf-8")
        original = self.path.read_bytes()
        for kind, operation, value in (("bad", "add", "x"),
                                       ("patterns", "add", "["),
                                       ("names", "add", ""),
                                       ("names", "bad", "x")):
            with self.subTest(kind=kind, value=value), self.assertRaises(ValueError):
                fake_players.edit_rule(self.path, kind, operation, value)
            self.assertEqual(self.path.read_bytes(), original)
        with mock.patch("fake_players.os.replace", side_effect=OSError("disk failed")):
            with self.assertRaises(OSError):
                fake_players.edit_rule(self.path, "names", "add", "Other")
        self.assertEqual(self.path.read_bytes(), original)
        self.path.write_text('bad json', encoding="utf-8")
        with self.assertRaises(ValueError):
            fake_players.edit_rule(self.path, "names", "add", "Other")
        self.assertEqual(self.path.read_text(encoding="utf-8"), "bad json")

    def test_cli_reads_shell_punctuation_from_stdin_and_lists_rules(self):
        value = r"^Bot[$](x|y)$"
        with mock.patch("sys.stdin", io.StringIO(value + "\n")), \
             mock.patch("sys.stdout", new_callable=io.StringIO) as output:
            self.assertEqual(fake_players.main(["add", str(self.path), "patterns"]), 0)
            self.assertIn("updated", output.getvalue())
        with mock.patch("sys.stdout", new_callable=io.StringIO) as output:
            self.assertEqual(fake_players.main(["list", str(self.path)]), 0)
            self.assertIn(value, output.getvalue())

    def test_manager_keeps_update_menu_and_passes_rules_through_stdin(self):
        menu = (Path(__file__).resolve().parents[1] / "scripts" / "manager.sh").read_text(encoding="utf-8")
        self.assertIn('7) [ -f "$SCRIPTS_DIR/update.sh" ]', menu)
        self.assertIn("8) manage_fake_players ;;", menu)
        self.assertIn('printf \'%s\\n\' "$value" | python3 "$BOT_CODE_DIR/fake_players.py"', menu)


if __name__ == "__main__":
    unittest.main()
