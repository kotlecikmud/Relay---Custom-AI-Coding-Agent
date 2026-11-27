"""
Read the string fields of a JSON object that is still being generated.

While a model streams a tool call, its arguments arrive as a growing, unfinished JSON text such as
    {"filepath": "src/app.py", "search_block": "def f():\n    ret
`string_fields()` returns every string value that has started ({"filepath": "src/app.py", "search_block": "def f():\n    ret"})
together with the names of the fields that are already complete, so the UI can show an edit while it is being typed.
Non-string values (numbers, booleans, nested objects) are skipped. Never raises on malformed input.
"""
from __future__ import annotations

from typing import Dict, Set, Tuple

_ESCAPES = {'"': '"', "\\": "\\", "/": "/", "b": "\b", "f": "\f", "n": "\n", "r": "\r", "t": "\t"}


def _read_string(s: str, i: int) -> Tuple[str, int, bool]:
    """s[i] is the opening quote. Returns (decoded text, index after the string or len(s), closed?)."""
    out = []
    n = len(s)
    i += 1
    while i < n:
        ch = s[i]
        if ch == '"':
            return "".join(out), i + 1, True
        if ch != "\\":
            out.append(ch)
            i += 1
            continue
        if i + 1 >= n:                      # lone backslash at the end: the escape is not finished yet
            break
        esc = s[i + 1]
        if esc == "u":
            hexpart = s[i + 2:i + 6]
            if len(hexpart) < 4:
                break
            try:
                code = int(hexpart, 16)
            except ValueError:
                out.append("\\u")
                i += 2
                continue
            i += 6
            if 0xD800 <= code < 0xDC00:     # high surrogate: needs its partner
                if s[i:i + 2] == "\\u" and len(s[i + 2:i + 6]) == 4:
                    try:
                        low = int(s[i + 2:i + 6], 16)
                        if 0xDC00 <= low < 0xE000:
                            code = 0x10000 + ((code - 0xD800) << 10) + (low - 0xDC00)
                            i += 6
                    except ValueError:
                        pass
                elif len(s[i:]) < 6 and (s[i:] == "" or "\\u".startswith(s[i:i + 2])):
                    break                   # the partner has not arrived yet
            out.append(chr(code))
            continue
        out.append(_ESCAPES.get(esc, esc))
        i += 2
    return "".join(out), n, False


def string_fields(text: str) -> Tuple[Dict[str, str], Set[str]]:
    """({field: text so far}, {fields whose closing quote has arrived}) for the top-level object in `text`."""
    fields: Dict[str, str] = {}
    done: Set[str] = set()
    s = text or ""
    n = len(s)
    i = s.find("{")
    if i < 0:
        return fields, done
    i += 1
    while i < n:
        while i < n and s[i] in " \t\r\n,":
            i += 1
        if i >= n or s[i] == "}":
            break
        if s[i] != '"':
            break
        key, i, closed = _read_string(s, i)
        if not closed:
            break
        while i < n and s[i] in " \t\r\n":
            i += 1
        if i >= n or s[i] != ":":
            break
        i += 1
        while i < n and s[i] in " \t\r\n":
            i += 1
        if i >= n:
            break
        if s[i] == '"':
            value, i, closed = _read_string(s, i)
            fields[key] = value
            if closed:
                done.add(key)
            else:
                break
        else:                               # number / true / false / null / object / array: skip it
            depth = 0
            while i < n:
                ch = s[i]
                if ch == '"':
                    _, i, closed = _read_string(s, i)
                    if not closed:
                        break
                    continue
                if ch in "{[":
                    depth += 1
                elif ch in "}]":
                    if depth == 0:
                        break
                    depth -= 1
                elif ch == "," and depth == 0:
                    break
                i += 1
    return fields, done
