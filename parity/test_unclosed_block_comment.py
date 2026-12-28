#!/usr/bin/env python3
"""Parity tests: unterminated ``/*`` block comments in the DSL lexer.

The lexer must reject an unterminated block comment with a deterministic
L003 diagnostic (no hang, no partial token list, no IndexError/TypeError from
running off the end of the source), and must still lex/compile correctly when
a block comment is properly closed.
"""

import sys
import time
import unittest
from pathlib import Path

sys.path.insert(0, str(Path(__file__).resolve().parents[1] / "blender"))

from noisemaker_blender.compiler import compile as compile_source  # noqa: E402
from noisemaker_blender.compiler import lex, parse_source  # noqa: E402
from noisemaker_blender.compiler.lang_data import DIAGNOSTICS  # noqa: E402


def diag_of(source):
    """Lex ``source`` and return the L003 diagnostic dict; fail if no error."""
    try:
        tokens = lex(source)
    except SyntaxError as exc:
        return getattr(exc, "diagnostic", None)
    raise AssertionError(
        "expected an unterminated-comment error, got %d token(s): %r"
        % (len(tokens), [(t["type"], t["lexeme"]) for t in tokens])
    )


class UnterminatedBlockCommentTests(unittest.TestCase):
    # (name, source, expected line, expected column, span start, span end)
    CASES = [
        ("after a statement", "search dsl\nnoise() /* unclosed", 2, 9, 19, 30),
        ("only a comment", "/* unclosed", 1, 1, 0, 11),
        ("multi-line body", "/* multi\nline", 1, 1, 0, 13),
        ("EOF right after the star", "/* *", 1, 1, 0, 4),
        ("EOF right after the opener", "/*", 1, 1, 0, 2),
        ("trailing newline", "/* unclosed\n", 1, 1, 0, 12),
    ]

    def test_diagnostic_shape(self):
        self.assertEqual(
            DIAGNOSTICS["L003"],
            {"stage": "lexer", "severity": "error", "message": "Unterminated comment"},
        )

    def test_cases_raise_l003(self):
        for name, source, line, column, start, end in self.CASES:
            with self.subTest(name):
                diag = diag_of(source)
                self.assertIsNotNone(diag, "error carried no diagnostic")
                self.assertEqual(diag["code"], "L003")
                self.assertEqual(diag["stage"], "lexer")
                self.assertEqual(diag["severity"], "error")
                self.assertEqual(
                    diag["message"],
                    "Unterminated comment at line %d col %d" % (line, column),
                )
                self.assertEqual(diag["location"], {"line": line, "column": column})
                self.assertEqual(diag["span"], {"start": start, "end": end})

    def test_error_is_fast_and_repeatable(self):
        for name, source, *_ in self.CASES:
            with self.subTest(name):
                started = time.monotonic()
                first = diag_of(source)
                elapsed = time.monotonic() - started
                self.assertLess(elapsed, 5.0, "unterminated comment scan is too slow")
                self.assertEqual(first, diag_of(source), "diagnostic is not deterministic")

    def test_parser_stage_propagates_l003(self):
        for name, source, *_ in self.CASES:
            with self.subTest(name):
                with self.assertRaises(SyntaxError) as caught:
                    parse_source(source)
                self.assertEqual(caught.exception.diagnostic["code"], "L003")
                with self.assertRaises(SyntaxError) as caught:
                    compile_source(source)
                self.assertEqual(caught.exception.diagnostic["code"], "L003")


class ClosedBlockCommentTests(unittest.TestCase):
    def types(self, source):
        return [(t["type"], t["lexeme"]) for t in lex(source)]

    def test_comment_token_then_code(self):
        self.assertEqual(
            self.types("/* ok */ noise()"),
            [
                ("COMMENT", "/* ok */"),
                ("IDENT", "noise"),
                ("LPAREN", "("),
                ("RPAREN", ")"),
                ("EOF", ""),
            ],
        )

    def test_inline_comment_between_calls(self):
        self.assertEqual(
            [t for t, _ in self.types("noise() /* a */ noise()")],
            ["IDENT", "LPAREN", "RPAREN", "COMMENT", "IDENT", "LPAREN", "RPAREN", "EOF"],
        )

    def test_multi_line_comment_keeps_line_numbers(self):
        tokens = lex("/* a\nb */ noise()\nnoise()\n")
        self.assertEqual(tokens[0]["lexeme"], "/* a\nb */")
        self.assertEqual(tokens[0].position, {"line": 1, "column": 1, "start": 0, "end": 9})
        self.assertEqual([t["line"] for t in tokens], [1, 2, 2, 2, 3, 3, 3, 4])

    def test_valid_source_with_leading_comment_compiles(self):
        # A leading, properly closed comment must not disturb the following
        # program: it compiles to exactly one plan with no error diagnostics.
        # (A closed-comment mis-scan would drop or swallow code and change this.)
        program = compile_source("/* ok */search synth\nnoise().write(o0)\nrender(o0)\n")
        self.assertEqual(len(program["plans"]), 1)
        self.assertEqual(
            [d for d in program["diagnostics"] if d.get("severity") == "error"], []
        )

    def test_comment_only_source_lexes_to_comment_and_eof(self):
        self.assertEqual(self.types("/* ok */"), [("COMMENT", "/* ok */"), ("EOF", "")])


if __name__ == "__main__":
    unittest.main()
