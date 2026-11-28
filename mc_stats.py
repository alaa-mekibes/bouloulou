#!/usr/bin/env python3
"""Read vanilla Minecraft Java stats and turn them into Bouloulou leaderboards."""

import json
import os
from datetime import date, timedelta
from pathlib import Path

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
    except (OSError, ValueError):
        return default


def _as_int(value):
    if isinstance(value, bool) or not isinstance(value, (int, float)):
        return 0
    return int(value)


def _sum_values(mapping):
    if not isinstance(mapping, dict):
        return 0
    return sum(_as_int(v) for v in mapping.values())


def _player_from_file(payload):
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
        "playtime_ticks": _as_int(custom.get("minecraft:play_time")),
        "distance_cm": sum(_as_int(custom.get(k)) for k in _DISTANCE_KEYS),
        "mined": _sum_values(mined),
        "diamonds": _as_int(mined.get("minecraft:diamond_ore")) +
                    _as_int(mined.get("minecraft:deepslate_diamond_ore")),
        "debris": _as_int(mined.get("minecraft:ancient_debris")),
        "crafted": _sum_values(crafted),
        "picked_up": _sum_values(picked_up),
        "jumps": _as_int(custom.get("minecraft:jump")),
    }


def load_player_stats(stats_dir, usercache_path):
    """Return {player name: {metric: value}} from a world's stats folder."""
    names = {}
    for entry in _load_json(usercache_path, []):
        if not isinstance(entry, dict):
            continue
        uuid, name = entry.get("uuid"), entry.get("name")
        if isinstance(uuid, str) and isinstance(name, str) and name:
            names[uuid.lower()] = name

    result = {}
    try:
        filenames = os.listdir(stats_dir)
    except OSError:
        return result

    for filename in filenames:
        if not filename.endswith(".json"):
            continue
        name = names.get(filename[:-5].lower())
        if not name:
            continue
        payload = _load_json(os.path.join(stats_dir, filename), None)
        if not isinstance(payload, dict):
            continue
        totals = result.setdefault(name, {metric: 0 for metric in METRICS})
        values = _player_from_file(payload)
        for metric in METRICS:
            totals[metric] += values[metric]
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


def weekly_delta(current, previous):
    """Per-player metric increases since a previous snapshot."""
    result = {}
    for name, values in current.items():
        if not isinstance(values, dict):
            continue
        old = previous.get(name, {})
        if not isinstance(old, dict):
            old = {}
        changes = {}
        for metric in METRICS:
            now = _as_int(values.get(metric))
            before = _as_int(old.get(metric))
            if now > before:
                changes[metric] = now - before
        if changes:
            result[name] = changes
    return result


def write_snapshot(history_dir, data, day):
    """Write a dated snapshot and return its path."""
    date.fromisoformat(day)  # reject anything that is not a real YYYY-MM-DD date
    os.makedirs(history_dir, exist_ok=True)
    path = Path(history_dir) / f"{day}.json"
    tmp = path.with_suffix(".json.tmp")
    with open(tmp, "w", encoding="utf-8") as f:
        json.dump(data, f, ensure_ascii=False, indent=2)
    os.replace(tmp, path)
    return path


def read_snapshot(history_dir, day):
    data = _load_json(os.path.join(history_dir, f"{day}.json"), None)
    return data if isinstance(data, dict) else None


def snapshot_for_week(history_dir, today):
    """Return (day, data) for the newest snapshot at least 7 days old."""
    try:
        target = date.fromisoformat(today) - timedelta(days=7)
        filenames = os.listdir(history_dir)
    except (ValueError, OSError):
        return None, None

    candidates = []
    for filename in filenames:
        if not filename.endswith(".json"):
            continue
        try:
            day = date.fromisoformat(filename[:-5])
        except ValueError:
            continue
        if day <= target:
            candidates.append(day)

    if not candidates:
        return None, None
    best = max(candidates).isoformat()
    return best, read_snapshot(history_dir, best)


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
        return t("stats.top.empty", metric=label)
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
    body = "\n".join(
        t("stats.profile.row", label=t("stats.metric." + metric),
          value=format_value(metric, values.get(metric, 0)))
        for metric in METRICS
    )
    return t("stats.profile.title", name=canonical) + "\n" + body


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


def render_weekly(data, history_dir, today, t):
    """Render gains since the newest snapshot at least seven days old."""
    day, previous = snapshot_for_week(history_dir, today)
    if previous is None:
        return t("stats.week.none")

    rows = [(name, metric, value)
            for name, changes in weekly_delta(data, previous).items()
            for metric, value in changes.items()]
    rows.sort(key=lambda row: (-row[2], row[0].lower(), row[1]))
    rows = rows[:10]
    if not rows:
        return t("stats.week.empty", day=day)

    body = "\n".join(
        t("stats.week.row", name=name, label=t("stats.metric." + metric),
          value=format_value(metric, value))
        for name, metric, value in rows
    )
    return t("stats.week.title", day=day) + "\n" + body
