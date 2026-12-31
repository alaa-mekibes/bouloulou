"""Restricted local protocol for the unprivileged dashboard."""

from concurrent.futures import ThreadPoolExecutor
import grp
import json
import os
from pathlib import Path
import pwd
import re
import select
import socket
import stat
import struct
import threading
import time

try:
    from . import server_ops
except ImportError:
    import server_ops


SOCKET_PATH = Path("/run/bouloulou-dashboard/broker.sock")
SERVICE_USER = "bouloulou-dashboard"
MAX_REQUEST = 16 * 1024
MAX_RESPONSE = 128 * 1024
READ_TIMEOUT = 5
WRITE_TIMEOUT = 5
ALLOWED = frozenset(("server.status", "server.start", "server.stop",
                      "server.restart", "server.logs_recent"))
V2_ONLY = frozenset(("server.metrics", "server.logs_stream", "console.execute_rcon", "players.online", "players.stats", "players.whitelist",
                      "players.kick", "players.ban"))
V3_ONLY = frozenset(("backup.create", "backup.list", "backup.schedule_get",
                     "backup.schedule_set", "backup.restore_validate",
                     "backup.restore", "backup.delete"))
V5_ONLY = frozenset(("server.settings_get", "server.settings_validate",
                     "server.settings_apply", "bouloulou.version",
                     "bouloulou.update_availability"))
SCHEDULES = frozenset(("daily", "weekly", "monthly", "disabled"))
PLAYER_NAME = re.compile(r"[A-Za-z0-9_]{3,16}\Z")
BACKUP_NAME = re.compile(
    r"minecraft_[0-9]{4}-[0-9]{2}-[0-9]{2}_[0-9]{2}-[0-9]{2}(?:-[0-9]{2})?\Z"
)
RESTORE_TOKEN = re.compile(r"[A-Za-z0-9_-]{20,128}\Z")
V4_ONLY = frozenset(("bot.status", "bot.restart", "bot.settings_get_masked",
                     "bot.configure_existing", "backup_permissions.get",
                     "backup_permissions.set", "fake_players.list",
                     "fake_players.add", "fake_players.remove"))
BOT_TOKEN = re.compile(r"[0-9]+:[A-Za-z0-9_-]{1,200}\Z")
CHAT_ID = re.compile(r"-?[0-9]{1,24}\Z")
LANGUAGE_NAME = re.compile(r"[A-Za-z0-9_-]{1,32}\Z")
RULE_KINDS = frozenset(("names", "prefixes", "suffixes", "patterns"))
CANCEL_ON_DISCONNECT = frozenset((
    "server.status", "server.logs_recent", "server.logs_stream", "server.metrics",
    "players.online", "players.stats", "console.execute_rcon",
))


class _PeerClosed:
    def __init__(self, conn):
        self.conn = conn
        self.closed = False

    def is_set(self):
        if self.closed:
            return True
        try:
            readable, _, _ = select.select([self.conn], [], [], 0)
            if not readable:
                return False
            self.conn.recv(1, socket.MSG_PEEK | socket.MSG_DONTWAIT)
        except (BlockingIOError, InterruptedError):
            return False
        except OSError:
            pass
        self.closed = True
        return True


def _error(code, message):
    return {"version": 1, "ok": False, "error": {"code": code, "message": message}}


def dashboard_uid():
    return pwd.getpwnam(SERVICE_USER).pw_uid


def _decode(data):
    """Parse one request. Return (value, error); exactly one is None."""
    if len(data) > MAX_REQUEST:
        return None, _error("bad_request", "Request exceeds size limit.")
    try:
        def unique_pairs(pairs):
            result = {}
            for key, value in pairs:
                if key in result:
                    raise ValueError("Duplicate JSON key")
                result[key] = value
            return result

        request = json.loads(data.decode("utf-8"), object_pairs_hook=unique_pairs)
    except (UnicodeError, ValueError):
        return None, _error("bad_request", "Invalid JSON request.")
    return request, None


def decode_request(data):
    request, error = _decode(data)
    return request if error is None else error


def dispatch(request: dict, peer_uid: int) -> dict:
    try:
        authorized = peer_uid == dashboard_uid()
    except KeyError:
        authorized = False
    if not authorized:
        return _error("unauthorized_peer", "Dashboard identity required.")
    if not isinstance(request, dict) or set(request) != {"version", "action", "args"}:
        return _error("bad_request", "Invalid request fields.")
    if type(request["version"]) is not int or request["version"] not in (1, 2, 3, 4, 5):
        return _error("incompatible_version", "Unsupported broker protocol version.")
    action, args = request["action"], request["args"]
    if not isinstance(action, str) or not isinstance(args, dict):
        return _error("bad_request", "Invalid action or arguments.")
    if action in V2_ONLY and request["version"] == 1:
        return _error("incompatible_version", "Action requires broker protocol version 2.")
    if action in V3_ONLY and request["version"] != 3:
        return _error("incompatible_version", "Action requires broker protocol version 3.")
    if action in V4_ONLY and request["version"] != 4:
        return _error("incompatible_version", "Action requires broker protocol version 4.")
    if action in V5_ONLY and request["version"] != 5:
        return _error("incompatible_version", "Action requires broker protocol version 5.")
    if (action not in ALLOWED and action not in V2_ONLY and
            action not in V3_ONLY and action not in V4_ONLY and action not in V5_ONLY):
        return _error("bad_request", "Invalid action or arguments.")
    if action == "server.logs_recent":
        if set(args) - {"lines"} or ("lines" in args and (
                type(args["lines"]) is not int or not 1 <= args["lines"] <= 100)):
            return _error("bad_request", "Invalid log count.")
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
                len(command.encode("utf-8")) > 512 or not command.isprintable()):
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
        if set(args) != {"schedule"} or not isinstance(args["schedule"], str) or args["schedule"] not in SCHEDULES:
            return _error("bad_request", "Invalid backup schedule.")
    elif action in ("backup.restore_validate", "backup.delete"):
        if (set(args) != {"id"} or not isinstance(args["id"], str) or
                BACKUP_NAME.fullmatch(args["id"]) is None):
            return _error("bad_request", "Invalid backup selection.")
    elif action == "backup.restore":
        if (set(args) != {"id", "token"} or not isinstance(args["id"], str) or
                BACKUP_NAME.fullmatch(args["id"]) is None or
                not isinstance(args["token"], str) or
                RESTORE_TOKEN.fullmatch(args["token"]) is None):
            return _error("bad_request", "Invalid restore confirmation.")
    elif action == "backup.create":
        if args:
            return _error("bad_request", "Unexpected arguments.")
    elif action == "bot.configure_existing":
        allowed = {"token", "chat_id", "group_chat_id", "language", "confirm_token"}
        if set(args) - allowed or not any(
                key in args for key in ("token", "chat_id", "group_chat_id", "language")):
            return _error("bad_request", "Invalid bot settings.")
        if "confirm_token" in args and type(args["confirm_token"]) is not bool:
            return _error("bad_request", "Invalid confirmation value.")
        if "token" in args:
            if (not isinstance(args["token"], str) or len(args["token"]) > 256 or
                    BOT_TOKEN.fullmatch(args["token"]) is None):
                return _error("bad_request", "Invalid bot token.")
            if args.get("confirm_token") is not True:
                return _error("confirmation_required", "Confirm token replacement.")
        if "chat_id" in args and (
                not isinstance(args["chat_id"], str) or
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
            return _error("bad_request", "Invalid language.")
    elif action == "backup_permissions.set":
        if (set(args) - {"mode", "players"} or not isinstance(args.get("mode"), str) or
                args["mode"] not in ("players", "everyone", "none")):
            return _error("bad_request", "Invalid backup permission mode.")
        if "players" in args:
            players = args["players"]
            if (not isinstance(players, list) or len(players) > 128 or any(
                    not isinstance(name, str) or len(name) > 32 or
                    re.fullmatch(r"[^\s,\"'\\]{1,32}", name) is None
                    for name in players)):
                return _error("bad_request", "Invalid backup player list.")
        if args["mode"] == "players" and not isinstance(args.get("players"), list):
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
            return _error("bad_request", "Unexpected arguments.")
    elif action in ("server.settings_validate", "server.settings_apply"):
        if (set(args) != {"settings", "version"} or
                not isinstance(args["settings"], dict) or not args["settings"] or
                len(args["settings"]) > 11 or
                not isinstance(args["version"], str) or len(args["version"]) > 128):
            return _error("bad_request", "Invalid server settings request.")
    elif args:
        return _error("bad_request", "Unexpected arguments.")
    outcome = server_ops.run(action, args)
    if outcome.get("ok") is True:
        return {"version": request["version"], "ok": True, "result": outcome["result"]}
    return {"version": request["version"], "ok": False, "error": outcome["error"]}


def _reply(conn, response):
    payload = json.dumps(response, ensure_ascii=False).encode("utf-8") + b"\n"
    if len(payload) > MAX_RESPONSE:
        payload = json.dumps(_error("operation_failed", "Response exceeds size limit.")).encode() + b"\n"
    conn.settimeout(WRITE_TIMEOUT)
    conn.sendall(payload)


def _handle(conn):
    uid = struct.unpack("3i", conn.getsockopt(socket.SOL_SOCKET, socket.SO_PEERCRED, 12))[1]
    try:
        if uid != dashboard_uid():
            _reply(conn, _error("unauthorized_peer", "Dashboard identity required."))
            return
        deadline = time.monotonic() + READ_TIMEOUT
        chunks = bytearray()
        timed_out = False
        while len(chunks) <= MAX_REQUEST:
            remaining = deadline - time.monotonic()
            if remaining <= 0:
                timed_out = True
                break
            conn.settimeout(remaining)
            part = conn.recv(min(4096, MAX_REQUEST + 1 - len(chunks)))
            if not part:
                break
            chunks.extend(part)
            if b"\n" in part:
                break
        if timed_out:
            response = _error("timeout", "Broker request timed out.")
        elif len(chunks) > MAX_REQUEST:
            response = _error("bad_request", "Request exceeds size limit.")
        elif b"\n" in chunks and chunks.index(b"\n") != len(chunks) - 1:
            response = _error("bad_request", "Only one request is allowed.")
        else:
            request, error = _decode(bytes(chunks).removesuffix(b"\n"))
            if error is not None:
                response = error
            elif (isinstance(request, dict) and
                  request.get("action") in CANCEL_ON_DISCONNECT):
                token = server_ops.OPERATION_CANCEL.set(_PeerClosed(conn))
                try:
                    response = dispatch(request, uid)
                finally:
                    server_ops.OPERATION_CANCEL.reset(token)
            else:
                response = dispatch(request, uid)
        _reply(conn, response)
    except (socket.timeout, TimeoutError):
        try:
            _reply(conn, _error("timeout", "Broker request timed out."))
        except OSError:
            pass
    except (OSError, KeyError):
        return


def serve(path=SOCKET_PATH, *, ready=None, stop=None):
    if os.geteuid() != 0:
        raise PermissionError("Broker must run as root.")
    path = Path(path)
    if path.exists() or path.is_symlink():
        raise FileExistsError(path)
    slots = threading.BoundedSemaphore(4)

    def handle_client(conn):
        try:
            with conn:
                _handle(conn)
        finally:
            slots.release()

    with socket.socket(socket.AF_UNIX) as listener, ThreadPoolExecutor(max_workers=4) as workers:
        listener.bind(str(path))
        try:
            os.chown(path, 0, grp.getgrnam(SERVICE_USER).gr_gid)
            os.chmod(path, 0o660)
            listener.listen(8)
            listener.settimeout(0.2 if stop is not None else 1)
            if ready is not None:
                ready.set()
            while stop is None or not stop.is_set():
                try:
                    conn, _ = listener.accept()
                except socket.timeout:
                    continue
                if not slots.acquire(blocking=False):
                    with conn:
                        try:
                            _reply(conn, _error("busy", "Broker is handling other requests."))
                        except OSError:
                            pass
                    continue
                try:
                    workers.submit(handle_client, conn)
                except BaseException:
                    slots.release()
                    conn.close()
                    raise
        finally:
            if path.exists() and stat.S_ISSOCK(path.lstat().st_mode):
                path.unlink()


if __name__ == "__main__":
    serve()
