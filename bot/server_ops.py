"""Non-interactive Minecraft status, power and recent-log operations."""

import contextvars
import datetime
import json
import os
from pathlib import Path
import re
import selectors
import shutil
import subprocess
import sys
import time
try:
    from . import backup_ops, bot_ops, mc_stats, operation_lock, server_settings
except ImportError:
    import backup_ops
    import bot_ops
    import mc_stats
    import operation_lock
    import server_settings


MC_DIR = Path("/root/minecraft")
OPERATION_LOCK = Path("/run/lock/bouloulou-operation.lock")
CONTAINER_NAME = "minecraft-server"
SCHEDULE_SCRIPT = "/root/bouloulou/scripts/backup_schedule.sh"
RCON_SCRIPT = "/root/bouloulou/scripts/rcon.sh"
BACKUP_SCRIPT = "/root/bouloulou/scripts/backup.sh"
SCHEDULES = {"daily": "1", "weekly": "2", "monthly": "3", "disabled": "4"}
BACKUP_NAME = re.compile(
    r"minecraft_[0-9]{4}-[0-9]{2}-[0-9]{2}_[0-9]{2}-[0-9]{2}(?:-[0-9]{2})?\Z"
)
RESTORE_TOKEN = re.compile(r"[A-Za-z0-9_-]{20,128}\Z")
BOT_TOKEN = re.compile(r"[0-9]+:[A-Za-z0-9_-]{1,200}\Z")
CHAT_ID = re.compile(r"-?[0-9]{1,24}\Z")
LANGUAGE_NAME = re.compile(r"[A-Za-z0-9_-]{1,32}\Z")
RULE_KINDS = ("names", "prefixes", "suffixes", "patterns")
POWER_COMMANDS = {
    "server.start": ("up", "-d"),
    "server.stop": ("down",),
    "server.restart": ("restart",),
}
MAX_LOG_OUTPUT_BYTES = 65536
MAX_LOG_RESPONSE_BYTES = 65536
PLAYER_NAME = re.compile(r"[A-Za-z0-9_]{3,16}\Z")
ONLINE_LIST = re.compile(
    r"There are (\d+) of a max of (\d+) players online(?:: (.*))?\Z"
)
PERCENT = re.compile(r"\d+(?:\.\d+)?%\Z")
MEMORY = re.compile(r"[\d.]+[A-Za-z]+ / [\d.]+[A-Za-z]+\Z")
LOG_TIMESTAMP = re.compile(r"(\d{4}-\d\d-\d\dT\d\d:\d\d:\d\d)\.(\d{9})Z\Z")
OPERATION_CANCEL = contextvars.ContextVar("operation_cancel", default=None)


class OperationCancelled(Exception):
    pass


def _check_cancelled():
    cancel = OPERATION_CANCEL.get()
    if cancel is not None and cancel.is_set():
        raise OperationCancelled()


def _error(code, message):
    return {"ok": False, "error": {"code": code, "message": message}}


def _execute(argv, timeout=15):
    cancel = OPERATION_CANCEL.get()
    if cancel is None:
        return subprocess.run(argv, capture_output=True, text=True, timeout=timeout)
    _check_cancelled()
    process = subprocess.Popen(argv, stdout=subprocess.PIPE, stderr=subprocess.PIPE,
                               text=True)
    deadline = time.monotonic() + timeout
    try:
        while True:
            _check_cancelled()
            remaining = deadline - time.monotonic()
            if remaining <= 0:
                raise subprocess.TimeoutExpired(argv, timeout)
            try:
                stdout, stderr = process.communicate(timeout=min(0.1, remaining))
                return subprocess.CompletedProcess(argv, process.returncode, stdout, stderr)
            except subprocess.TimeoutExpired:
                continue
    finally:
        if process.poll() is None:
            try:
                process.kill()
            except ProcessLookupError:
                pass
            process.communicate()


def _capture_logs(argv, timeout=15):
    _check_cancelled()
    process = subprocess.Popen(argv, stdout=subprocess.PIPE, stderr=subprocess.STDOUT)
    selector = selectors.DefaultSelector()
    captured = bytearray()
    deadline = time.monotonic() + timeout
    try:
        selector.register(process.stdout, selectors.EVENT_READ)
        while selector.get_map():
            _check_cancelled()
            remaining = deadline - time.monotonic()
            if remaining <= 0:
                raise subprocess.TimeoutExpired(argv, timeout)
            interval = min(remaining, 0.1) if OPERATION_CANCEL.get() is not None else remaining
            for key, _ in selector.select(interval):
                chunk = os.read(key.fileobj.fileno(),
                                min(16384, MAX_LOG_OUTPUT_BYTES - len(captured) + 1))
                if not chunk:
                    selector.unregister(key.fileobj)
                else:
                    captured.extend(chunk)
                    if len(captured) > MAX_LOG_OUTPUT_BYTES:
                        raise OverflowError("Minecraft log output exceeds the size limit.")
        _check_cancelled()
        remaining = deadline - time.monotonic()
        if remaining <= 0:
            raise subprocess.TimeoutExpired(argv, timeout)
        return subprocess.CompletedProcess(
            argv, process.wait(timeout=remaining),
            captured.decode("utf-8", errors="replace"), "",
        )
    finally:
        selector.close()
        if process.poll() is None:
            try:
                process.kill()
            except ProcessLookupError:
                pass
            process.wait()
        process.stdout.close()


def _running():
    output = _execute(["docker", "ps", "--format", "{{.Names}}"])
    if output.returncode:
        raise RuntimeError("Docker is unavailable.")
    return CONTAINER_NAME in output.stdout.splitlines()


def _power(action, compose):
    before = _running()
    if action == "server.start" and before:
        return _error("unavailable", "Minecraft server is already running.")
    if action != "server.start" and not before:
        return _error("unavailable", "Minecraft server is not running.")
    output = _execute(
        ["docker", "compose", "-f", str(compose), *POWER_COMMANDS[action]],
        timeout=120,
    )
    if output.returncode:
        return _error("operation_failed", "Minecraft power action failed.")
    after = _running()
    if after != (action != "server.stop"):
        return _error("operation_failed", "Minecraft did not reach the expected state.")
    return {"ok": True, "result": {"running": after}}


def _rcon(command):
    if not _running():
        return _error("unavailable", "Minecraft server is not running.")
    output = _capture_logs(
        ["/bin/bash", RCON_SCRIPT, command], timeout=15,
    )
    if output.returncode:
        return _error("operation_failed", "Minecraft command failed.")
    return {"ok": True, "result": {"output": output.stdout.rstrip("\r\n")}}


def _online_players():
    response = _rcon("list")
    if not response["ok"]:
        return response
    match = ONLINE_LIST.fullmatch(response["result"]["output"].strip())
    if match is None:
        return _error("unavailable", "Could not read the online player list.")
    names = match[3].split(", ") if match[3] else []
    if len(names) != int(match[1]) or any(
            PLAYER_NAME.fullmatch(name) is None for name in names):
        return _error("unavailable", "Could not read the online player list.")
    return {"ok": True, "result": {
        "online": int(match[1]), "max": int(match[2]), "names": names,
    }}


def _utcnow():
    return datetime.datetime.now(datetime.timezone.utc)


def _metrics():
    if not _running():
        return _error("unavailable", "Minecraft server is not running.")
    stats = _capture_logs(
        ["docker", "stats", "--no-stream", "--format", "json", CONTAINER_NAME],
        timeout=15,
    )
    if stats.returncode or len(stats.stdout) > 4096:
        return _error("unavailable", "Container resource readings are unavailable.")
    try:
        values = json.loads(stats.stdout)
        cpu, memory, memory_percent = (
            values["CPUPerc"], values["MemUsage"], values["MemPerc"],
        )
        if (not all(isinstance(value, str) for value in (cpu, memory, memory_percent))
                or not PERCENT.fullmatch(cpu) or not PERCENT.fullmatch(memory_percent)
                or not MEMORY.fullmatch(memory)):
            raise ValueError("Invalid Docker stats")
        started = _capture_logs(
            ["docker", "inspect", "--format", "{{.State.StartedAt}}", CONTAINER_NAME],
            timeout=10,
        )
        if started.returncode or len(started.stdout) > 100:
            raise ValueError("Missing container start time")
        timestamp = datetime.datetime.fromisoformat(started.stdout.strip().replace("Z", "+00:00"))
        if timestamp.tzinfo is None:
            raise ValueError("Missing start time zone")
        elapsed = int((_utcnow() - timestamp).total_seconds())
        if elapsed < 0:
            raise ValueError("Future start time")
        disk = shutil.disk_usage(MC_DIR)
    except (ValueError, TypeError, KeyError, OSError):
        return _error("unavailable", "Container resource readings are unavailable.")
    return {"ok": True, "result": {
        "cpu_percent": cpu, "memory_usage": memory,
        "memory_percent": memory_percent,
        "host_disk_used_bytes": disk.used, "host_disk_total_bytes": disk.total,
        "uptime_seconds": elapsed,
    }}


def _stream_logs(since, skip=0):
    if not _running():
        return _error("unavailable", "Minecraft server is not running.")
    since = int(since)
    lookback = since - 1 if skip and since else since
    timestamp = f"{lookback // 1000000000}.{lookback % 1000000000:09d}"
    output = _capture_logs(
        ["docker", "logs", "--timestamps", "--since", timestamp,
         "--tail", "100", CONTAINER_NAME], timeout=15,
    )
    if output.returncode:
        return _error("unavailable", "Minecraft log stream is unavailable.")
    lines = []
    cursor = since
    offset = skip
    seen = 0
    for line in output.stdout.splitlines():
        stamp, separator, text = line.partition(" ")
        match = LOG_TIMESTAMP.fullmatch(stamp)
        if not separator or match is None:
            return _error("unavailable", "Minecraft log timestamps are unavailable.")
        try:
            seconds = int(datetime.datetime.fromisoformat(
                match[1] + "+00:00").timestamp())
        except ValueError:
            return _error("unavailable", "Minecraft log timestamps are unavailable.")
        position = seconds * 1000000000 + int(match[2])
        if position < since:
            continue
        if position == since:
            seen += 1
            if seen <= skip or not skip:
                continue
        if position > cursor:
            offset = 0
            cursor = position
        if position >= cursor:
            lines.append(text)
            offset += 1
            if offset > 100:
                return _error("unavailable", "Too many logs share one timestamp.")
    return {"ok": True, "result": {"cursor": str(cursor), "offset": offset, "lines": lines}}


def _player_stats():
    data_dir = MC_DIR / "data"
    stats_dir, player_dir, _ = mc_stats.discover_world_paths(data_dir)
    if stats_dir is None:
        return _error("unavailable", "No player statistics directory is available.")
    try:
        paths = list(stats_dir.iterdir())
        if len(paths) > 500 or any(
                path.stat().st_size > 1024 * 1024 for path in paths if path.suffix == ".json"):
            return _error("unavailable", "Player statistics exceed the size limit.")
    except OSError:
        return _error("unavailable", "Player statistics could not be read.")
    data = mc_stats.load_player_stats(
        stats_dir, data_dir / "usercache.json", MC_DIR, player_dir,
    )
    players = [{"name": name, "status": values["_status"], **{
        metric: values[metric] for metric in mc_stats.METRICS
    }} for name, values in sorted(data.items(), key=lambda pair: pair[0].lower())]
    result = {"ok": True, "result": {"players": players}}
    if len(json.dumps(result).encode("utf-8")) > MAX_LOG_RESPONSE_BYTES:
        return _error("unavailable", "Player statistics exceed the size limit.")
    return result


def run(action: str, args: dict) -> dict:
    if not isinstance(action, str) or not isinstance(args, dict):
        return _error("bad_request", "Invalid action or arguments.")
    if action == "server.logs_recent":
        if set(args) - {"lines"}:
            return _error("bad_request", "Unexpected log arguments.")
        lines = args.get("lines", 100)
        if type(lines) is not int or not 1 <= lines <= 100:
            return _error("bad_request", "Log lines must be an integer from 1 to 100.")
    elif action == "server.logs_stream":
        since = args.get("since")
        skip = args.get("skip", 0)
        if (set(args) - {"since", "skip"} or not isinstance(since, str) or
                re.fullmatch(r"[0-9]{1,19}", since) is None or
                type(skip) is not int or not 0 <= skip <= 100):
            return _error("bad_request", "Invalid log cursor.")
    elif action == "console.execute_rcon":
        command = args.get("command")
        if (set(args) != {"command"} or not isinstance(command, str) or
                not command or command != command.strip() or
                len(command.encode("utf-8")) > 512 or
                not command.isprintable()):
            return _error("bad_request", "Invalid Minecraft command.")
    elif action in ("players.whitelist", "players.kick", "players.ban"):
        name = args.get("name")
        fields = {"name", "operation"} if action == "players.whitelist" else {"name"}
        if (set(args) != fields or not isinstance(name, str) or
                PLAYER_NAME.fullmatch(name) is None or
                (action == "players.whitelist" and
                 args["operation"] not in ("add", "remove"))):
            return _error("bad_request", "Invalid player action.")
    elif action == "backup.schedule_set":
        if (set(args) != {"schedule"} or not isinstance(args["schedule"], str) or
                args["schedule"] not in SCHEDULES):
            return _error("bad_request", "Invalid backup schedule.")
    elif action == "bot.configure_existing":
        allowed = {"token", "chat_id", "group_chat_id", "language", "confirm_token"}
        if set(args) - allowed:
            return _error("bad_request", "Unexpected bot settings.")
        if not any(key in args for key in ("token", "chat_id", "group_chat_id", "language")):
            return _error("bad_request", "No bot settings were selected.")
        if "confirm_token" in args and type(args["confirm_token"]) is not bool:
            return _error("bad_request", "Invalid confirmation value.")
        if "token" in args:
            token = args["token"]
            if (not isinstance(token, str) or len(token) > 256 or
                    BOT_TOKEN.fullmatch(token) is None):
                return _error("bad_request", "Invalid bot token.")
            if args.get("confirm_token") is not True:
                return _error("confirmation_required", "Confirm the token replacement first.")
        if "chat_id" in args and (not isinstance(args["chat_id"], str) or
                                  CHAT_ID.fullmatch(args["chat_id"]) is None):
            return _error("bad_request", "Invalid chat ID.")
        if "group_chat_id" in args and (
                not isinstance(args["group_chat_id"], str) or
                (args["group_chat_id"] != "" and
                 CHAT_ID.fullmatch(args["group_chat_id"]) is None)):
            return _error("bad_request", "Invalid group chat ID.")
        if "language" in args and (
                not isinstance(args["language"], str) or
                LANGUAGE_NAME.fullmatch(args["language"]) is None):
            return _error("bad_request", "Invalid language selection.")
    elif action == "backup_permissions.set":
        if set(args) - {"mode", "players"} or not isinstance(args.get("mode"), str) or (
                args["mode"] not in ("players", "everyone", "none")):
            return _error("bad_request", "Invalid backup permission mode.")
        if args["mode"] == "players" and not isinstance(args.get("players"), list):
            return _error("bad_request", "Invalid backup player list.")
        if "players" in args:
            players = args["players"]
            if (not isinstance(players, list) or len(players) > 128 or any(
                    not isinstance(name, str) or len(name) > 32 or
                    re.fullmatch(r"[^\s,\"'\\]{1,32}", name) is None
                    for name in players)):
                return _error("bad_request", "Invalid backup player list.")
    elif action in ("fake_players.add", "fake_players.remove"):
        if (set(args) != {"kind", "value"} or
                not isinstance(args.get("kind"), str) or args["kind"] not in RULE_KINDS or
                not isinstance(args.get("value"), str) or
                not 1 <= len(args["value"].strip()) <= 256):
            return _error("bad_request", "Invalid fake-player rule.")
    elif action in ("bot.status", "bot.restart", "bot.settings_get_masked",
                    "backup_permissions.get", "fake_players.list",
                    "server.settings_get", "bouloulou.version",
                    "bouloulou.update_availability"):
        if args:
            return _error("bad_request", "This action takes no arguments.")
    elif action in ("server.settings_validate", "server.settings_apply"):
        if (set(args) != {"settings", "version"} or
                not isinstance(args["settings"], dict) or not args["settings"] or
                len(args["settings"]) > len(server_settings.SETTINGS) or
                not isinstance(args["version"], str) or
                len(args["version"]) > 128):
            return _error("bad_request", "Invalid server settings request.")
    elif action == "backup.create":
        if args:
            return _error("bad_request", "This action takes no arguments.")
    elif action in ("backup.restore_validate", "backup.delete"):
        backup_id = args.get("id")
        if (set(args) != {"id"} or not isinstance(backup_id, str) or
                BACKUP_NAME.fullmatch(backup_id) is None):
            return _error("bad_request", "Invalid backup selection.")
    elif action == "backup.restore":
        backup_id, token = args.get("id"), args.get("token")
        if (set(args) != {"id", "token"} or not isinstance(backup_id, str) or
                BACKUP_NAME.fullmatch(backup_id) is None or
                not isinstance(token, str) or RESTORE_TOKEN.fullmatch(token) is None):
            return _error("bad_request", "Invalid restore confirmation.")
    elif action in ("backup.list", "backup.schedule_get", "players.online",
                    "players.stats", "server.metrics"):
        if args:
            return _error("bad_request", "This action takes no arguments.")
    elif action == "server.status" or action in POWER_COMMANDS:
        if args:
            return _error("bad_request", "This action takes no arguments.")
    else:
        return _error("bad_request", "Unknown action.")

    try:
        if action == "backup.list":
            return {"ok": True, "result": {"backups": backup_ops.list_backups()}}
        if action == "backup.create":
            before = {item["id"] for item in backup_ops.list_backups()}
            output = _execute(["/bin/bash", BACKUP_SCRIPT, "--now"], timeout=3600)
            created = [item["id"] for item in backup_ops.list_backups()
                       if item["id"] not in before]
            if created:
                result = {"created": created[0]}
                if output.returncode:
                    result["warning"] = (
                        "The local archive was created, but its Telegram notification failed."
                    )
                return {"ok": True, "result": result}
            return _error("operation_failed", "Backup failed; no local archive was created.")
        if action in ("backup.restore_validate", "backup.restore", "backup.delete"):
            try:
                if action == "backup.restore_validate":
                    token = backup_ops.validate_restore(args["id"])
                    return {"ok": True, "result": {"id": args["id"], "token": token}}
                if action == "backup.restore":
                    archive = backup_ops.consume_restore(args["id"], args["token"])
                    output = _execute(
                        ["/bin/bash", backup_ops.RESTORE_SCRIPT, "--confirmed",
                         str(archive.parent)], timeout=3600)
                    if output.returncode:
                        return _error("operation_failed",
                                      "Restore failed; check the server state.")
                    return {"ok": True, "result": {"restored": args["id"]}}
                backup_ops.delete_backup(args["id"])
                return {"ok": True, "result": {"deleted": args["id"]}}
            except ValueError as exc:
                code = "busy" if "in progress" in str(exc) else "bad_request"
                return _error(code, str(exc))
        if action.startswith("bot.") or action.startswith("backup_permissions.") or action.startswith("fake_players."):
            try:
                if action == "bot.status":
                    return {"ok": True, "result": bot_ops.status()}
                if action == "bot.restart":
                    return {"ok": True, "result": bot_ops.restart()}
                if action == "bot.settings_get_masked":
                    return {"ok": True, "result": bot_ops.settings_get_masked()}
                if action == "bot.configure_existing":
                    result = bot_ops.configure_existing(
                        token=args.get("token"), chat_id=args.get("chat_id"),
                        group_chat_id=args.get("group_chat_id"),
                        language=args.get("language"), confirm_token=args.get("confirm_token"))
                    return {"ok": True, "result": result}
                if action == "backup_permissions.get":
                    return {"ok": True, "result": bot_ops.backup_permissions_get()}
                if action == "backup_permissions.set":
                    return {"ok": True, "result": bot_ops.backup_permissions_set(
                        args["mode"], args.get("players"))}
                if action == "fake_players.list":
                    return {"ok": True, "result": bot_ops.fake_players_list()}
                return {"ok": True, "result": bot_ops.fake_players_edit(
                    "add" if action.endswith(".add") else "remove",
                    args["kind"], args["value"])}
            except bot_ops.BotError as exc:
                return _error(exc.code, exc.message)
        if action.startswith(("server.settings_", "bouloulou.")):
            try:
                if action == "server.settings_get":
                    return {"ok": True, "result": server_settings.settings_get()}
                if action == "server.settings_validate":
                    return {"ok": True, "result": server_settings.settings_validate(
                        args["settings"], args["version"])}
                if action == "server.settings_apply":
                    return {"ok": True, "result": server_settings.settings_apply(
                        args["settings"], args["version"])}
                if action == "bouloulou.version":
                    return {"ok": True, "result": {"version": server_settings.installed_version()}}
                return {"ok": True, "result": server_settings.update_availability()}
            except server_settings.SettingsError as exc:
                return _error(exc.code, exc.message)
        if action in ("backup.schedule_get", "backup.schedule_set"):
            if action == "backup.schedule_get":
                output = _execute(["/bin/bash", SCHEDULE_SCRIPT, "show"])
                if output.returncode:
                    return _error("unavailable", "Could not read backup schedule.")
                labels = {
                    "Current schedule: Daily at 07:00": "daily",
                    "Current schedule: Weekly on Sunday at 07:00": "weekly",
                    "Current schedule: Monthly on day 1 at 07:00": "monthly",
                    "Current schedule: Disabled": "disabled",
                }
                schedule = labels.get(output.stdout.strip(), "custom")
            else:
                schedule = args["schedule"]
                output = _execute(["/bin/bash", SCHEDULE_SCRIPT, "set",
                                   SCHEDULES[schedule]])
                if output.returncode:
                    return _error("operation_failed", "Could not update backup schedule.")
            return {"ok": True, "result": {"schedule": schedule}}
    except OperationCancelled:
        return _error("cancelled", "Request was cancelled.")
    except subprocess.TimeoutExpired:
        return _error("timeout", "Backup operation timed out.")
    except OSError:
        return _error("unavailable", "Backup service is unavailable.")

    compose = MC_DIR / "docker-compose.yml"
    if not compose.is_file():
        if action == "server.status":
            return {"ok": True, "result": {"installed": False, "running": False}}
        return _error("not_installed", "Minecraft server is not installed.")

    try:
        if action == "server.status":
            return {"ok": True, "result": {"installed": True, "running": _running()}}
        if action == "server.logs_recent":
            output = _capture_logs(["docker", "logs", "--tail", str(lines), CONTAINER_NAME])
            if output.returncode:
                return _error("operation_failed", "Could not read Minecraft logs.")
            response = {"ok": True, "result": {
                "lines": (output.stdout + output.stderr).splitlines()[-lines:]
            }}
            if len(json.dumps(response).encode("utf-8")) > MAX_LOG_RESPONSE_BYTES:
                return _error("operation_failed", "Minecraft logs exceed the size limit.")
            return response
        if action == "server.logs_stream":
            return _stream_logs(since, skip)
        if action == "console.execute_rcon":
            return _rcon(command)
        if action == "players.online":
            return _online_players()
        if action == "server.metrics":
            return _metrics()
        if action == "players.stats":
            return _player_stats()
        if action in ("players.whitelist", "players.kick", "players.ban"):
            command = (f"whitelist {args['operation']} {name}" if action == "players.whitelist"
                       else f"{action.removeprefix('players.')} {name}")
            return _rcon(command)

        with operation_lock.acquire(OPERATION_LOCK) as fd:
            if fd is None:
                return _error("busy", "Another server operation is in progress.")
            return _power(action, compose)
    except FileNotFoundError:
        return _error("unavailable", "Docker is not installed.")
    except OperationCancelled:
        return _error("cancelled", "Request was cancelled.")
    except subprocess.TimeoutExpired:
        return _error("timeout", "Docker operation timed out.")
    except OverflowError:
        return _error("operation_failed", "Minecraft logs exceed the size limit.")
    except UnicodeError:
        return _error("operation_failed", "Minecraft output could not be decoded.")
    except OSError:
        return _error("unavailable", "Docker could not be reached.")
    except RuntimeError:
        return _error("unavailable", "Docker is unavailable.")


def main(argv=None):
    argv = sys.argv[1:] if argv is None else argv
    if len(argv) == 1:
        result = run(argv[0], {})
    elif len(argv) == 2 and argv[0] == "server.logs_recent":
        try:
            lines = int(argv[1])
        except ValueError:
            result = _error("bad_request", "Invalid log count.")
        else:
            result = run(argv[0], {"lines": lines})
    else:
        result = _error("bad_request", "Expected ACTION [log count].")
    print(json.dumps(result))
    return 0 if result["ok"] else 1


if __name__ == "__main__":
    sys.exit(main())
