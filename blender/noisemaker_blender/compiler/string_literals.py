"""Helpers for the DSL string fields that opt into escape decoding."""

import json
import re


def decode_json_string_literal_content(raw):
    """Decode JSON escapes while preserving legacy unknown escapes."""
    try:
        return json.loads('"%s"' % raw)
    except (json.JSONDecodeError, UnicodeDecodeError):
        decoded = []
        escapes = {
            "'": "'",
            '"': '"',
            "\\": "\\",
            "n": "\n",
            "r": "\r",
            "t": "\t",
            "b": "\b",
            "f": "\f",
            "v": "\v",
            "0": "\0",
        }
        i = 0
        while i < len(raw):
            if raw[i] != "\\" or i + 1 >= len(raw):
                decoded.append(raw[i])
                i += 1
                continue
            next_char = raw[i + 1]
            if next_char == "u":
                unit, i = _read_unicode_escape(raw, i)
                if unit is not None:
                    decoded.append(unit)
                    continue
            decoded.append(escapes.get(next_char, "\\" + next_char))
            i += 2
        return "".join(decoded)


_HEX4 = re.compile(r"[0-9A-Fa-f]{4}\Z")


def _hex4(text):
    """Return the code point of a bare four-digit ASCII hex run, else ``None``.

    ``int(text, 16)`` is deliberately not used: it also accepts a leading
    ``+``/``-``, underscores and non-ASCII decimal digits, which the canonical
    lexer treats as ordinary text rather than as a ``\\uXXXX`` escape.
    """
    if len(text) != 4 or _HEX4.match(text) is None:
        return None
    return int(text, 16)


def _read_unicode_escape(raw, start):
    """Decode a ``\\uXXXX`` escape (plus a trailing low surrogate) at ``start``.

    Returns ``(text_or_None, next_index)``; ``None`` means the escape is
    malformed and must be left untouched by the caller.
    """
    code = _hex4(raw[start + 2:start + 6])
    if code is None:
        return None, start
    i = start + 6
    if 0xDC00 <= code <= 0xDFFF:
        return chr(code), i
    if not 0xD800 <= code <= 0xDBFF:
        return chr(code), i
    low = _hex4(raw[i + 2:i + 6]) if raw[i:i + 2] == "\\u" else None
    if low is not None and 0xDC00 <= low <= 0xDFFF:
        code = 0x10000 + ((code - 0xD800) << 10) + (low - 0xDC00)
        i += 6
    return chr(code), i
