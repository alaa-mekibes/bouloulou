"""Isolated read-only sample broker for the local dashboard preview."""

import argparse
import hashlib
import json
import os
import socketserver
import time


LOGS = [
    "[12:01:04] [Server thread/INFO]: [Preview] Minecraft server started",
    "[12:03:18] [Server thread/INFO]: PreviewAlex joined the game",
    "[12:06:30] [Server thread/WARN]: [Preview] Sample warning for log styling",
    "[12:08:12] [Server thread/INFO]: PreviewSam joined the game",
]
STAT_KEYS = (
    "deaths", "total_kills", "mob_kills", "player_kills", "playtime_ticks",
    "distance_cm", "mined", "diamonds", "debris", "crafted", "picked_up", "jumps",
)
SETTINGS = {
    "motd": "[Preview] Bouloulou", "max-players": 20, "difficulty": "normal",
    "gamemode": "survival", "pvp": True, "spawn-protection": 16,
    "allow-nether": True, "enable-command-block": False, "force-gamemode": False,
    "view-distance": 10, "simulation-distance": 10,
}


def reply(request):
    if not isinstance(request, dict) or set(request) != {"version", "action", "args"}:
        return {"version": 1, "ok": False, "error": {
            "code": "bad_request", "message": "Invalid preview request."}}
    version = request["version"]
    action = request["action"]
    args = request["args"]
    if type(version) is not int or version not in range(1, 6) or not isinstance(action, str) or not isinstance(args, dict):
        return {"version": 1, "ok": False, "error": {
            "code": "bad_request", "message": "Invalid preview request."}}
    stats = []
    for name, deaths in (("PreviewAlex", 2), ("PreviewSam", 0)):
        record = {"name": name, "status": "supported"}
        record.update(dict.fromkeys(STAT_KEYS, 0))
        record.update(deaths=deaths, total_kills=9, mob_kills=8, player_kills=1,
                      playtime_ticks=72000, distance_cm=123456, mined=340, diamonds=7,
                      crafted=83, picked_up=112, jumps=245)
        stats.append(record)
    samples = {
        "server.status": {"installed": True, "running": True},
        "server.logs_recent": {"lines": LOGS},
        "server.logs_stream": {"cursor": str(time.time_ns()),
                               "lines": LOGS, "offset": 0},
        "server.metrics": {"cpu_percent": "12.5%", "memory_usage": "512MiB / 2GiB",
                           "memory_percent": "25%", "host_disk_used_bytes": 400000000,
                           "host_disk_total_bytes": 1000000000, "uptime_seconds": 3720},
        "players.online": {"online": 2, "max": 20, "names": ["PreviewAlex", "PreviewSam"]},
        "players.stats": {"players": stats},
        "console.execute_rcon": {"output": "[Preview only] Command received; no Minecraft server was contacted."},
        "backup.list": {"backups": []},
        "backup.schedule_get": {"schedule": "disabled"},
        "bot.status": {"installed": True, "running": True},
        "bot.settings_get_masked": {"installed": True, "token_configured": False,
                                    "chat_id": "", "group_chat_id": "",
                                    "language": "en", "languages": ["en", "ar"]},
        "backup_permissions.get": {"mode": "none", "players": []},
        "fake_players.list": {"rules": {"names": ["PreviewBot"], "prefixes": [],
                                       "suffixes": [], "patterns": []}},
        "server.settings_get": {"settings": SETTINGS, "version": hashlib.sha256(
            json.dumps(SETTINGS, sort_keys=True).encode()).hexdigest()},
        "bouloulou.version": {"version": "v1.6.0"},
        "bouloulou.update_availability": {"status": "unknown"},
    }
    if action not in samples:
        return {"version": version, "ok": False, "error": {
            "code": "unavailable", "message": "Preview only: this action cannot change a real server."}}
    return {"version": version, "ok": True, "result": samples[action]}


class Handler(socketserver.StreamRequestHandler):
    def handle(self):
        line = self.rfile.readline(65537)
        try:
            request = json.loads(line) if len(line) <= 65536 else None
            response = reply(request)
        except (ValueError, TypeError):
            response = reply(None)
        self.wfile.write((json.dumps(response, separators=(",", ":")) + "\n").encode())


class Server(socketserver.ThreadingUnixStreamServer):
    daemon_threads = True


def main():
    parser = argparse.ArgumentParser()
    parser.add_argument("--socket", required=True)
    args = parser.parse_args()
    os.umask(0o077)
    if os.path.lexists(args.socket):
        raise SystemExit("Preview socket already exists; stop the preview first.")
    with Server(args.socket, Handler) as server:
        server.serve_forever()


if __name__ == "__main__":
    main()
