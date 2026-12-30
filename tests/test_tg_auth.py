import unittest
from pathlib import Path
from unittest import mock

from tests import bot_harness  # noqa: F401
import tg_auth
from tests.bot_harness import load_bot


MAIN = "-100111"
GROUP = "-100222"


class TelegramBackupAuthTests(unittest.TestCase):
    def test_channel_post_is_allowed_only_in_main_channel(self):
        message = {"chat": {"id": MAIN}}
        self.assertTrue(tg_auth.can_control_backup({"channel_post": message}, message, MAIN, GROUP, None))
        self.assertFalse(tg_auth.can_control_backup({"message": message}, message, MAIN, GROUP, None))
        self.assertFalse(tg_auth.can_control_backup({"channel_post": message}, message, "-100333", GROUP, None))

    def test_verified_group_administrators_can_control_backup(self):
        message = {"chat": {"id": GROUP}, "from": {"id": 42}}
        for status in ("administrator", "creator"):
            with self.subTest(status=status):
                lookup = mock.Mock(return_value={"ok": True, "result": {"status": status}})
                self.assertTrue(tg_auth.can_control_backup({"message": message}, message, MAIN, GROUP, lookup))
                lookup.assert_called_once_with(GROUP, 42)

    def test_group_member_or_unidentifiable_sender_is_denied(self):
        message = {"chat": {"id": GROUP}, "from": {"id": 42}}
        lookup = mock.Mock(return_value={"ok": True, "result": {"status": "member"}})
        self.assertFalse(tg_auth.can_control_backup({"message": message}, message, MAIN, GROUP, lookup))
        for sender in ({"chat": {"id": GROUP}}, {"chat": {"id": GROUP}, "sender_chat": {"id": GROUP},
                                                  "from": {"id": 1087968824}}):
            lookup.reset_mock()
            self.assertFalse(tg_auth.can_control_backup({"message": sender}, sender, MAIN, GROUP, lookup))
            lookup.assert_not_called()

    def test_mismatched_chat_or_missing_group_is_denied_without_lookup(self):
        lookup = mock.Mock(return_value={"ok": True, "result": {"status": "creator"}})
        for chat, group in (("-100444", GROUP), (GROUP, "")):
            message = {"chat": {"id": chat}, "from": {"id": 42}}
            self.assertFalse(tg_auth.can_control_backup({"message": message}, message, MAIN, group, lookup))
        lookup.assert_not_called()

    def test_unavailable_or_malformed_member_lookup_fails_closed(self):
        message = {"chat": {"id": GROUP}, "from": {"id": 42}}
        for result in (None, {}, {"ok": False}, {"ok": True}, {"ok": True, "result": "admin"}):
            with self.subTest(result=result):
                self.assertFalse(tg_auth.can_control_backup(
                    {"message": message}, message, MAIN, GROUP, lambda chat, user: result))
        self.assertFalse(tg_auth.can_control_backup(
            {"message": message}, message, MAIN, GROUP,
            lambda chat, user: (_ for _ in ()).throw(RuntimeError("offline"))))

    def test_bot_denies_deprecated_admin_id_in_private_main_chat(self):
        bot = load_bot()
        bot.ADMIN_IDS = {"42"}  # An old deployment may still have this setting.
        message = {"chat": {"id": MAIN}, "from": {"id": 42}, "text": "/backup", "date": 1_000_000}
        with mock.patch.object(bot.time, "time", return_value=1_000_000), \
                mock.patch.object(bot, "request_backup") as backup, \
                mock.patch.object(bot, "tg_send"):
            bot.handle_tg({"message": message}, message)
        backup.assert_not_called()

    def test_non_admin_is_denied_for_backup_and_cancel(self):
        message = {"chat": {"id": GROUP}, "from": {"id": 42, "first_name": "Steve"},
                   "text": "/backup", "date": 1_000_000}
        lookup = mock.Mock(return_value={"ok": True, "result": {"status": "member"}})
        self.assertFalse(tg_auth.can_control_backup(
            {"message": message}, message, MAIN, GROUP, lookup))
        lookup.assert_called_once_with(GROUP, 42)

        bot = load_bot()
        bot.EXTRA_CHAT = GROUP
        bot.ALLOWED_CHATS.add(GROUP)
        with mock.patch.object(bot.time, "time", return_value=1_000_000), \
                mock.patch.object(bot, "tg_api", return_value={
                    "ok": True, "result": {"status": "member"}}) as api, \
                mock.patch.object(bot, "request_backup") as backup, \
                mock.patch.object(bot, "cancel_backup") as cancel, \
                mock.patch.object(bot, "tg_send") as send:
            bot.handle_tg({"message": message}, message)
            message["text"] = "/cancel"
            bot.handle_tg({"message": message}, message)
        self.assertEqual(api.call_count, 2)
        backup.assert_not_called()
        cancel.assert_not_called()
        self.assertEqual(send.call_count, 2)

    def test_anonymous_admin_is_denied_without_member_lookup(self):
        message = {"chat": {"id": GROUP}, "sender_chat": {"id": GROUP},
                   "from": {"id": 1087968824, "first_name": "Group"},
                   "text": "/backup", "date": 1_000_000}
        lookup = mock.Mock(return_value={"ok": True, "result": {"status": "administrator"}})
        self.assertFalse(tg_auth.can_control_backup(
            {"message": message}, message, MAIN, GROUP, lookup))
        lookup.assert_not_called()

        bot = load_bot()
        bot.EXTRA_CHAT = GROUP
        bot.ALLOWED_CHATS.add(GROUP)
        with mock.patch.object(bot.time, "time", return_value=1_000_000), \
                mock.patch.object(bot, "tg_api", return_value={
                    "ok": True, "result": {"status": "administrator"}}) as api, \
                mock.patch.object(bot, "request_backup") as backup, \
                mock.patch.object(bot, "tg_send"):
            bot.handle_tg({"message": message}, message)
        api.assert_not_called()
        backup.assert_not_called()

    def test_wrong_chat_is_denied_without_member_lookup(self):
        other = "-100999"
        message = {"chat": {"id": other}, "from": {"id": 42, "first_name": "Steve"},
                   "text": "/backup", "date": 1_000_000}
        lookup = mock.Mock(return_value={"ok": True, "result": {"status": "creator"}})
        self.assertFalse(tg_auth.can_control_backup(
            {"message": message}, message, MAIN, GROUP, lookup))
        self.assertFalse(tg_auth.can_control_backup(
            {"channel_post": message}, message, MAIN, GROUP, lookup))
        lookup.assert_not_called()

        bot = load_bot()
        bot.EXTRA_CHAT = GROUP
        bot.ALLOWED_CHATS.add(GROUP)
        with mock.patch.object(bot.time, "time", return_value=1_000_000), \
                mock.patch.object(bot, "request_backup") as backup, \
                mock.patch.object(bot, "tg_send") as send:
            bot.handle_tg({"message": message}, message)
        backup.assert_not_called()
        send.assert_not_called()

    def test_bot_allows_verified_group_admin_for_backup_and_cancel(self):
        bot = load_bot()
        bot.EXTRA_CHAT = GROUP
        bot.ALLOWED_CHATS.add(GROUP)
        message = {"chat": {"id": GROUP}, "from": {"id": 42, "first_name": "Alaa"},
                   "text": "/backup", "date": 1_000_000}
        with mock.patch.object(bot.time, "time", return_value=1_000_000), \
                mock.patch.object(bot, "tg_api", return_value={
                    "ok": True, "result": {"status": "administrator"}}) as api, \
                mock.patch.object(bot, "request_backup", return_value="accepted") as backup, \
                mock.patch.object(bot, "cancel_backup", return_value=True) as cancel, \
                mock.patch.object(bot, "tg_send"):
            bot.handle_tg({"message": message}, message)
            message["text"] = "/cancel"
            bot.handle_tg({"message": message}, message)
        self.assertEqual(api.call_count, 2)
        backup.assert_called_once_with("Alaa")
        cancel.assert_called_once_with("Alaa")

    def test_missing_backup_tools_reply_to_verified_admin(self):
        bot = load_bot()
        bot.TEXTS_FILE = str(Path(__file__).resolve().parents[1] / "language" / "en" / "texts.json")
        bot.EXTRA_CHAT = GROUP
        bot.ALLOWED_CHATS.add(GROUP)
        message = {"chat": {"id": GROUP}, "from": {"id": 42, "first_name": "Alaa"},
                   "text": "/backup", "date": 1_000_000}
        with mock.patch.object(bot.time, "time", return_value=1_000_000), \
                mock.patch.object(bot, "tg_api", return_value={
                    "ok": True, "result": {"status": "administrator"}}), \
                mock.patch.object(bot, "request_backup", return_value="missing_tools"), \
                mock.patch.object(bot, "tg_send") as send:
            bot.handle_tg({"message": message}, message)
        self.assertIn("p7zip-full", send.call_args.args[0])
        self.assertNotIn("gnupg", send.call_args.args[0])
        self.assertEqual(send.call_args.args[1], GROUP)


if __name__ == "__main__":
    unittest.main()
