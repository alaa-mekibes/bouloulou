#!/usr/bin/env python3
"""Read and atomically update Bouloulou's Telegram environment file."""
import getpass
import json
import os
import re
import sys
import tempfile
from pathlib import Path


def load_env(path, keys=None):
    try:
        lines = Path(path).read_text(encoding="utf-8").splitlines()
    except FileNotFoundError:
        return {}
    values = {}
    for line in lines:
        line = line.strip()
        if not line or line.startswith("#") or "=" not in line:
            continue
        key, value = line.split("=", 1)
        key = key.strip()
        if keys is not None and key not in keys:
            continue
        value = value.strip()
        if value.startswith('"') and value.endswith('"'):
            value = json.loads(value)
        elif value.startswith("'") and value.endswith("'"):
            value = value[1:-1]
        values[key] = value
    return values


def backup_credentials(path):
    values = load_env(path, {"BOT_TOKEN", "CHAT_ID"})
    token = values.get("BOT_TOKEN", "")
    chat_id = values.get("CHAT_ID", "")
    if not re.fullmatch(r"[0-9]+:[A-Za-z0-9_-]+", token):
        raise ValueError("Missing or invalid BOT_TOKEN")
    if not re.fullmatch(r"-?[0-9]+", chat_id):
        raise ValueError("Missing or invalid CHAT_ID")
    return token, chat_id


def configure(path, token=None, chat_id=None, group_chat_id=None):
    values = load_env(path)
    updates = {"BOT_TOKEN": token, "CHAT_ID": chat_id, "GROUP_CHAT_ID": group_chat_id}
    for key, value in updates.items():
        if value is not None:
            if not isinstance(value, str) or "\n" in value or "\r" in value or '"' in value or "'" in value:
                raise ValueError(f"Invalid {key}")
            if key == "GROUP_CHAT_ID" and value == "":
                values.pop(key, None)
            else:
                values[key] = value
    if not re.fullmatch(r"[0-9]+:[A-Za-z0-9_-]+", values.get("BOT_TOKEN", "")):
        raise ValueError("Invalid BOT_TOKEN")
    for key in ("CHAT_ID", "GROUP_CHAT_ID"):
        if key in values and not re.fullmatch(r"-?[0-9]+", values[key]):
            raise ValueError(f"Invalid {key}")
    if not values.get("CHAT_ID"):
        raise ValueError("Missing CHAT_ID")

    for key, value in values.items():
        if (not re.fullmatch(r"[A-Z_][A-Z0-9_]*", key) or
                not isinstance(value, str) or
                not re.fullmatch(r"[A-Za-z0-9_.,:/@+-]*", value)):
            raise ValueError("Unsafe environment entry")

    destination = Path(path)
    temporary = None
    try:
        fd, temporary = tempfile.mkstemp(prefix=".telegram.env.", dir=destination.parent)
        os.fchmod(fd, 0o600)
        with os.fdopen(fd, "w", encoding="utf-8") as output:
            for key, value in values.items():
                output.write(f"{key}={json.dumps(value)}\n")
        os.replace(temporary, destination)
    finally:
        if temporary and os.path.exists(temporary):
            os.unlink(temporary)
    return values


def configure_backup_policy(path, choice, names=""):
    """Atomically save who may run !backup in game.

    Legacy files without 'configured' are treated as allow-all for compatibility;
    setup always writes an explicit policy so new installs never allow everyone by default.
    """
    if choice not in ("players", "everyone", "none"):
        raise ValueError("Invalid backup policy")
    if choice == "everyone":
        data = {"backup_players": [], "configured": True, "allow_all": True}
    else:
        players = []
        if choice == "players":
            for entry in (names or "").split(","):
                player = entry.strip()
                if not player:
                    continue
                if not re.fullmatch(r"[^\s,\"'\\]{1,32}", player):
                    raise ValueError("Invalid Minecraft username")
                if player not in players:
                    players.append(player)
        data = {"backup_players": players, "configured": True, "allow_all": False}

    destination = Path(path)
    temporary = None
    try:
        fd, temporary = tempfile.mkstemp(prefix=".backup_players.", dir=destination.parent)
        os.fchmod(fd, 0o600)
        with os.fdopen(fd, "w", encoding="utf-8") as output:
            json.dump(data, output, indent=2)
            output.write("\n")
        os.replace(temporary, destination)
    finally:
        if temporary and os.path.exists(temporary):
            os.unlink(temporary)
    return data


def main(argv=None):
    args = sys.argv[1:] if argv is None else argv
    if len(args) >= 2 and args[0] == "backup-policy":
        if len(args) not in (3, 4):
            print("Usage: bot_config.py backup-policy POLICY_PATH players|everyone|none [NAMES]", file=sys.stderr)
            return 2
        try:
            configure_backup_policy(args[1], args[2], args[3] if len(args) == 4 else "")
        except (OSError, ValueError) as error:
            print(f"Backup policy not changed: {error}", file=sys.stderr)
            return 1
        return 0
    if len(args) != 2 or args[0] not in ("show-group", "set-group", "configure", "backup-credentials"):
        print("Usage: bot_config.py show-group|set-group|configure|backup-credentials ENV_PATH", file=sys.stderr)
        return 2
    operation, path = args
    try:
        if operation == "backup-credentials":
            token, chat_id = backup_credentials(path)
            print(f"{token}\n{chat_id}")
        elif operation == "show-group":
            print(load_env(path).get("GROUP_CHAT_ID") or "(none)")
        elif operation == "set-group":
            group = input("Group chat ID (blank keeps current, '-' clears): ").strip()
            configure(path, group_chat_id=("" if group == "-" else group or None))
            print("Group chat configuration saved.")
        else:
            token = getpass.getpass("Telegram bot token (blank keeps current): ").strip()
            chat = input(
                "Telegram chat ID for bot messages/backups (channel/group, '-' to clear group; blank keeps current): "
            ).strip()
            group = None
            if chat == "-":
                chat = None
                group = ""
            elif chat:
                group = chat
            configure(path, token=token or None, chat_id=chat or None,
                      group_chat_id=group)
            print("Telegram configuration saved.")
    except (OSError, ValueError, EOFError) as error:
        print(f"Telegram configuration not changed: {error}", file=sys.stderr)
        return 1
    return 0


if __name__ == "__main__":
    raise SystemExit(main())
