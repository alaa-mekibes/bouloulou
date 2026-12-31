#!/usr/bin/env python3
"""Read and atomically update Bouloulou's Telegram configuration."""
import getpass
import json
import os
from pathlib import Path
import re
import sys
import tempfile


LANGUAGE_FILES = ("responses.json", "texts.json")
MAX_LANGUAGE_BYTES = 2 * 1024 * 1024
PLAYER_NAME = re.compile(r"[^\s,\"'\\]{1,32}\Z")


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
            output.flush()
            os.fsync(output.fileno())
        os.replace(temporary, destination)
    finally:
        if temporary and os.path.exists(temporary):
            os.unlink(temporary)
    return values


def _language_dir(base, name):
    if not isinstance(name, str) or re.fullmatch(r"[A-Za-z0-9_-]{1,32}", name) is None:
        raise ValueError("Invalid language selection")
    source = Path(base) / name
    if source.is_symlink() or not source.is_dir():
        raise ValueError("Invalid language selection")
    result = {}
    for filename in LANGUAGE_FILES:
        path = source / filename
        if path.is_symlink() or not path.is_file():
            raise ValueError("Language folder is incomplete")
        if path.stat().st_size > MAX_LANGUAGE_BYTES:
            raise ValueError("Language file is too large")
        try:
            text = path.read_text(encoding="utf-8")
            parsed = json.loads(text)
        except (OSError, UnicodeError, ValueError) as exc:
            raise ValueError("Invalid language file") from exc
        if not isinstance(parsed, dict):
            raise ValueError("Invalid language file")
        result[filename] = text
    return result


def list_languages(base):
    directory = Path(base)
    if directory.is_symlink() or not directory.is_dir():
        raise ValueError("Language directory is unavailable")
    names = []
    for entry in sorted(directory.iterdir(), key=lambda item: item.name):
        if entry.name.startswith(".") or entry.is_symlink() or not entry.is_dir():
            continue
        try:
            _language_dir(directory, entry.name)
        except ValueError:
            continue
        names.append(entry.name)
    if not names:
        raise ValueError("No valid language folders found")
    return names


def activate_language(project, base, language):
    chosen = _language_dir(base, language)
    destination = Path(project)
    if destination.is_symlink() or not destination.is_dir():
        raise ValueError("Project directory is unavailable")
    old = {}
    for filename in LANGUAGE_FILES:
        path = destination / filename
        if path.is_symlink():
            raise ValueError("Language runtime file is unsafe")
        try:
            old[filename] = path.read_bytes() if path.is_file() else None
        except OSError as exc:
            raise ValueError("Language runtime file is unavailable") from exc
    staged = {}
    try:
        for filename in LANGUAGE_FILES:
            fd, temporary = tempfile.mkstemp(prefix=f".{filename}.", dir=destination)
            staged[filename] = (fd, temporary)
            os.fchmod(fd, 0o644)
            with os.fdopen(fd, "w", encoding="utf-8") as output:
                output.write(chosen[filename])
                output.flush()
                os.fsync(output.fileno())
        replaced = []
        try:
            for filename in LANGUAGE_FILES:
                _, temporary = staged.pop(filename)
                os.replace(temporary, destination / filename)
                replaced.append(filename)
        except OSError:
            for filename in replaced:
                path = destination / filename
                previous = old[filename]
                if previous is None:
                    try:
                        path.unlink()
                    except OSError:
                        pass
                else:
                    try:
                        fd, restore = tempfile.mkstemp(prefix=f".{filename}.", dir=destination)
                        with os.fdopen(fd, "wb") as output:
                            output.write(previous)
                        os.replace(restore, path)
                    except OSError:
                        pass
            raise
    except OSError as exc:
        raise ValueError("Language files could not be saved") from exc
    finally:
        for _, temporary in staged.values():
            try:
                os.unlink(temporary)
            except OSError:
                pass
    return language


def current_language(project, base, unit=None):
    if unit:
        try:
            text = Path(unit).read_text(encoding="utf-8")
            match = re.search(
                r"^Description=Minecraft \+ Telegram bot \(([^()\r\n]+)\)$",
                text, re.MULTILINE,
            )
            if match:
                try:
                    _language_dir(base, match[1])
                    return match[1]
                except ValueError:
                    pass
        except OSError:
            pass
    try:
        runtime = {name: (Path(project) / name).read_text(encoding="utf-8")
                   for name in LANGUAGE_FILES}
        matches = []
        for name in list_languages(base):
            try:
                if _language_dir(base, name) == runtime:
                    matches.append(name)
            except ValueError:
                pass
        return matches[0] if len(matches) == 1 else ""
    except (OSError, UnicodeError, ValueError):
        return ""


def _write_private(destination, data, prefix):
    destination = Path(destination)
    temporary = None
    try:
        fd, temporary = tempfile.mkstemp(prefix=prefix, dir=destination.parent)
        os.fchmod(fd, 0o600)
        with os.fdopen(fd, "w", encoding="utf-8") as output:
            json.dump(data, output, indent=2)
            output.write("\n")
            output.flush()
            os.fsync(output.fileno())
        os.replace(temporary, destination)
    finally:
        if temporary and os.path.exists(temporary):
            os.unlink(temporary)


def _policy_data(path, updates):
    destination = Path(path)
    if destination.is_symlink():
        raise ValueError("Backup policy file is unsafe")
    try:
        data = json.loads(destination.read_text(encoding="utf-8"))
    except FileNotFoundError:
        data = {"backup_players": [], "configured": True, "allow_all": False}
    except (OSError, UnicodeError, ValueError) as exc:
        raise ValueError("Invalid backup policy file") from exc
    if not isinstance(data, dict):
        raise ValueError("Invalid backup policy file")
    data.update(updates)
    return data


def read_backup_policy(path):
    destination = Path(path)
    if destination.is_symlink():
        raise ValueError("Backup policy file is unsafe")
    try:
        raw = destination.read_text(encoding="utf-8")
    except FileNotFoundError:
        return {"players": [], "allow_all": False, "configured": True, "mode": "none"}
    except (OSError, UnicodeError) as exc:
        raise ValueError("Invalid backup policy file") from exc
    try:
        data = json.loads(raw)
    except (ValueError, UnicodeError) as exc:
        raise ValueError("Invalid backup policy file") from exc
    if not isinstance(data, dict):
        raise ValueError("Invalid backup policy file")
    players = data.get("backup_players", [])
    if not isinstance(players, list) or any(not isinstance(value, str) for value in players):
        raise ValueError("Invalid backup policy file")
    configured = bool(data.get("configured", False))
    allow_all = bool(data.get("allow_all", not configured))
    mode = "everyone" if allow_all else ("players" if players else "none")
    return {"players": list(players), "allow_all": allow_all,
            "configured": configured, "mode": mode}


def configure_backup_policy(path, choice, names=""):
    """Atomically save who may run !backup in game."""
    if choice not in ("players", "everyone", "none"):
        raise ValueError("Invalid backup policy")
    players = []
    if choice == "players":
        if isinstance(names, str):
            names = names.split(",")
        if not isinstance(names, list) or len(names) > 128:
            raise ValueError("Invalid player list")
        for entry in names:
            player = entry.strip() if isinstance(entry, str) else ""
            if not player:
                continue
            if PLAYER_NAME.fullmatch(player) is None:
                raise ValueError("Invalid Minecraft username")
            if player not in players:
                players.append(player)
    data = _policy_data(path, {
        "backup_players": players,
        "configured": True,
        "allow_all": choice == "everyone",
    })
    _write_private(path, data, ".backup_players.")
    return data


def edit_backup_player(path, operation, name):
    if operation not in ("add", "remove"):
        raise ValueError("Invalid player operation")
    if not isinstance(name, str):
        raise ValueError("Invalid Minecraft username")
    name = name.strip()
    if PLAYER_NAME.fullmatch(name) is None:
        raise ValueError("Invalid Minecraft username")
    policy = read_backup_policy(path)
    players = policy["players"]
    if operation == "add":
        if name in players:
            return False
        if len(players) >= 128:
            raise ValueError("Too many backup players")
        players.append(name)
    else:
        if name not in players:
            return False
        players.remove(name)
    data = _policy_data(path, {
        "backup_players": players,
        "configured": True,
        "allow_all": policy["allow_all"],
    })
    _write_private(path, data, ".backup_players.")
    return True


def main(argv=None):
    args = sys.argv[1:] if argv is None else argv
    try:
        if len(args) in (3, 4) and args[0] == "backup-policy":
            configure_backup_policy(
                args[1], args[2], args[3] if len(args) == 4 else "")
            return 0
        if len(args) == 3 and args[0] in ("backup-player-add", "backup-player-remove"):
            changed = edit_backup_player(
                args[1], "add" if args[0].endswith("add") else "remove", args[2])
            print("Player updated." if changed else "No change.")
            return 0
        if len(args) == 2 and args[0] == "list-languages":
            print("\n".join(list_languages(args[1])))
            return 0
        if len(args) == 3 and args[0] == "activate-language":
            activate_language(args[1], Path(args[1]) / "language", args[2])
            print("Language files saved.")
            return 0
        if len(args) == 2 and args[0] == "backup-policy-show":
            print(json.dumps(read_backup_policy(args[1]), ensure_ascii=False))
            return 0
        if len(args) != 2 or args[0] not in (
                "show-group", "set-group", "configure", "backup-credentials"):
            raise ValueError("Usage: bot_config.py OPERATION PATH [VALUE]")
        operation, path = args[0], args[1]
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
