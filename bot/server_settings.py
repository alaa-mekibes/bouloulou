"""Apply the default no-idle-pause policy and edit allowed server settings."""

import hashlib
import json
import os
import re
import stat
import sys
import tempfile
import urllib.error
import urllib.request
from pathlib import Path

try:
    from . import operation_lock
except ImportError:
    import operation_lock


MC_DIR = Path("/root/minecraft")
PROPERTIES = MC_DIR / "data" / "server.properties"
COMPOSE = MC_DIR / "docker-compose.yml"
APP_DIR = Path("/root/bouloulou")
VERSION_FILE = APP_DIR / "VERSION"
RELEASE_URL = "https://api.github.com/repos/alaa-mekibes/bouloulou/releases/latest"


class SettingsError(Exception):
    def __init__(self, code, message):
        super().__init__(message)
        self.code = code
        self.message = message


# key: (type, default, constraint)
SETTINGS = {
    "motd": ("str", "A Minecraft Server", (1, 200)),
    "max-players": ("int", 20, (1, 1000)),
    "difficulty": ("enum", "easy", ("peaceful", "easy", "normal", "hard")),
    "gamemode": ("enum", "survival", ("survival", "creative", "adventure", "spectator")),
    "pvp": ("bool", True, None),
    "spawn-protection": ("int", 16, (0, 100)),
    "allow-nether": ("bool", True, None),
    "enable-command-block": ("bool", False, None),
    "force-gamemode": ("bool", False, None),
    "view-distance": ("int", 10, (3, 32)),
    "simulation-distance": ("int", 10, (3, 32)),
}
COMPOSE_ENV = {"motd": "MOTD", "max-players": "MAX_PLAYERS"}
VERSION_TOKEN = re.compile(r"[0-9a-f]{64}\Z")
RELEASE_TAG = re.compile(r"v(\d+)\.(\d+)\.(\d+)\Z")


def disable_default_pause(filename):
    path = Path(filename)
    if path.is_symlink() or not path.is_file():
        return False
    original = path.read_text(encoding="utf-8")
    matches = list(re.finditer(r"(?m)^pause-when-empty-seconds=60(?=\r?$)", original))
    if len(matches) != 1:
        return False
    updated = (original[:matches[0].start()] + "pause-when-empty-seconds=-1" +
               original[matches[0].end():])
    info = path.stat()
    temporary = None
    try:
        with tempfile.NamedTemporaryFile(
                mode="w", encoding="utf-8", newline="", dir=path.parent,
                prefix=".server.properties.", delete=False) as output:
            temporary = output.name
            output.write(updated)
            os.fchown(output.fileno(), info.st_uid, info.st_gid)
            os.fchmod(output.fileno(), stat.S_IMODE(info.st_mode))
        os.replace(temporary, path)
    finally:
        if temporary and os.path.exists(temporary):
            os.unlink(temporary)
    return True


def _normalize(key, value):
    kind, _, constraint = SETTINGS[key]
    if kind == "bool":
        if type(value) is not bool:
            raise SettingsError("bad_request", f"Setting '{key}' must be true or false.")
        return value
    if kind == "int":
        if type(value) is not int or not constraint[0] <= value <= constraint[1]:
            raise SettingsError("bad_request", f"Setting '{key}' is out of range.")
        return value
    if kind == "enum":
        if not isinstance(value, str) or value not in constraint:
            raise SettingsError("bad_request", f"Setting '{key}' is not supported.")
        return value
    if not isinstance(value, str) or not (constraint[0] <= len(value) <= constraint[1]):
        raise SettingsError("bad_request", f"Setting '{key}' has an invalid length.")
    if any(ord(char) < 32 or ord(char) == 127 for char in value) or value != value.strip():
        raise SettingsError("bad_request", f"Setting '{key}' contains invalid characters.")
    return value


def parse_value(key, raw):
    kind, _, constraint = SETTINGS[key]
    if kind == "bool":
        lowered = raw.strip().lower()
        if lowered not in ("true", "false"):
            raise SettingsError("invalid_config", f"Setting '{key}' is malformed.")
        return lowered == "true"
    if kind == "int":
        if re.fullmatch(r"-?[0-9]{1,9}", raw.strip()) is None:
            raise SettingsError("invalid_config", f"Setting '{key}' is malformed.")
        value = int(raw.strip())
        if not constraint[0] <= value <= constraint[1]:
            raise SettingsError("invalid_config", f"Setting '{key}' is malformed.")
        return value
    if kind == "enum":
        value = raw.strip()
        if value not in constraint:
            raise SettingsError("invalid_config", f"Setting '{key}' is malformed.")
        return value
    if parse_text_valid(raw):
        return raw
    raise SettingsError("invalid_config", f"Setting '{key}' is malformed.")


def parse_text_valid(raw):
    return (isinstance(raw, str) and 1 <= len(raw) <= 200 and
            raw == raw.strip() and not any(ord(c) < 32 or ord(c) == 127 for c in raw))


def _read_properties():
    path = PROPERTIES
    if path.is_symlink() or not path.is_file():
        raise SettingsError("unavailable", "Start the server once before editing its settings.")
    try:
        data = path.read_bytes()
        text = data.decode("utf-8")
    except (OSError, UnicodeError) as exc:
        raise SettingsError("invalid_config", "The server properties file is unreadable.") from exc
    lines = text.splitlines(keepends=True)
    found = {}
    for index, line in enumerate(lines):
        body = line.rstrip("\r\n")
        stripped = body.lstrip()
        if not body.strip() or stripped.startswith(("#", "!")):
            continue
        match = re.match(r"^([^=:]+)([=:])(.*)\Z", body)
        if match is None:
            continue
        key = match.group(1).strip()
        if key in SETTINGS:
            if match.group(1) != key or key in found:
                raise SettingsError("invalid_config", "The server properties file has duplicate or ambiguous settings.")
            found[key] = (index, match.group(3))
    values = {}
    for key, (_, default, _) in SETTINGS.items():
        values[key] = parse_value(key, default) if isinstance(default, str) and key not in found else (
            default if key not in found else parse_value(key, found[key][1]))
    return lines, values


def _parse_compose_scalar(raw, key):
    value = raw.strip()
    if not value:
        raise SettingsError("invalid_config", "A compose environment value is empty.")
    if value.startswith('"'):
        try:
            decoded, end = json.JSONDecoder().raw_decode(value)
        except ValueError as exc:
            raise SettingsError("invalid_config", "The compose environment is malformed.") from exc
        if decoded is None or not isinstance(decoded, str) or value[end:].strip():
            raise SettingsError("invalid_config", "The compose environment is malformed.")
        return decoded
    if value.startswith("'"):
        match = re.fullmatch(r"'((?:[^']|'')*)'", value)
        if match is None:
            raise SettingsError("invalid_config", "The compose environment is malformed.")
        return match.group(1).replace("''", "'")
    return value.split(" #", 1)[0].strip()


def _read_compose():
    path = COMPOSE
    if not path.exists() and not path.is_symlink():
        return [], {}
    if path.is_symlink() or not path.is_file():
        raise SettingsError("invalid_config", "The compose file is unsafe.")
    try:
        data = path.read_bytes()
        text = data.decode("utf-8")
    except (OSError, UnicodeError) as exc:
        raise SettingsError("invalid_config", "The compose file is unreadable.") from exc
    lines = text.splitlines(keepends=True)
    envs = {}
    in_environment = False
    env_indent = 0
    for index, line in enumerate(lines):
        body = line.rstrip("\r\n")
        stripped = body.strip()
        if not in_environment:
            match = re.match(r"^(\s*)environment\s*:\s*(.*)\Z", body)
            if match:
                tail = match.group(2).strip()
                if tail and not tail.startswith("#"):
                    if any(name in tail for name in COMPOSE_ENV.values()):
                        raise SettingsError("invalid_config", "The compose environment format is unsupported.")
                    continue
                in_environment = True
                env_indent = len(match.group(1))
            continue
        if stripped and not stripped.startswith("#") and len(body) - len(body.lstrip()) <= env_indent:
            in_environment = False
            continue
        if not stripped or stripped.startswith("#"):
            continue
        if stripped.startswith("-"):
            if any(name in stripped for name in COMPOSE_ENV.values()):
                raise SettingsError("invalid_config", "The compose environment format is unsupported.")
            continue
        match = re.match(r"^(\s+)([A-Za-z_][A-Za-z0-9_]*)\s*:\s*(.*)\Z", body)
        if match is None:
            continue
        name = match.group(2)
        if name in COMPOSE_ENV.values():
            if name in envs:
                raise SettingsError("invalid_config", "The compose environment has duplicate overrides.")
            envs[name] = (index, match.group(1), _parse_compose_scalar(match.group(3), name))
    return lines, envs


def _state():
    prop_lines, values = _read_properties()
    compose_lines, envs = _read_compose()
    digest = hashlib.sha256()
    digest.update(b"properties\0" + b"".join(line.encode("utf-8") for line in prop_lines))
    digest.update(b"\0compose\0" + (b"".join(line.encode("utf-8") for line in compose_lines) if compose_lines else b"\0"))
    return prop_lines, compose_lines, envs, values, digest.hexdigest()


def settings_get():
    _, _, _, values, version = _state()
    return {"settings": values, "version": version, "restart_required": False}


def _validate_args(settings, version):
    if not isinstance(settings, dict) or not settings or len(settings) > len(SETTINGS):
        raise SettingsError("bad_request", "Provide a valid settings object.")
    normalized = {}
    for key, value in settings.items():
        if key not in SETTINGS:
            raise SettingsError("bad_request", "Setting is not supported.")
        normalized[key] = _normalize(key, value)
    if not isinstance(version, str) or VERSION_TOKEN.fullmatch(version) is None:
        raise SettingsError("bad_request", "A current settings version is required.")
    return normalized, version


def _preview(settings, version):
    normalized, _ = _validate_args(settings, version)
    prop_lines, compose_lines, envs, current, current_version = _state()
    if version != current_version:
        raise SettingsError("conflict", "Settings changed; reload before applying.")
    changes = []
    updated = dict(current)
    for key, value in normalized.items():
        if value != current[key]:
            changes.append({"key": key, "old": current[key], "new": value})
            updated[key] = value
    prop_updates = {}
    for change in changes:
        key, value = change["key"], change["new"]
        prop_updates[key] = "true" if value is True else "false" if value is False else str(value)
    compose_updates = {COMPOSE_ENV[key]: value for key, value in prop_updates.items()
                       if key in COMPOSE_ENV and COMPOSE_ENV[key] in envs}
    return {
        "changes": changes,
        "restart_required": bool(changes),
        "version": current_version,
        "result_settings": updated,
        "prop_lines": prop_lines,
        "compose_lines": compose_lines,
        "envs": envs,
        "prop_updates": prop_updates,
        "compose_updates": compose_updates,
    }


def settings_validate(settings, version):
    preview = _preview(settings, version)
    return {"settings": preview["result_settings"], "changes": preview["changes"],
            "restart_required": preview["restart_required"], "version": preview["version"]}


def _line_ending(line):
    if line.endswith("\r\n"):
        return "\r\n"
    if line.endswith("\n"):
        return "\n"
    return ""


def _new_properties(lines, updates):
    newline = "\r\n" if any(line.endswith("\r\n") for line in lines) else "\n"
    lines = list(lines)
    present = set()
    for index, line in enumerate(lines):
        body = line.rstrip("\r\n")
        match = re.match(r"^([^=:]+)[=:]", body)
        if match and match.group(1).strip() in updates:
            key = match.group(1).strip()
            lines[index] = key + "=" + updates[key] + (_line_ending(line) or newline)
            present.add(key)
    for key, value in updates.items():
        if key not in present:
            if lines and not _line_ending(lines[-1]):
                lines[-1] += newline
            lines.append(key + "=" + value + newline)
    return "".join(lines).encode("utf-8")


def _new_compose(lines, envs, updates):
    lines = list(lines)
    for name, value in updates.items():
        index, indent, _ = envs[name]
        ending = _line_ending(lines[index]) or "\n"
        lines[index] = indent + name + ": " + json.dumps(str(value), ensure_ascii=False) + ending
    return "".join(lines).encode("utf-8")


def _replace_file(path, data, info):
    temporary = None
    try:
        with tempfile.NamedTemporaryFile(mode="wb", dir=path.parent,
                                         prefix="." + path.name + ".", delete=False) as output:
            temporary = output.name
            output.write(data)
            output.flush()
            os.fsync(output.fileno())
            os.fchown(output.fileno(), info.st_uid, info.st_gid)
            os.fchmod(output.fileno(), stat.S_IMODE(info.st_mode))
        os.replace(temporary, path)
        temporary = None
    finally:
        if temporary and os.path.exists(temporary):
            os.unlink(temporary)


def settings_apply(settings, version):
    try:
        with operation_lock.acquire(operation_lock.LOCK_PATH) as lock_fd:
            if lock_fd is None:
                raise SettingsError("busy", "Another server operation is in progress.")
            preview = _preview(settings, version)
            if not preview["changes"]:
                return {"settings": preview["result_settings"], "changes": [],
                        "restart_required": False, "version": preview["version"]}
            properties_path, compose_path = PROPERTIES, COMPOSE
            updates = preview["prop_updates"]
            compose_updates = preview["compose_updates"]
            if not isinstance(updates, dict) or not updates:
                raise SettingsError("invalid_config", "No settings were updated.")
            prop_info = properties_path.stat()
            prop_old = properties_path.read_bytes()
            prop_new = _new_properties(preview["prop_lines"], updates)
            compose_old = compose_info = compose_new = None
            if compose_updates:
                if compose_path.is_symlink() or not compose_path.is_file():
                    raise SettingsError("invalid_config", "The compose file is unsafe.")
                compose_info = compose_path.stat()
                compose_old = compose_path.read_bytes()
                compose_new = _new_compose(preview["compose_lines"], preview["envs"], compose_updates)
            _replace_file(properties_path, prop_new, prop_info)
            if compose_new is not None:
                try:
                    _replace_file(compose_path, compose_new, compose_info)
                except OSError:
                    _replace_file(properties_path, prop_old, prop_info)
                    raise SettingsError("unavailable", "Could not write settings atomically.")
            new_digest = hashlib.sha256()
            new_digest.update(b"properties\0" + prop_new)
            new_digest.update(b"\0compose\0" + (compose_new if compose_new is not None else
                                               (b"".join(line.encode("utf-8") for line in preview["compose_lines"]) if preview["compose_lines"] else b"\0")))
            return {"settings": preview["result_settings"], "changes": preview["changes"],
                    "restart_required": True, "version": new_digest.hexdigest()}
    except OSError as exc:
        raise SettingsError("unavailable", "Could not update the server settings.") from exc


def installed_version():
    try:
        path = VERSION_FILE
        if path.is_symlink() or not path.is_file():
            return "unknown"
        value = path.read_text(encoding="utf-8").strip()
    except (OSError, UnicodeError):
        return "unknown"
    return value if RELEASE_TAG.fullmatch(value) else "unknown"


def update_availability():
    installed = installed_version()
    if installed == "unknown":
        return {"status": "unknown", "installed": installed, "latest": None}
    try:
        request = urllib.request.Request(RELEASE_URL, headers={
            "Accept": "application/vnd.github+json",
            "User-Agent": "bouloulou-dashboard",
        })
        with urllib.request.urlopen(request, timeout=5) as response:
            if response.status != 200:
                raise ValueError("release check failed")
            raw = response.read(65537)
        if len(raw) > 65536:
            raise ValueError("release response too large")
        latest = json.loads(raw.decode("utf-8")).get("tag_name")
        if not isinstance(latest, str) or RELEASE_TAG.fullmatch(latest) is None:
            raise ValueError("release tag invalid")
        latest_parts = tuple(int(part) for part in RELEASE_TAG.fullmatch(latest).groups())
        installed_parts = tuple(int(part) for part in RELEASE_TAG.fullmatch(installed).groups())
        status = "available" if latest_parts > installed_parts else "current"
        return {"status": status, "installed": installed, "latest": latest}
    except (OSError, ValueError, KeyError, TypeError, urllib.error.URLError):
        return {"status": "unknown", "installed": installed, "latest": None}


if __name__ == "__main__":
    try:
        if disable_default_pause(sys.argv[1]):
            print("[i] Disabled the default Minecraft idle pause. Restart the server to apply it.")
    except (OSError, UnicodeError) as error:
        print(f"[-] Could not update Minecraft idle pause: {error}", file=sys.stderr)
        sys.exit(1)
