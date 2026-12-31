import importlib.util
import os
from pathlib import Path
import unittest


MODULE = Path(__file__).resolve().parents[1] / "scripts" / "preview_broker.py"


@unittest.skipUnless(os.name == "posix", "Preview broker runs on Ubuntu")
class PreviewBrokerTests(unittest.TestCase):
    @classmethod
    def setUpClass(cls):
        spec = importlib.util.spec_from_file_location("preview_broker", MODULE)
        cls.broker = importlib.util.module_from_spec(spec)
        spec.loader.exec_module(cls.broker)

    def test_dashboard_pages_receive_sample_data(self):
        cases = {
            "server.status": ("installed", True),
            "server.logs_recent": ("lines", True),
            "server.metrics": ("cpu_percent", "12.5%"),
            "players.online": ("online", 2),
            "players.stats": ("players", True),
            "console.execute_rcon": ("output", True),
            "backup.list": ("backups", True),
            "bot.status": ("installed", True),
            "server.settings_get": ("settings", True),
        }
        for action, (key, expected) in cases.items():
            with self.subTest(action=action):
                response = self.broker.reply({"version": 2, "action": action, "args": {}})
                self.assertTrue(response["ok"])
                self.assertIn(key, response["result"])
                if expected is not True:
                    self.assertEqual(response["result"][key], expected)
        stats = self.broker.reply({"version": 2, "action": "players.stats", "args": {}})
        self.assertEqual(len(stats["result"]["players"]), 2)
        self.assertIn("deaths", stats["result"]["players"][0])
        settings = self.broker.reply({"version": 5, "action": "server.settings_get", "args": {}})
        self.assertRegex(settings["result"]["version"], r"^[0-9a-f]{64}$")
        self.assertEqual(len(settings["result"]["settings"]), 11)

    def test_mutations_and_unknown_actions_fail_closed(self):
        for action in ("server.stop", "backup.restore", "bot.configure_existing",
                       "server.settings_apply", "unexpected.action"):
            with self.subTest(action=action):
                response = self.broker.reply({"version": 5, "action": action, "args": {}})
                self.assertFalse(response["ok"])
                self.assertEqual(response["error"]["code"], "unavailable")

    def test_malformed_request_fails_closed(self):
        self.assertFalse(self.broker.reply({"version": 3, "action": "server.status"})["ok"])
