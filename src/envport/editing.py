"""Change one key in a dotenv file while keeping every other byte as it was."""

import re

from .safety import OpsError, dotenv

KEY = re.compile(r"[A-Za-z_][A-Za-z0-9_]*\Z")
# Characters that dotenv readers (phpdotenv, python-dotenv, Node dotenv) all take
# literally without quotes. Anything else is single-quoted, which those readers
# also treat literally: no escapes and no ${...} interpolation.
PLAIN = re.compile(r"[A-Za-z0-9_./:@+=,-]*\Z")
BOM = "﻿"


def encode(value):
    if not isinstance(value, str) or any(ord(c) < 32 or ord(c) == 127 for c in value):
        raise OpsError("UNSUPPORTED_VALUE", "Values cannot contain line breaks or control characters.")
    if PLAIN.match(value):
        return value
    if "'" in value or value.endswith("\\"):
        raise OpsError("UNSUPPORTED_VALUE",
                       "This value needs quoting that dotenv readers handle differently; edit the file directly.")
    return "'" + value + "'"


def set_value(data, key, value):
    """Return (new bytes, action) where action is "add", "update" or "unchanged"."""
    if not isinstance(key, str) or not KEY.match(key):
        raise OpsError("INVALID_KEY", "Keys use letters, numbers and underscores, and cannot start with a number.")
    spans = {}
    current = dotenv(data, spans)
    if current.get(key) == value:
        return data, "unchanged"
    text = data.decode("utf-8-sig")
    bom = BOM if data.startswith(BOM.encode()) else ""
    lines = text.splitlines(True)
    newline = "\r\n" if "\r\n" in text else "\n"
    if key in spans:
        start, end = spans[key]
        prefix = "export " if re.match(r"\s*export\s", lines[start]) else ""
        ending = lines[end - 1][len(lines[end - 1].rstrip("\r\n")):]
        lines[start:end] = [prefix + key + "=" + encode(value) + ending]
        action = "update"
    else:
        if lines and not lines[-1].endswith(("\n", "\r")):
            lines[-1] += newline
        lines.append(key + "=" + encode(value) + newline)
        action = "add"
    updated = (bom + "".join(lines)).encode("utf-8")
    # Never write a file whose meaning differs from what was asked for.
    expected = dict(current, **{key: value})
    if dotenv(updated) != expected:
        raise OpsError("UNSUPPORTED_VALUE", "The value could not be written safely; edit the file directly.")
    return updated, action
