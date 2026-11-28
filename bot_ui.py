"""Pure helpers for Bouloulou's Telegram leaderboard interface."""

TOP_CATEGORIES = (
    "deaths", "total_kills", "mob_kills", "playtime_ticks",
    "diamonds", "mined", "debris", "crafted", "picked_up",
    "distance_cm", "jumps",
)


def menu_text(t):
    """Prefer the refreshed menu layout; fall back to older installs."""
    value = t("menu.text.v2")
    if value and value != "menu.text.v2":
        return value
    return t("menu.text")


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
