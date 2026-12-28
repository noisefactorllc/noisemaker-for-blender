"""error_formatter.py -- port of the reference ``shaders/src/lang/error-formatter.js``.

Reference semantics (reference/01-dsl-frontend.md section 9):

- ``parseLocation(msg)``: regex ``/at line (\\d+) col(?:umn)? (\\d+)/``.
- ``extractMessage(msg)``: strips a trailing ``/\\s+at line \\d+ col(?:umn)? \\d+$/``.
- ``formatDslError(source, error, {contextLines=2})``: multi-line caret display
  with the pointer line ``(lineNumWidth+3) spaces + (col-1) spaces + "^-- error here"``.
- ``isDslSyntaxError(error)``.

The lexer reports 1-based columns per UTF-16 code unit (section 1.2), with a tab
counting as ONE column and CR counting as one column of the line. So the caret
column is simply ``errorCol - 1`` characters into the error line as written: the
line is printed verbatim, never tab-expanded, and a tab beside the caret is left
alone. Inserting spaces for tab stops instead would move the caret right of the
character the lexer reported.

Two consequences are handled here:

- Column units are UTF-16 code units but the rendered line is a Python string
  of code points, so the code-unit prefix ``[:col - 1]`` is converted to the
  number of characters it covers (one astral character is two code units but
  one printed character).
- CRLF: the source is split on LF only, which leaves one CR at the end of each
  line. The CR is dropped for display and is never part of the shown text, so
  LF and CRLF programs produce identical carets.

Stdlib only; no Blender imports.
"""

from __future__ import annotations

import re

from .lexer import strip_leading_bom

DEFAULT_CONTEXT_LINES = 2

_LOCATION_RE = re.compile(r"at line (\d+) col(?:umn)? (\d+)")
_TRAILING_LOCATION_RE = re.compile(r"\s+at line \d+ col(?:umn)? \d+$")


def parse_location(message):
    """``{line, col}`` from an ``... at line L col C`` message, or None."""
    match = _LOCATION_RE.search(message or "")
    if not match:
        return None
    return {"line": int(match.group(1)), "col": int(match.group(2))}


def extract_message(message):
    """The message with its trailing `` at line L col C`` location removed."""
    return _TRAILING_LOCATION_RE.sub("", message or "")


def is_dsl_syntax_error(error):
    """``SyntaxError`` carrying a parseable ``at line L col C`` location."""
    return isinstance(error, SyntaxError) and parse_location(str(error)) is not None


def describe_failure(source, error):
    """Caret display for a located ``error``, or None when it has no location.

    Callers keep their existing short message on None, so this is a pure
    decoration of the diagnostic and never raises.
    """
    try:
        if not is_dsl_syntax_error(error):
            return None
        return format_dsl_error(source, error)
    except Exception:
        return None


def _split_lines(source):
    """Lines of ``source`` split on LF only, with a CRLF's trailing CR removed.

    A leading UTF-8 BOM is dropped from the first line so the rendered text
    matches the columns the lexer reports (it strips the same mark).
    """
    lines = []
    for line in (source or "").split("\n"):
        lines.append(line[:-1] if line.endswith("\r") else line)
    if lines:
        lines[0] = strip_leading_bom(lines[0])
    return lines


def display_offset(line, column):
    """Characters of ``line`` covered by the first ``column`` UTF-16 code units.

    ``column`` is 0-based here (``col - 1``). Astral characters count two code
    units in the lexer's columns but occupy one printed character, so the
    result is the index in ``line`` of the character at that column.
    """
    columns = max(0, column)
    units = 0
    for index, ch in enumerate(line):
        if units >= columns:
            return index
        units += 2 if ord(ch) > 0xFFFF else 1
    return len(line)


def format_dsl_error(source, error, context_lines=DEFAULT_CONTEXT_LINES):
    """Render ``error`` against ``source`` as a caret display.

    The pointer line is ``(lineNumWidth + 3)`` spaces, then the error line's
    prefix up to ``col - 1`` code units, then ``^-- error here``.
    """
    message = str(error)
    location = parse_location(message) or {"line": 1, "col": 1}
    core = extract_message(message) or message

    lines = _split_lines(source)

    # Clamp the reported position into the source (EOF / out-of-bounds edges).
    line_no = max(1, min(location["line"], len(lines)) if lines else 1)
    error_line = lines[line_no - 1] if lines else ""
    col = max(1, location["col"])

    last_rendered = min(line_no + context_lines, len(lines)) if lines else line_no
    line_num_width = len(str(max(1, last_rendered)))

    header = "SyntaxError: %s" % core
    pointer = "  --> line %d, column %d" % (location["line"], location["col"])
    gutter = line_num_width + 3

    body = []
    first = max(1, line_no - context_lines)
    for number in range(first, last_rendered + 1):
        body.append("%s | %s" % (str(number).rjust(line_num_width), lines[number - 1]))
        if number == line_no:
            body.append(" " * (gutter + display_offset(error_line, col - 1)) + "^-- error here")

    return "\n".join([header, pointer] + body)
