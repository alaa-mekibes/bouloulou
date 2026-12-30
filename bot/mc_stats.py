#!/usr/bin/env python3
"""Read vanilla Minecraft Java stats and turn them into Bouloulou leaderboards."""

import gzip
import io
import json
import os
from datetime import datetime, timezone
from pathlib import Path
import struct
import tempfile
import uuid
import zlib

METRICS = (
    "deaths", "total_kills", "mob_kills", "player_kills",
    "playtime_ticks", "distance_cm", "mined", "diamonds",
    "debris", "crafted", "picked_up", "jumps",
)

_DISTANCE_KEYS = (
    "minecraft:walk_one_cm", "minecraft:sprint_one_cm",
    "minecraft:swim_one_cm", "minecraft:fly_one_cm",
)


def _load_json(path, default):
    try:
        with open(path, encoding="utf-8") as f:
            return json.load(f)
    except (OSError, ValueError, RecursionError):
        return default


def discover_world_paths(data_dir, log=None):
    """Find existing vanilla stats and player-data folders below the configured data directory."""
    data_dir = Path(data_dir)
    world_name = "world"
    try:
        with (data_dir / "server.properties").open(encoding="utf-8") as properties:
            for line in properties:
                key, separator, value = line.strip().partition("=")
                if separator and key.strip() == "level-name":
                    candidate = value.strip()
                    if candidate and not Path(candidate).is_absolute() and ".." not in Path(candidate).parts:
                        world_name = candidate
                    break
    except (OSError, UnicodeError):
        pass

    world = data_dir / world_name
    stats_paths = (world / "players" / "stats", world / "stats")
    player_paths = (world / "players" / "data", world / "playerdata")
    stats = next((path for path in stats_paths if path.is_dir()), None)
    players = next((path for path in player_paths if path.is_dir()), None)
    if stats is None and log is not None:
        log("No player stats yet; checked: " + ", ".join(map(str, stats_paths)))
    return stats, players, stats_paths


def _nbt_take(stream, count):
    if count < 0 or count > 16 * 1024 * 1024:
        raise ValueError("Invalid NBT length")
    value = stream.read(count)
    if len(value) != count:
        raise ValueError("Truncated NBT")
    return value


def _nbt_number(stream, fmt):
    return struct.unpack(">" + fmt, _nbt_take(stream, struct.calcsize(fmt)))[0]


def _nbt_text(stream):
    return _nbt_take(stream, _nbt_number(stream, "H")).decode("utf-8", errors="replace")


def _nbt_value(stream, tag, depth=0, name=""):
    if depth > 32:
        raise ValueError("NBT nesting too deep")
    if tag in (1, 2, 3, 4, 5, 6):
        _nbt_take(stream, {1: 1, 2: 2, 3: 4, 4: 8, 5: 4, 6: 8}[tag])
    elif tag == 8:
        value = _nbt_text(stream)
        if name in ("bukkit.lastKnownName", "lastKnownName"):
            return value
    elif tag in (7, 11, 12):
        length = _nbt_number(stream, "i")
        _nbt_take(stream, length * {7: 1, 11: 4, 12: 8}[tag])
    elif tag == 9:
        item_tag = _nbt_number(stream, "B")
        length = _nbt_number(stream, "i")
        if length < 0 or length > 100000:
            raise ValueError("Invalid NBT list")
        for _ in range(length):
            _nbt_value(stream, item_tag, depth + 1)
    elif tag == 10:
        while True:
            child_tag = _nbt_number(stream, "B")
            if child_tag == 0:
                break
            child_name = _nbt_text(stream)
            found = _nbt_value(stream, child_tag, depth + 1, child_name)
            if found and (name == "bukkit" or child_name in ("bukkit", "bukkit.lastKnownName")):
                return found
    else:
        raise ValueError("Unsupported NBT tag")
    return None


def _last_known_name(path):
    try:
        with gzip.open(path, "rb") as source:
            content = source.read(16 * 1024 * 1024 + 1)
        if len(content) > 16 * 1024 * 1024:
            return None
        stream = io.BytesIO(content)
        if _nbt_number(stream, "B") != 10:
            return None
        _nbt_text(stream)
        return _nbt_value(stream, 10)
    except (OSError, ValueError, EOFError, struct.error, zlib.error):
        return None


def _name_entries(path):
    entries = _load_json(path, [])
    if not isinstance(entries, list):
        return {}
    names = {}
    for entry in entries:
        if not isinstance(entry, dict):
            continue
        player_id, name = entry.get("uuid"), entry.get("name")
        if not isinstance(player_id, str) or not isinstance(name, str) or not name:
            continue
        try:
            names[str(uuid.UUID(player_id))] = name
        except ValueError:
            continue
    return names


def _name_sources(player_id, data_dir, server_root, player_data_dir):
    if player_data_dir is not None:
        path = Path(player_data_dir) / (player_id + ".dat")
        name = _last_known_name(path)
        if name:
            try:
                yield name, path.stat().st_mtime
            except OSError:
                pass
    paths = [server_root / "usercache.json", data_dir / "usercache.json"]
    for filename in ("whitelist.json", "ops.json", "banned-players.json"):
        paths.extend((server_root / filename, data_dir / filename))
    for path in paths:
        name = _name_entries(path).get(player_id)
        if name:
            try:
                yield name, path.stat().st_mtime
            except OSError:
                continue


def _save_names(path, names):
    path = Path(path)
    temporary = None
    try:
        with tempfile.NamedTemporaryFile("w", encoding="utf-8", dir=path.parent,
                                         prefix=".player_names.", delete=False) as output:
            temporary = output.name
            os.fchmod(output.fileno(), 0o600)
            json.dump(names, output)
        os.replace(temporary, path)
    finally:
        if temporary and os.path.exists(temporary):
            os.unlink(temporary)


def _as_int(value):
    if isinstance(value, bool) or not isinstance(value, (int, float)):
        return 0
    try:
        return int(value)
    except (ValueError, OverflowError):
        return 0


def _sum_values(mapping):
    if not isinstance(mapping, dict):
        return 0
    return sum(_as_int(v) for v in mapping.values())


def _player_from_file(payload):
    if any(isinstance(key, str) and key.startswith("stat.") for key in payload):
        mob_kills = _as_int(payload.get("stat.mobKills"))
        player_kills = _as_int(payload.get("stat.playerKills"))
        return {
            "deaths": _as_int(payload.get("stat.deaths")),
            "total_kills": mob_kills + player_kills,
            "mob_kills": mob_kills,
            "player_kills": player_kills,
            "playtime_ticks": _as_int(payload.get("stat.playOneMinute")),
            "distance_cm": sum(_as_int(payload.get(key)) for key in
                               ("stat.walkOneCm", "stat.sprintOneCm",
                                "stat.swimOneCm", "stat.flyOneCm")),
            "mined": 0, "diamonds": 0, "debris": 0,
            "crafted": 0, "picked_up": 0,
            "jumps": _as_int(payload.get("stat.jump")),
        }
    stats = payload.get("stats") if isinstance(payload, dict) else {}
    if not isinstance(stats, dict):
        stats = {}
    custom = stats.get("minecraft:custom", {})
    if not isinstance(custom, dict):
        custom = {}
    mined = stats.get("minecraft:mined", {})
    if not isinstance(mined, dict):
        mined = {}
    killed = stats.get("minecraft:killed", {})
    if not isinstance(killed, dict):
        killed = {}
    crafted = stats.get("minecraft:crafted", {})
    if not isinstance(crafted, dict):
        crafted = {}
    picked_up = stats.get("minecraft:picked_up", {})
    if not isinstance(picked_up, dict):
        picked_up = {}

    mob_kills = sum(_as_int(v) for k, v in killed.items() if k != "minecraft:player")
    player_kills = _as_int(killed.get("minecraft:player"))
    return {
        "deaths": _as_int(custom.get("minecraft:deaths")),
        "total_kills": mob_kills + player_kills,
        "mob_kills": mob_kills,
        "player_kills": player_kills,
        "playtime_ticks": _as_int(custom.get(
            "minecraft:play_time", custom.get("minecraft:play_one_minute"))),
        "distance_cm": sum(_as_int(custom.get(k)) for k in _DISTANCE_KEYS),
        "mined": _sum_values(mined),
        "diamonds": _as_int(mined.get("minecraft:diamond_ore")) +
                    _as_int(mined.get("minecraft:deepslate_diamond_ore")),
        "debris": _as_int(mined.get("minecraft:ancient_debris")),
        "crafted": _sum_values(crafted),
        "picked_up": _sum_values(picked_up),
        "jumps": _as_int(custom.get("minecraft:jump")),
    }


def load_player_stats(stats_dir, usercache_path, server_root=None,
                      player_data_dir=None, saved_names_path=None):
    """Return every UUID stats-file player, using names when available."""
    data_dir = Path(usercache_path).parent
    server_root = Path(server_root) if server_root is not None else data_dir
    saved = _load_json(saved_names_path, {}) if saved_names_path else {}
    if not isinstance(saved, dict):
        saved = {}
    names = dict(saved)
    changed = False

    result = {}
    try:
        filenames = os.listdir(stats_dir)
    except OSError:
        return result

    seen = set()
    for filename in sorted(filenames):
        if not filename.endswith(".json"):
            continue
        player_id = filename[:-5]
        try:
            if str(uuid.UUID(player_id)) != player_id.lower():
                continue
        except ValueError:
            continue
        player_id = player_id.lower()
        if player_id in seen:
            continue
        seen.add(player_id)
        record = names.get(player_id)
        name = record.get("name") if isinstance(record, dict) else None
        if not isinstance(name, str) or not name.strip():
            name = None
        updated = record.get("updated", -1) if isinstance(record, dict) else -1
        if not isinstance(updated, (int, float)):
            updated = -1
        for server_name, source_mtime in _name_sources(
                player_id, data_dir, server_root, player_data_dir):
            if not isinstance(server_name, str) or not server_name.strip() or len(server_name) > 32:
                continue
            if name and source_mtime <= updated:
                continue
            if name != server_name or source_mtime > updated:
                name = server_name
                names[player_id] = {"name": name, "updated": source_mtime}
                changed = True
            break
        name = name or player_id[:8]
        if any(existing.lower() == name.lower() for existing in result):
            name = f"{name} ({player_id[:8]})"
        if name in result:
            name = f"{name} ({player_id})"
        path = os.path.join(stats_dir, filename)
        payload = _load_json(path, None)
        values = _player_from_file(payload) if isinstance(payload, dict) else {
            metric: 0 for metric in METRICS}
        values["_uuid"] = player_id.lower()
        if not isinstance(payload, dict):
            values["_status"] = "unavailable"
        elif (isinstance(payload.get("stats"), dict) and
              isinstance(payload["stats"].get("minecraft:custom"), dict)) or any(
                  isinstance(key, str) and key.startswith("stat.") for key in payload):
            values["_status"] = "supported"
        else:
            values["_status"] = "unsupported"
        try:
            values["_updated"] = os.path.getmtime(path)
        except OSError:
            values["_updated"] = None
        result[name] = values
    if changed and saved_names_path:
        try:
            _save_names(saved_names_path, names)
        except OSError:
            pass
    return result


def top_players(data, metric, limit=10):
    """Return [(name, value)] with the highest values, excluding zeros."""
    rows = []
    for name, stats in data.items():
        value = _as_int(stats.get(metric)) if isinstance(stats, dict) else 0
        if value > 0:
            rows.append((name, value))
    rows.sort(key=lambda row: (-row[1], row[0].lower()))
    return rows[:limit]


def paginate(rows, page=1, size=10):
    """Return (page_rows, current_page, total_pages), clamping the page number."""
    rows = list(rows)
    total_pages = max(1, (len(rows) + size - 1) // size)
    current = min(max(1, int(page)), total_pages)
    start = (current - 1) * size
    return rows[start:start + size], current, total_pages


def find_player(data, name):
    """Case-insensitive lookup; returns (canonical name, stats) or (None, None)."""
    needle = str(name).strip().lower()
    for key, stats in data.items():
        if key.lower() == needle:
            return key, stats
    return None, None


def format_value(metric, value):
    """Display a raw counter using stable, language-independent units."""
    number = _as_int(value)
    if metric == "playtime_ticks":
        hours, rest = divmod(number, 72000)
        minutes = rest // 1200
        return f"{hours}h {minutes}m" if hours else f"{minutes}m"
    if metric == "distance_cm":
        return f"{number / 100000:.2f} km" if number >= 100000 else f"{number / 100:.0f} m"
    return str(number)


def render_top(data, metric, t, page=1, size=10):
    """Render one leaderboard page using `t(key, **fields)` as the translator."""
    label = t("stats.metric." + metric)
    rows = top_players(data, metric, limit=None)
    page_rows, current, total = paginate(rows, page, size)
    if not rows:
        return t("stats.top.empty" if not data else "stats.top.no_metric", metric=label)
    offset = (current - 1) * size
    body = "\n".join(
        t("stats.top.row", rank=offset + i + 1, name=name,
          value=format_value(metric, value))
        for i, (name, value) in enumerate(page_rows)
    )
    return t("stats.top.title", metric=label, page=current, pages=total) + "\n" + body


def render_profile(data, name, t):
    """Render one player's full profile."""
    canonical, values = find_player(data, name)
    if canonical is None:
        return t("stats.profile.not_found", name=str(name))
    status = values.get("_status")
    if status in ("unavailable", "unsupported"):
        body = t("stats.profile." + status)
    else:
        body = "\n".join(
            t("stats.profile.row", label=t("stats.metric." + metric),
              value=format_value(metric, values.get(metric, 0)))
            for metric in METRICS
        )
    modified = values.get("_updated")
    if isinstance(modified, (int, float)):
        try:
            when = datetime.fromtimestamp(modified, timezone.utc).strftime("%Y-%m-%d %H:%M UTC")
            body += "\n" + t("stats.profile.updated", when=when)
        except (ValueError, OverflowError, OSError):
            pass
    return t("stats.profile.title", name=canonical) + "\n" + body


def render_players(data, t, page=1, size=10):
    """Show every player with a stats file, including unavailable and zero-valued stats."""
    if not data:
        return t("stats.players.empty")
    rows, current, total = paginate(sorted(data.items(), key=lambda row: row[0].lower()),
                                    page, size)
    body = "\n".join(
        t("stats.players.row", name=name) +
        (t("stats.players.unavailable") if stats.get("_status") == "unavailable" else
         t("stats.players.unsupported") if stats.get("_status") == "unsupported" else "")
        for name, stats in rows
    )
    return t("stats.players.title", page=current, pages=total) + "\n" + body


def render_compare(data, first, second, t):
    """Compare two players across every metric."""
    name_a, values_a = find_player(data, first)
    name_b, values_b = find_player(data, second)
    if name_a is None or name_b is None:
        return t("stats.compare.not_found", name=str(first if name_a is None else second))

    rows = []
    for metric in METRICS:
        value_a = _as_int(values_a.get(metric))
        value_b = _as_int(values_b.get(metric))
        if value_a > value_b:
            mark = t("stats.compare.win_first")
        elif value_b > value_a:
            mark = t("stats.compare.win_second")
        else:
            mark = t("stats.compare.tie")
        rows.append(t("stats.compare.row", label=t("stats.metric." + metric),
                      first=format_value(metric, value_a),
                      second=format_value(metric, value_b), mark=mark))
    return t("stats.compare.title", first=name_a, second=name_b) + "\n" + "\n".join(rows)


def render_rank(data, name, t):
    """Show a player's position in every metric leaderboard."""
    canonical, values = find_player(data, name)
    if canonical is None:
        return t("stats.rank.not_found", name=str(name))

    rows = []
    for metric in METRICS:
        leaders = top_players(data, metric, limit=None)
        position = next((i + 1 for i, row in enumerate(leaders)
                         if row[0].lower() == canonical.lower()), None)
        rank = (t("stats.rank.position", rank=position, total=len(leaders))
                if position is not None else t("stats.rank.unranked"))
        rows.append(t("stats.rank.row", label=t("stats.metric." + metric),
                      value=format_value(metric, values.get(metric, 0)), rank=rank))
    return t("stats.rank.title", name=canonical) + "\n" + "\n".join(rows)
