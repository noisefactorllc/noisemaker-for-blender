#!/usr/bin/env python3
"""Parity tests: 2.x DSL lexer string literals (escapes, triple quotes, L002).

Mirrors the reference lexer contract in ``shaders/src/lang/lexer.js`` rules 15/16:

* ``"..."`` / ``'...'`` lex as STRING with the delimiters stripped, backslash
  escapes are *not* decoded (``\\n`` stays two characters), and an escaped quote
  or backslash never terminates the literal early.
* ``\"\"\"...\"\"\"`` spans newlines as a single STRING token, does not process
  escapes at all, and leaves line/column accurate for the tokens that follow.
* An unterminated single-line or triple-quoted string raises L002 anchored on
  the *opening* quote, i.e. ``1:1`` when the literal starts at the start of the
  source.

Only the lexer is exercised here; no parser rules are involved.
"""

import sys
import unittest
from pathlib import Path

sys.path.insert(0, str(Path(__file__).resolve().parents[1] / "blender"))

from noisemaker_blender.compiler import lex  # noqa: E402
from noisemaker_blender.compiler.lang_data import DIAGNOSTICS  # noqa: E402


def token_tuples(source):
    """Return ``(type, lexeme, line, col)`` for every token."""
    return [(t["type"], t["lexeme"], t["line"], t["col"]) for t in lex(source)]


def diag_of(source):
    """Lex ``source`` and return its diagnostic dict; fail when no error is raised."""
    try:
        tokens = lex(source)
    except SyntaxError as exc:
        return getattr(exc, "diagnostic", None)
    raise AssertionError(
        "expected an unterminated-string error, got %d token(s): %r"
        % (len(tokens), [(t["type"], t["lexeme"]) for t in tokens])
    )


class QuotedStringTests(unittest.TestCase):
    def test_double_quoted_string(self):
        self.assertEqual(
            token_tuples('"hello"'),
            [("STRING", "hello", 1, 1), ("EOF", "", 1, 8)],
        )

    def test_single_quoted_string(self):
        self.assertEqual(
            token_tuples("'hi'"),
            [("STRING", "hi", 1, 1), ("EOF", "", 1, 5)],
        )

    def test_lexeme_is_raw_undecoded_text_between_quotes(self):
        # `\n` / `\t` survive as backslash + letter; they are not turned into
        # control characters by the lexer (the reference does not unescape).
        source = '"a\\nb\\tc\\\\d\\"e"'
        self.assertEqual(
            token_tuples(source),
            [("STRING", 'a\\nb\\tc\\\\d\\"e', 1, 1), ("EOF", "", 1, 16)],
        )
        lexeme = lex(source)[0]["lexeme"]
        self.assertEqual(len(lexeme), 13)
        self.assertNotIn("\n", lexeme)
        self.assertNotIn("\t", lexeme)

    def test_unicode_escape_stays_literal(self):
        self.assertEqual(
            token_tuples('"\\u00e9"'),
            [("STRING", "\\u00e9", 1, 1), ("EOF", "", 1, 9)],
        )

    def test_escaped_single_quote_does_not_terminate(self):
        self.assertEqual(
            token_tuples("'a\\'b'"),
            [("STRING", "a\\'b", 1, 1), ("EOF", "", 1, 7)],
        )

    def test_escaped_double_quote_does_not_terminate(self):
        self.assertEqual(
            token_tuples('"a\\"b" z'),
            [
                ("STRING", 'a\\"b', 1, 1),
                ("IDENT", "z", 1, 8),
                ("EOF", "", 1, 9),
            ],
        )

    def test_trailing_escaped_backslash_closes_normally(self):
        # `"ab\\\\"` is: quote, a, b, escaped backslash, closing quote.
        self.assertEqual(
            token_tuples('"ab\\\\"'),
            [("STRING", "ab\\\\", 1, 1), ("EOF", "", 1, 7)],
        )

    def test_two_strings_in_a_statement(self):
        self.assertEqual(
            token_tuples("a = \"x\" ; b = 'y'"),
            [
                ("IDENT", "a", 1, 1),
                ("EQUAL", "=", 1, 3),
                ("STRING", "x", 1, 5),
                ("SEMICOLON", ";", 1, 9),
                ("IDENT", "b", 1, 11),
                ("EQUAL", "=", 1, 13),
                ("STRING", "y", 1, 15),
                ("EOF", "", 1, 18),
            ],
        )

    def test_position_metadata_covers_both_quotes(self):
        tok = lex('"hello"')[0]
        self.assertEqual(tok.position, {"line": 1, "column": 1, "start": 0, "end": 7})


class TripleQuotedStringTests(unittest.TestCase):
    def test_single_line_triple_quoted(self):
        self.assertEqual(
            token_tuples('"""a"""'),
            [("STRING", "a", 1, 1), ("EOF", "", 1, 8)],
        )

    def test_empty_triple_quoted(self):
        self.assertEqual(
            token_tuples('""""""'),
            [("STRING", "", 1, 1), ("EOF", "", 1, 7)],
        )

    def test_multiline_is_one_token_and_advances_position(self):
        # The newline inside the literal is content, not a line break between
        # tokens; EOF lands on line 2, right after the closing quotes.
        self.assertEqual(
            token_tuples('"""line1\nline2"""'),
            [("STRING", "line1\nline2", 1, 1), ("EOF", "", 2, 9)],
        )
        self.assertIn("\n", lex('"""line1\nline2"""')[0]["lexeme"])

    def test_tokens_after_multiline_literal_have_accurate_line_and_col(self):
        self.assertEqual(
            token_tuples('x = """a\nb"""\ny'),
            [
                ("IDENT", "x", 1, 1),
                ("EQUAL", "=", 1, 3),
                ("STRING", "a\nb", 1, 5),
                ("IDENT", "y", 3, 1),
                ("EOF", "", 3, 2),
            ],
        )
        y = lex('x = """a\nb"""\ny')[3]
        self.assertEqual(y.position, {"line": 3, "column": 1, "start": 14, "end": 15})

    def test_three_line_literal_then_token(self):
        self.assertEqual(
            token_tuples('"""one\ntwo\nthree"""tail'),
            [
                ("STRING", "one\ntwo\nthree", 1, 1),
                ("IDENT", "tail", 3, 9),
                ("EOF", "", 3, 13),
            ],
        )

    def test_blank_line_inside_literal_still_advances(self):
        self.assertEqual(
            token_tuples('\n\n"""a\n\nb"""z'),
            [
                ("STRING", "a\n\nb", 3, 1),
                ("IDENT", "z", 5, 5),
                ("EOF", "", 5, 6),
            ],
        )

    def test_literal_starting_mid_line_keeps_absolute_column(self):
        self.assertEqual(
            token_tuples('q = """a""" + 1'),
            [
                ("IDENT", "q", 1, 1),
                ("EQUAL", "=", 1, 3),
                ("STRING", "a", 1, 5),
                ("PLUS", "+", 1, 13),
                ("NUMBER", "1", 1, 15),
                ("EOF", "", 1, 16),
            ],
        )

    def test_single_quotes_inside_triple_quoted_content(self):
        self.assertEqual(
            token_tuples('"""a""b"""'),
            [("STRING", 'a""b', 1, 1), ("EOF", "", 1, 11)],
        )

    def test_backslash_is_not_an_escape_inside_triple_quotes(self):
        # `"""a\"""` closes at the first `"""` after "a\"; the backslash is
        # literal content and does not escape the closing quote.
        self.assertEqual(
            token_tuples('"""a\\""" b'),
            [
                ("STRING", "a\\", 1, 1),
                ("IDENT", "b", 1, 10),
                ("EOF", "", 1, 11),
            ],
        )


class UnterminatedStringTests(unittest.TestCase):
    # (name, source, line, column, span start, span end, message subject)
    # The message subject is the literal kind the reference names: triple-quoted
    # failures say "triple-quoted string", single-line ones "string literal".
    CASES = [
        ("double quote at EOF", '"unterminated', 1, 1, 0, 13, "string literal"),
        (
            "line break before close",
            '"unterminated\nline2"',
            1,
            1,
            0,
            13,
            "string literal",
        ),
        (
            "triple quote at EOF",
            '"""unterminated triple',
            1,
            1,
            0,
            22,
            "triple-quoted string",
        ),
        ("lone backslash at EOF", '"a\\', 1, 1, 0, 3, "string literal"),
        ("triple quote with only two closers", '"""abc""', 1, 1, 0, 8, "triple-quoted string"),
        ("opening quote mid-line", 'x = 1  "abc\nz"', 1, 8, 7, 11, "string literal"),
        (
            "triple quote on second line",
            "  x = 1\n   \"\"\"abc",
            2,
            4,
            11,
            17,
            "triple-quoted string",
        ),
    ]

    def test_diagnostic_shape(self):
        self.assertEqual(
            DIAGNOSTICS["L002"],
            {
                "stage": "lexer",
                "severity": "error",
                "message": "Unterminated string literal",
            },
        )

    def test_cases_raise_l002_at_opening_quote(self):
        for name, source, line, column, _start, _end, _subject in self.CASES:
            with self.subTest(name):
                diag = diag_of(source)
                self.assertIsNotNone(diag, "error carried no diagnostic")
                self.assertEqual(diag["code"], "L002")
                self.assertEqual(diag["stage"], "lexer")
                self.assertEqual(diag["severity"], "error")
                self.assertEqual(diag["location"], {"line": line, "column": column})
                self.assertEqual(
                    diag["span"],
                    {"start": _start, "end": _end},
                )

    def test_message_names_opening_quote_position(self):
        for name, source, line, column, _start, _end, subject in self.CASES:
            with self.subTest(name):
                self.assertEqual(
                    diag_of(source)["message"],
                    "Unterminated %s at line %d col %d" % (subject, line, column),
                )

    def test_closed_counterparts_do_not_raise(self):
        # Same literals with their delimiters properly closed: no diagnostic.
        closed = [
            '"done"',
            '"done again"',
            '"""done triple"""',
            '"a\\\\"',
            '"""abc"""',
            '"abc"',
            '"""abc"""',
        ]
        for source in closed:
            with self.subTest(source):
                self.assertIsInstance(lex(source), list)

    def test_closed_triple_quote_on_second_line_keeps_position(self):
        self.assertEqual(
            token_tuples("  x = 1\n   \"\"\"abc\"\"\" y"),
            [
                ("IDENT", "x", 1, 3),
                ("EQUAL", "=", 1, 5),
                ("NUMBER", "1", 1, 7),
                ("STRING", "abc", 2, 4),
                ("IDENT", "y", 2, 14),
                ("EOF", "", 2, 15),
            ],
        )

    def test_triple_quote_uses_its_own_message(self):
        self.assertEqual(
            diag_of('"""unterminated triple')["message"],
            "Unterminated triple-quoted string at line 1 col 1",
        )


if __name__ == "__main__":
    unittest.main()
