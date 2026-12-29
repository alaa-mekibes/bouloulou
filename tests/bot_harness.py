"""Load the root-installed bot without contacting Docker or Telegram."""
import importlib.util
import sys
import types
from pathlib import Path
from unittest import mock

BOT_DIR = Path(__file__).resolve().parents[1] / "bot"
if str(BOT_DIR) not in sys.path:
    sys.path.insert(0, str(BOT_DIR))

import bot_config


def load_bot():
    path = BOT_DIR / "bouloulou.py"
    spec = importlib.util.spec_from_file_location("bouloulou_test_instance", path)
    module = importlib.util.module_from_spec(spec)
    with mock.patch.object(bot_config, "load_env", return_value={
        "BOT_TOKEN": "123:test-token", "CHAT_ID": "-100111",
    }):
        if sys.platform == "win32":
            with mock.patch.dict(sys.modules, {"fcntl": types.SimpleNamespace()}):
                spec.loader.exec_module(module)
        else:
            spec.loader.exec_module(module)
    return module
