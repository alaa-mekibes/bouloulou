"""Fake-player rule validation and editing for the bot and manager."""

import json
import os
import re
import stat as stat_module
import sys
import tempfile


KINDS = ("names", "prefixes", "suffixes", "patterns")
DEFAULT_RULES = {
    "_help": (
        "A name is fake if it matches ANY rule below (case-insensitive). "
        "names = exact names; prefixes = start of the name; suffixes = end of the name; "
        "patterns = regular expressions (in JSON write a backslash twice, e.g. \\d). "
        "Edits are picked up automatically within a few seconds."
    ),
    **{kind: [] for kind in KINDS},
}


def _entries(data, kind):
    entries = data.get(kind, [])
    if isinstance(entries, str):
        entries = [entries]
    if not isinstance(entries, list) or any(
        not isinstance(value, str) or not value.strip() for value in entries
    ):
        raise ValueError(f"{kind} must contain non-empty strings")
    return [value.strip() for value in entries]


def compile_rules(data):
    if not isinstance(data, dict):
        raise ValueError("rules must be a JSON object")
    values = {kind: _entries(data, kind) for kind in KINDS}
    try:
        patterns = tuple(re.compile(value, re.IGNORECASE) for value in values["patterns"])
    except re.error as exc:
        raise ValueError(f"invalid pattern: {exc}") from exc
    return {
        "names": frozenset(value.casefold() for value in values["names"]),
        "prefixes": tuple(value.casefold() for value in values["prefixes"]),
        "suffixes": tuple(value.casefold() for value in values["suffixes"]),
        "patterns": patterns,
    }


def read_rules(path):
    if os.path.islink(path):
        raise ValueError("rules file must not be a symlink")
    try:
        with open(path, encoding="utf-8") as stream:
            data = json.load(stream)
    except FileNotFoundError:
        data = dict(DEFAULT_RULES)
    except json.JSONDecodeError as exc:
        raise ValueError(f"invalid JSON: {exc}") from exc
    compile_rules(data)
    return data


def edit_rule(path, kind, operation, value):
    if kind not in KINDS or operation not in ("add", "remove"):
        raise ValueError("invalid rule kind or operation")
    if not isinstance(value, str) or not value.strip():
        raise ValueError("rule must not be empty")
    value = value.strip()
    if len(value) > 256:
        raise ValueError("rule is too long")
    if kind == "patterns":
        try:
            re.compile(value)
        except re.error as exc:
            raise ValueError(f"invalid pattern: {exc}") from exc
    data = read_rules(path)
    entries = _entries(data, kind)
    target = value if kind == "patterns" else value.casefold()
    index = next((i for i, item in enumerate(entries)
                  if (item if kind == "patterns" else item.casefold()) == target), None)
    if operation == "add":
        if index is not None:
            return False
        entries.append(value)
    else:
        if index is None:
            return False
        del entries[index]
    data[kind] = entries
    compile_rules(data)
    if os.path.islink(path):
        raise ValueError("rules file must not be a symlink")
    try:
        mode = stat_module.S_IMODE(os.stat(path).st_mode)
    except FileNotFoundError:
        mode = 0o600
    directory = os.path.dirname(os.path.abspath(path))
    fd, temp_path = tempfile.mkstemp(prefix=".fake_players.", suffix=".tmp", dir=directory)
    try:
        os.fchmod(fd, mode)
        with os.fdopen(fd, "w", encoding="utf-8") as stream:
            json.dump(data, stream, ensure_ascii=False, indent=2)
            stream.write("\n")
            stream.flush()
            os.fsync(stream.fileno())
        os.replace(temp_path, path)
    finally:
        if os.path.exists(temp_path):
            os.unlink(temp_path)
    return True


def public_rules(path):
    data = read_rules(path)
    return {kind: _entries(data, kind) for kind in KINDS}


def main(argv=None):
    argv = sys.argv[1:] if argv is None else argv
    try:
        if len(argv) == 2 and argv[0] == "list":
            data = read_rules(argv[1])
            for kind in KINDS:
                print(f"{kind}:")
                for entry in _entries(data, kind):
                    print(f"  {entry}")
            return 0
        if len(argv) == 3 and argv[0] in ("add", "remove"):
            changed = edit_rule(argv[1], argv[2], argv[0], sys.stdin.readline().rstrip("\n"))
            print("Rule updated." if changed else "No change.")
            return 0
        raise ValueError("usage: fake_players.py list PATH | add|remove PATH KIND (rule on stdin)")
    except (OSError, ValueError) as exc:
        print(f"[-] {exc}", file=sys.stderr)
        return 1


if __name__ == "__main__":
    sys.exit(main())
