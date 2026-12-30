import gzip
import json
import os
import struct
import tempfile
import unittest
from pathlib import Path

from tests import bot_harness  # noqa: F401
import mc_stats


UUID = "442088d4-d1e2-3417-b1cd-dea04af7f4f9"


def nbt_string(name, value):
    name = name.encode()
    value = value.encode()
    return b"\x08" + struct.pack(">H", len(name)) + name + struct.pack(">H", len(value)) + value


class PlayerNamesTests(unittest.TestCase):
    def setUp(self):
        self.tmp = tempfile.TemporaryDirectory()
        self.addCleanup(self.tmp.cleanup)
        self.root = Path(self.tmp.name)
        self.data = self.root / "minecraft" / "data"
        self.stats = self.data / "world" / "stats"
        self.players = self.data / "world" / "playerdata"
        self.players.mkdir(parents=True)
        self.stats.mkdir()
        (self.stats / f"{UUID}.json").write_text(
            '{"stats":{"minecraft:custom":{}}}', encoding="utf-8")
        self.saved = self.root / "bouloulou" / "player_names.json"
        self.saved.parent.mkdir()

    def load(self):
        return mc_stats.load_player_stats(
            self.stats, self.data / "usercache.json",
            server_root=self.data.parent, player_data_dir=self.players,
            saved_names_path=self.saved)

    def test_server_root_cache_recovers_name_and_saves_outside_server(self):
        (self.data.parent / "usercache.json").write_text(
            json.dumps([{"uuid": UUID, "name": "OldFriend"}]), encoding="utf-8")

        self.assertIn("OldFriend", self.load())
        self.assertEqual(json.loads(self.saved.read_text())[UUID]["name"], "OldFriend")
        self.assertFalse((self.data / "player_names.json").exists())
        (self.data.parent / "usercache.json").unlink()
        self.assertIn("OldFriend", self.load())

    def test_broken_sources_fall_back_to_data_cache_and_uuid(self):
        (self.players / f"{UUID}.dat").write_bytes(b"broken")
        (self.data.parent / "usercache.json").write_text("{", encoding="utf-8")
        (self.data / "usercache.json").write_text(
            json.dumps([{"uuid": UUID, "name": "NewFriend"}]), encoding="utf-8")
        self.assertIn("NewFriend", self.load())
        (self.data / "usercache.json").unlink()
        self.saved.unlink()
        self.assertIn(UUID[:8], self.load())

    def test_gzipped_bukkit_name_is_used_before_usercache(self):
        root_compound = b"\x0a\x00\x00" + nbt_string("bukkit.lastKnownName", "FromDat") + b"\x00"
        (self.players / f"{UUID}.dat").write_bytes(gzip.compress(root_compound))
        (self.data.parent / "usercache.json").write_text(
            json.dumps([{"uuid": UUID, "name": "FromCache"}]), encoding="utf-8")
        self.assertIn("FromDat", self.load())

    def test_newer_server_name_replaces_saved_name(self):
        self.saved.write_text(json.dumps({
            UUID: {"name": "Previous", "updated": 0}}), encoding="utf-8")
        (self.data.parent / "usercache.json").write_text(
            json.dumps([{"uuid": UUID, "name": "Current"}]), encoding="utf-8")
        self.assertIn("Current", self.load())

    def test_broken_saved_names_and_missing_caches_fall_back_to_whitelist(self):
        self.saved.write_text("{", encoding="utf-8")
        (self.data.parent / "whitelist.json").write_text(
            json.dumps([{"uuid": UUID, "name": "Whitelisted"}]), encoding="utf-8")
        self.assertIn("Whitelisted", self.load())

    def test_stale_root_cache_does_not_override_newer_data_cache(self):
        self.saved.write_text(json.dumps({
            UUID: {"name": "Saved", "updated": 100}}), encoding="utf-8")
        old = self.data.parent / "usercache.json"
        old.write_text(json.dumps([{"uuid": UUID, "name": "Old"}]), encoding="utf-8")
        os.utime(old, (50, 50))
        current = self.data / "usercache.json"
        current.write_text(json.dumps([{"uuid": UUID, "name": "Current"}]), encoding="utf-8")
        os.utime(current, (200, 200))
        self.assertIn("Current", self.load())
