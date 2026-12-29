"""Authorization for Telegram backup controls."""


def can_control_backup(update, message, main_chat, group_chat, get_member):
    chat_id = str(message.get("chat", {}).get("id", ""))
    if update.get("channel_post") is message:
        return bool(main_chat and chat_id == str(main_chat))
    if update.get("message") is not message or not group_chat or chat_id != str(group_chat):
        return False
    if message.get("sender_chat"):
        return False
    user_id = message.get("from", {}).get("id")
    if not isinstance(user_id, int) or isinstance(user_id, bool) or user_id <= 0:
        return False
    if not callable(get_member):
        return False
    try:
        response = get_member(str(group_chat), user_id)
    except Exception:
        return False
    if not isinstance(response, dict) or response.get("ok") is not True:
        return False
    member = response.get("result")
    return isinstance(member, dict) and member.get("status") in ("administrator", "creator")
