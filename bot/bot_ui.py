"""Pure helpers for Bouloulou's Telegram leaderboard interface."""

TOP_CATEGORIES = (
    "deaths", "total_kills", "mob_kills", "playtime_ticks",
    "diamonds", "mined", "debris", "crafted", "picked_up",
    "distance_cm", "jumps",
)


def menu_text(raw, format_template):
    """Prefer the refreshed menu template, fill its placeholders, and fall back to older installs."""
    value = raw("menu.text.v2")
    if not value or value == "menu.text.v2":
        value = raw("menu.text") or "menu.text"
    return format_template(value)


ACTOR_KEYS = {
    "deaths": "stats.actor.deaths",
    "total_kills": "stats.actor.total_kills",
    "mob_kills": "stats.actor.mob_kills",
    "player_kills": "stats.actor.player_kills",
    "playtime_ticks": "stats.actor.playtime_ticks",
    "diamonds": "stats.actor.diamonds",
    "mined": "stats.actor.mined",
    "debris": "stats.actor.debris",
    "crafted": "stats.actor.crafted",
    "picked_up": "stats.actor.picked_up",
    "distance_cm": "stats.actor.distance_cm",
    "jumps": "stats.actor.jumps",
}


def actor_label(from_user, fallback=""):
    """Return '@username' when available, otherwise the Telegram first name."""
    if not isinstance(from_user, dict):
        return fallback
    username = from_user.get("username")
    if username:
        return "@" + str(username)
    return from_user.get("first_name") or fallback


def attribution_key(metric):
    return ACTOR_KEYS.get(metric, "stats.actor.general")


def top_callback(metric, page=1):
    return f"top:{metric}:{page}"


def parse_top_callback(data):
    """Return (kind, metric, page) for a /top callback, or None when invalid."""
    if data == "top:menu":
        return "menu", None, None
    parts = data.split(":")
    if len(parts) != 3 or parts[0] != "top":
        return None
    metric = parts[1]
    if metric not in TOP_CATEGORIES:
        return None
    try:
        page = int(parts[2])
    except ValueError:
        return None
    if page < 1:
        return None
    return "category", metric, page


def top_category_buttons(t):
    """Build the category chooser; t(key) resolves a translation key."""
    buttons = [
        {"text": t("stats.metric." + metric), "callback_data": top_callback(metric)}
        for metric in TOP_CATEGORIES
    ]
    return [buttons[i:i + 2] for i in range(0, len(buttons), 2)]


def top_page_buttons(t, metric, page, total_pages):
    """Build navigation for one leaderboard page."""
    row = []
    if page > 1:
        row.append({"text": t("stats.top.prev"),
                    "callback_data": top_callback(metric, page - 1)})
    row.append({"text": t("stats.top.categories"), "callback_data": "top:menu"})
    if page < total_pages:
        row.append({"text": t("stats.top.next"),
                    "callback_data": top_callback(metric, page + 1)})
    return [row]


def player_page_buttons(t, page, total_pages):
    row = []
    if page > 1:
        row.append({"text": t("stats.top.prev"), "callback_data": f"players:{page - 1}"})
    if page < total_pages:
        row.append({"text": t("stats.top.next"), "callback_data": f"players:{page + 1}"})
    return [row] if row else []
