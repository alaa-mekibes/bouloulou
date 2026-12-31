"""Installed bot status and shared configuration operations."""

import os
from pathlib import Path
import re
import subprocess
import tempfile

try:
    from . import bot_config, fake_players
except ImportError:
    import bot_config
    import fake_players


APP_DIR = Path("/root/bouloulou")
ENV_FILE = APP_DIR / ".telegram.env"
BACKUP_POLICY = APP_DIR / "backup_players.json"
FAKE_RULES = APP_DIR / "fake_players.json"
LANGUAGE_DIR = APP_DIR / "language"
SERVICE_FILE = Path("/etc/systemd/system/bouloulou.service")
SERVICE_NAME = "bouloulou.service"
TOKEN_PATTERN = re.compile(r"[0-9]+:[A-Za-z0-9_-]{1,200}\Z")
CHAT_PATTERN = re.compile(r"-?[0-9]{1,24}\Z")


class BotError(Exception):
    def __init__(self, code, message):
        super().__init__(message)
        self.code = code
        self.message = message


def is_installed():
    return SERVICE_FILE.is_file() or ENV_FILE.exists()


def _require_installed():
    if not is_installed():
        raise BotError("not_installed", "The Telegram bot is not installed.")


def _systemctl(*arguments, timeout=30):
    try:
        result = subprocess.run(
            ["systemctl", *arguments], capture_output=True, text=True, timeout=timeout,
        )
    except subprocess.TimeoutExpired as exc:
        raise BotError("timeout", "The bot service operation timed out.") from exc
    except OSError as exc:
        raise BotError("unavailable", "The service manager is unavailable.") from exc
    return result


def status():
    if not is_installed():
        return {"installed": False, "running": False}
    result = _systemctl("is-active", SERVICE_NAME, timeout=10)
    running = result.returncode == 0 and result.stdout.strip() == "active"
    return {"installed": True, "running": running}


def restart():
    _require_installed()
    result = _systemctl("restart", SERVICE_NAME)
    if result.returncode:
        raise BotError("operation_failed", "The bot service could not be restarted.")
    return {"restarted": True}


def settings_get_masked():
    _require_installed()
    values = bot_config.load_env(ENV_FILE, {"BOT_TOKEN", "CHAT_ID", "GROUP_CHAT_ID"})
    token = values.get("BOT_TOKEN", "")
    chat_id = values.get("CHAT_ID", "")
    group = values.get("GROUP_CHAT_ID", "")
    if (TOKEN_PATTERN.fullmatch(token) is None or
            CHAT_PATTERN.fullmatch(chat_id) is None or
            (group and CHAT_PATTERN.fullmatch(group) is None)):
        raise BotError("invalid_config", "The bot configuration is unavailable or invalid.")
    try:
        languages = bot_config.list_languages(LANGUAGE_DIR)
    except ValueError as exc:
        raise BotError("invalid_config", "The language templates are unavailable.") from exc
    language = bot_config.current_language(APP_DIR, LANGUAGE_DIR, SERVICE_FILE)
    return {
        "installed": True,
        "token_configured": True,
        "chat_id": chat_id,
        "group_chat_id": group,
        "language": language,
        "languages": languages,
    }


def _snapshot(paths):
    result = {}
    for path in paths:
        try:
            result[path] = path.read_bytes()
        except FileNotFoundError:
            result[path] = None
    return result


def _restore_bytes(path, content):
    if content is None:
        try:
            Path(path).unlink()
        except FileNotFoundError:
            pass
        return
    fd, temporary = tempfile.mkstemp(prefix=".restore.", dir=Path(path).parent)
    try:
        os.fchmod(fd, 0o600 if Path(path) == ENV_FILE else 0o644)
        with os.fdopen(fd, "wb") as output:
            output.write(content)
            output.flush()
            os.fsync(output.fileno())
        os.replace(temporary, path)
    finally:
        if os.path.exists(temporary):
            os.unlink(temporary)


def configure_existing(*, token=None, chat_id=None, group_chat_id=None,
                       language=None, confirm_token=None):
    _require_installed()
    if token is None and chat_id is None and group_chat_id is None and language is None:
        raise BotError("bad_request", "No bot settings were selected.")
    if token is not None:
        if confirm_token is not True:
            raise BotError("confirmation_required", "Confirm the token replacement first.")
        if TOKEN_PATTERN.fullmatch(token) is None:
            raise BotError("bad_request", "Invalid bot token.")
    if chat_id is not None and CHAT_PATTERN.fullmatch(chat_id) is None:
        raise BotError("bad_request", "Invalid chat ID.")
    if group_chat_id is not None and group_chat_id != "" and CHAT_PATTERN.fullmatch(group_chat_id) is None:
        raise BotError("bad_request", "Invalid group chat ID.")
    if language is not None:
        try:
            bot_config._language_dir(LANGUAGE_DIR, language)
        except ValueError as exc:
            raise BotError("bad_request", "Invalid language selection.") from exc

    protected = [ENV_FILE]
    if language is not None:
        protected.extend(APP_DIR / name for name in bot_config.LANGUAGE_FILES)
    previous = _snapshot(protected)
    try:
        if language is not None:
            bot_config.activate_language(APP_DIR, LANGUAGE_DIR, language)
        bot_config.configure(
            ENV_FILE, token=token, chat_id=chat_id, group_chat_id=group_chat_id,
        )
    except (OSError, ValueError) as exc:
        for path, content in previous.items():
            try:
                _restore_bytes(path, content)
            except OSError:
                pass
        raise BotError("invalid_config", "The bot configuration could not be saved.") from exc
    result = _systemctl("restart", SERVICE_NAME)
    if result.returncode:
        raise BotError("operation_failed",
                       "Settings were saved, but the bot service could not be restarted.")
    return {
        "configured": True, "restarted": True, "token_updated": token is not None,
        "language": language,
    }


def backup_permissions_get():
    try:
        return bot_config.read_backup_policy(BACKUP_POLICY)
    except ValueError as exc:
        raise BotError("invalid_config", "The backup permissions file is invalid.") from exc


def backup_permissions_set(mode, players=None):
    _require_installed()
    if mode not in ("players", "everyone", "none"):
        raise BotError("bad_request", "Invalid backup permission mode.")
    if mode == "players" and not isinstance(players, list):
        raise BotError("bad_request", "Invalid player list.")
    try:
        bot_config.configure_backup_policy(
            BACKUP_POLICY, mode, players if mode == "players" else "")
        return bot_config.read_backup_policy(BACKUP_POLICY)
    except (OSError, ValueError) as exc:
        raise BotError("invalid_config", "Backup permissions could not be saved.") from exc


def fake_players_list():
    try:
        return {"rules": fake_players.public_rules(FAKE_RULES)}
    except ValueError as exc:
        raise BotError("invalid_config", "The fake-player rules file is invalid.") from exc


def _validate_rule(kind, value):
    if kind not in fake_players.KINDS:
        raise BotError("bad_request", "Invalid fake-player rule kind.")
    if not isinstance(value, str) or not value.strip() or len(value.strip()) > 256:
        raise BotError("bad_request", "Invalid fake-player rule.")
    if kind == "patterns":
        try:
            re.compile(value.strip())
        except re.error as exc:
            raise BotError("bad_request", "Invalid fake-player pattern.") from exc


def fake_players_edit(operation, kind, value):
    _require_installed()
    _validate_rule(kind, value)
    try:
        changed = fake_players.edit_rule(FAKE_RULES, kind, operation, value)
    except OSError as exc:
        raise BotError("unavailable", "Fake-player rules could not be saved.") from exc
    except ValueError as exc:
        raise BotError("invalid_config", "The fake-player rules file is invalid.") from exc
    try:
        rules = fake_players.public_rules(FAKE_RULES)
    except ValueError as exc:
        raise BotError("invalid_config", "The fake-player rules file is invalid.") from exc
    return {"changed": changed, "rules": rules}
