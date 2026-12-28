#!/usr/bin/env python3
"""Caret alignment on tabbed LF/CRLF lines for the diagnostic error formatter.

Reference: reference/01-dsl-frontend.md section 9 (``error-formatter.js``) and
section 1.2 -- the pointer line is ``(lineNumWidth+3) spaces + (col-1) spaces +
"^-- error here"``, the lexer's columns are 1-based per UTF-16 code unit, and a
tab is ONE column. The error line is therefore printed verbatim (no tab-stop
expansion): the caret index in the rendered line is ``gutter + (col-1)`` code
units converted to printed characters, so it sits exactly under the reported
character on both LF and CRLF input.

Stdlib only, offline, no Blender imports.
"""

import sys
import unittest
from pathlib import Path

sys.path.insert(0, str(Path(__file__).resolve().parents[1] / "blender"))

from noisemaker_blender.compiler import compile  # noqa: E402
from noisemaker_blender.compiler.error_formatter import (  # noqa: E402
    describe_failure,
    display_offset,
    extract_message,
    format_dsl_error,
    parse_location,
)
from noisemaker_blender.compiler.lexer import lex  # noqa: E402


def compile_error(source):
    """The SyntaxError raised by ``compile`` for ``source`` (test helper)."""
    try:
        compile(source)
    except SyntaxError as error:
        return error
    raise AssertionError("expected a syntax error for %r" % source)


def rendered_lines(text):
    return text.split("\n")


def source_line(text, number):
    for line in rendered_lines(text):
        if " | " in line and line.split(" | ")[0].strip() == str(number):
            return line
    raise AssertionError("line %d not rendered in %r" % (number, text))


def pointer_line(text):
    for line in rendered_lines(text):
        if line.lstrip(" ").startswith("^-- error here"):
            return line
    raise AssertionError("no pointer line in %r" % text)


def caret_column(text):
    return pointer_line(text).index("^")


def units(text):
    """UTF-16 code units of ``text`` (an oracle independent of the formatter)."""
    return len(text.encode("utf-16-le")) // 2


def char_index_for_units(line, count):
    """Smallest character index whose code-unit prefix covers ``count`` units."""
    for index in range(len(line) + 1):
        if units(line[:index]) >= count:
            return index
    return len(line)


class TabCaretAlignmentTests(unittest.TestCase):
    def test_leading_tab_lf_caret_under_character(self):
        src = "search synth\n\tnoise(@)\nrender(o0)\n"
        error = compile_error(src)
        self.assertEqual({"line": 2, "col": 8}, parse_location(str(error)))
        text = format_dsl_error(src, error)
        rendered = source_line(text, 2)
        # The line is printed verbatim: the tab is NOT expanded to a tab stop.
        self.assertEqual("2 | \tnoise(@)", rendered)
        self.assertEqual(4 + 7, caret_column(text))
        self.assertEqual("@", rendered[caret_column(text)])

    def test_leading_tab_crlf_matches_lf(self):
        lf = "search synth\n\tnoise(@)\nrender(o0)\n"
        crlf = lf.replace("\n", "\r\n")
        a = format_dsl_error(lf, compile_error(lf))
        b = format_dsl_error(crlf, compile_error(crlf))
        self.assertEqual(a, b)
        self.assertNotIn("\r", b)
        self.assertEqual(11, caret_column(b))

    def test_inline_tab_after_text_holds_one_column(self):
        src = "search synth\nnoise\t(@)\n"
        error = compile_error(src)
        self.assertEqual({"line": 2, "col": 8}, parse_location(str(error)))
        text = format_dsl_error(src, error)
        rendered = source_line(text, 2)
        self.assertEqual("2 | noise\t(@)", rendered)
        self.assertEqual(4 + 7, caret_column(text))
        self.assertEqual("@", rendered[caret_column(text)])

    def test_multiple_tabs_accumulate_one_column_each(self):
        src = "search synth\n\t\t  %\n"
        error = compile_error(src)
        self.assertEqual({"line": 2, "col": 5}, parse_location(str(error)))
        text = format_dsl_error(src, error)
        rendered = source_line(text, 2)
        self.assertEqual("2 | \t\t  %", rendered)
        self.assertEqual(4 + 4, caret_column(text))
        self.assertEqual("%", rendered[caret_column(text)])

    def test_reported_line_and_column_are_one_based_on_tabbed_crlf_line(self):
        src = "search synth\r\n\tnoise(@)\r\nrender(o0)\r\n"
        error = compile_error(src)
        self.assertEqual({"line": 2, "col": 8}, parse_location(str(error)))
        text = format_dsl_error(src, error)
        self.assertIn("  --> line 2, column 8", text)
        self.assertEqual("@", source_line(text, 2)[caret_column(text)])

    def test_two_leading_tabs_lf_and_crlf(self):
        lf = "search synth\n\t\tnoise(@)\n"
        for src in (lf, lf.replace("\n", "\r\n")):
            error = compile_error(src)
            self.assertEqual({"line": 2, "col": 9}, parse_location(str(error)))
            text = format_dsl_error(src, error)
            rendered = source_line(text, 2)
            self.assertEqual("2 | \t\tnoise(@)", rendered)
            self.assertEqual(4 + 8, caret_column(text))
            self.assertEqual("@", rendered[caret_column(text)])

    def test_astral_prefix_is_utf16_units_not_code_points(self):
        # The lexer counts UTF-16 units; the printed line holds one code point.
        line = "noise('\U0001F600') @"
        src = "search synth\n" + line + "\n"
        error = compile_error(src)
        col = parse_location(str(error))["col"]
        self.assertEqual(units(line[: line.index("@")]) + 1, col)
        self.assertEqual(13, col)
        text = format_dsl_error(src, error)
        rendered = source_line(text, 2)
        self.assertEqual(4 + char_index_for_units(line, col - 1), caret_column(text))
        self.assertEqual(4 + 11, caret_column(text))
        self.assertEqual("@", rendered[caret_column(text)])

    def test_lexer_reports_same_line_and_column_for_lf_and_crlf(self):
        lf = "search synth\n\tnoise(o0)\nX\n"
        crlf = lf.replace("\n", "\r\n")
        pick = lambda toks: [(t["type"], t["line"], t["col"]) for t in toks]  # noqa: E731
        self.assertEqual(pick(lex(lf)), pick(lex(crlf)))
        last = lex(crlf)[-1]
        self.assertEqual(("EOF", 4, 1), (last["type"], last["line"], last["col"]))
        # A tab advances the column by exactly one.
        self.assertEqual(2, lex("\tX")[0]["col"])

    def test_error_on_later_tabbed_line_under_two_tabs(self):
        lf = "search synth\n\tnoise(o0)\n\t\tbad bad\n"
        for src in (lf, lf.replace("\n", "\r\n")):
            error = compile_error(src)
            self.assertEqual({"line": 3, "col": 7}, parse_location(str(error)))
            text = format_dsl_error(src, error)
            rendered = source_line(text, 3)
            self.assertEqual("3 | \t\tbad bad", rendered)
            self.assertEqual(4 + 6, caret_column(text))
            self.assertEqual("b", rendered[caret_column(text)])
            self.assertEqual("bad", rendered[caret_column(text):])

    def test_two_digit_gutter_shifts_caret_by_one(self):
        src = "\n" * 8 + "\tnoise(o0)\n" + "\tnoise(@)\n"
        error = compile_error(src)
        self.assertEqual({"line": 10, "col": 8}, parse_location(str(error)))
        text = format_dsl_error(src, error)
        self.assertIn("10 | \tnoise(@)", text)
        # lineNumWidth is 2 ("12"), so the gutter is 5, not 4.
        self.assertEqual(5 + 7, caret_column(text))
        self.assertEqual("@", source_line(text, 10)[caret_column(text)])


class MatrixTests(unittest.TestCase):
    """Every caret sits on the offending character, LF and CRLF alike."""

    LINES = ("\tX", "\t\tX", "a\tX", "ab\tX", "abcd\tX", " \t X", "\t a\t\tX")

    def test_caret_tracks_reported_column(self):
        for line in self.LINES:
            col = line.index("X") + 1
            want = 4 + char_index_for_units(line, col - 1)
            for ending in ("\n", "\r\n"):
                src = "search synth" + ending + line + ending
                error = SyntaxError("boom at line 2 col %d" % col)
                text = format_dsl_error(src, error)
                rendered = source_line(text, 2)
                self.assertEqual(line, rendered.split(" | ", 1)[1])
                self.assertEqual(want, caret_column(text), (line, ending))
                self.assertNotIn("\r", pointer_line(text))
                self.assertEqual("X", rendered[caret_column(text)], (line, ending))


class OutOfBoundsTests(unittest.TestCase):
    def test_column_past_line_end_clamps_to_line_end(self):
        src = "search synth\nnoise()\n"
        text = format_dsl_error(src, SyntaxError("boom at line 2 col 99"))
        rendered = source_line(text, 2)
        self.assertEqual("2 | noise()", rendered)
        self.assertEqual(4 + 7, caret_column(text))
        self.assertEqual(len(rendered), caret_column(text))
        self.assertIn("  --> line 2, column 99", text)

    def test_column_past_line_end_on_tabbed_crlf_line(self):
        src = "search synth\r\n\tnoise()\r\n"
        text = format_dsl_error(src, SyntaxError("boom at line 2 col 99"))
        rendered = source_line(text, 2)
        self.assertEqual("2 | \tnoise()", rendered)
        self.assertEqual(len(rendered), caret_column(text))

    def test_line_past_eof_clamps_to_last_line(self):
        src = "search synth\n"
        text = format_dsl_error(src, SyntaxError("boom at line 7 col 3"))
        self.assertIn("  --> line 7, column 3", text)
        self.assertEqual("2 | ", rendered_lines(text)[-2])
        self.assertTrue(pointer_line(text).startswith("    ^-- error here"))

    def test_trailing_newline_eof_position_renders_empty_line(self):
        src = "search synth\r\n\tnoise()\r\n"
        text = format_dsl_error(src, SyntaxError("boom at line 3 col 1"))
        self.assertEqual("3 | ", source_line(text, 3))
        self.assertEqual(4, caret_column(text))

    def test_empty_source_still_renders_pointer(self):
        text = format_dsl_error("", SyntaxError("boom at line 1 col 1"))
        self.assertEqual("1 | ", rendered_lines(text)[2])
        self.assertEqual(4, caret_column(text))

    def test_parse_location_and_extract_message(self):
        self.assertEqual({"line": 3, "col": 12}, parse_location("bad at line 3 col 12"))
        self.assertEqual({"line": 3, "col": 12}, parse_location("bad at line 3 column 12"))
        self.assertIsNone(parse_location("no position"))
        self.assertEqual("bad", extract_message("bad at line 3 col 12"))

    def test_display_offset_counts_tabs_as_one_and_astral_as_one(self):
        self.assertEqual(2, display_offset("\t\tX", 2))
        self.assertEqual(1, display_offset("\U0001F600X", 2))
        self.assertEqual(3, display_offset("abc", 99))


class ShippingPathTests(unittest.TestCase):
    """``describe_failure`` is the bake error path's decoration seam."""

    def test_tabbed_crlf_compile_error_gets_aligned_caret(self):
        src = "search synth\r\n\tnoise(@)\r\n"
        error = compile_error(src)
        message = describe_failure(src, error) or ("DSL error: %s" % error)
        lines = message.split("\n")
        self.assertEqual("SyntaxError: Unexpected character '@'", lines[0])
        self.assertIn("  --> line 2, column 8", message)
        self.assertEqual("2 | \tnoise(@)", source_line(message, 2))
        self.assertEqual("@", source_line(message, 2)[caret_column(message)])

    def test_lf_and_crlf_produce_identical_diagnostics(self):
        lf = "search synth\n\tnoise(@)\n"
        self.assertEqual(describe_failure(lf, compile_error(lf)),
                         describe_failure(lf.replace("\n", "\r\n"),
                                          compile_error(lf.replace("\n", "\r\n"))))

    def test_unlocated_error_falls_back_to_short_message(self):
        self.assertIsNone(describe_failure("x", ValueError("no position")))
        self.assertIsNone(describe_failure("x", SyntaxError("plain")))


if __name__ == "__main__":
    unittest.main()
