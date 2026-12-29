#!/usr/bin/env python3
"""Numeric-literal boundary parity for the ported 2.x DSL lexer.

Canonical contract (noisemaker 2.x ``lexer.js`` rules 13/17, mirrored by
``reference/01-dsl-frontend.md`` and ``blender/noisemaker_blender/compiler/lexer.py``):

  Number ::= Digit+ ( '.' Digit+ )? | '.' Digit+

  * ``0`` / ``42`` / ``0.5`` / ``12.34`` / ``.5`` / ``.25`` each lex as ONE
    ``NUMBER`` token whose ``parseFloat`` value reaches the AST unchanged.
  * The dot joins only when a digit follows it, so ``12.`` and ``12.foo`` are
    ``NUMBER("12")`` + ``DOT(".")`` (+ ``IDENT`` for the literal ``12.foo``).
  * ``1.2.3`` is ``NUMBER("1.2")`` + ``NUMBER(".3")`` -- never a merged lexeme.
  * Rule 17 pins "No exponent": ``1e5`` is ``NUMBER("1")`` + ``IDENT("e5")`` and
    ``1.5e-3`` is ``NUMBER("1.5")`` + ``IDENT("e")`` + ``MINUS`` + ``NUMBER("3")``.
    Neither the lexer nor this test invents scientific-notation parsing; both
    spellings are rejected downstream as syntax errors.

Stdlib ``unittest`` only -- no Blender, no pytest, no reference checkout.
"""
import os
import re
import sys
import unittest

ROOT = os.path.dirname(os.path.dirname(os.path.abspath(__file__)))
sys.path.insert(0, os.path.join(ROOT, "blender"))

from noisemaker_blender.compiler.compile import compile as dsl_compile  # noqa: E402
from noisemaker_blender.compiler.lexer import SyntaxError_ as LexError  # noqa: E402
from noisemaker_blender.compiler.lexer import lex                      # noqa: E402
from noisemaker_blender.compiler.parser import SyntaxError_ as ParseError  # noqa: E402
from noisemaker_blender.compiler.parser import parse                   # noqa: E402

# Grammar the lexer must never exceed: no sign, no exponent, no hex.
NUMBER_LEXEME = re.compile(r"^(?:[0-9]+(?:\.[0-9]+)?|\.[0-9]+)$")

# In "noise(scaleX: <lit>)" the literal begins at 1-based column 15
# ('scaleX' cols 7-12, ':' 13, space 14).
LITERAL_COL = 15


def toks(src):
    """(type, lexeme, line, col) for every non-EOF token in ``src``."""
    return [(t["type"], t["lexeme"], t["line"], t["col"])
            for t in lex(src) if t["type"] != "EOF"]


def prog(literal):
    """Minimal well-formed program with ``literal`` as a keyword argument."""
    return "search synth\nnoise(scaleX: %s).write(o0)\nrender(o0)\n" % literal


def arg_value(literal):
    """The Number node the parser builds for ``literal`` in argument position."""
    node = parse(lex(prog(literal)))["plans"][0]["chain"][0]["kwargs"]["scaleX"]
    assert node["type"] == "Number", node
    return node["value"]


def parse_error(literal):
    """Diagnostic raised when ``literal`` is parsed in argument position."""
    try:
        parse(lex(prog(literal)))
    except (LexError, ParseError) as exc:
        return exc.diagnostic
    raise AssertionError("%r parsed without error" % (literal,))


class SingleTokenTests(unittest.TestCase):
    """Valid spellings collapse to exactly one NUMBER token."""

    def test_integers(self):
        for literal in ("0", "42", "007"):
            with self.subTest(literal=literal):
                self.assertEqual([("NUMBER", literal, 1, 1)], toks(literal))

    def test_decimals(self):
        for literal in ("0.5", "12.34", "0.0"):
            with self.subTest(literal=literal):
                self.assertEqual([("NUMBER", literal, 1, 1)], toks(literal))

    def test_leading_dot_floats(self):
        for literal in (".5", ".25"):
            with self.subTest(literal=literal):
                self.assertEqual([("NUMBER", literal, 1, 1)], toks(literal))

    def test_token_column_is_the_literal_start(self):
        self.assertEqual([("NUMBER", ".5", 1, LITERAL_COL)],
                         [t for t in toks("noise(scaleX: .5)") if t[0] == "NUMBER"])

    def test_every_number_lexeme_matches_the_grammar(self):
        for literal in ("0", "42", "0.5", "12.34", ".5", ".25", "12.", "1.2.3",
                        "1e5", "1.5e-3", "12.foo", "5..5"):
            with self.subTest(literal=literal):
                for kind, lexeme, _, _ in toks(literal):
                    if kind == "NUMBER":
                        self.assertRegex(lexeme, NUMBER_LEXEME)

    def test_values_reach_the_ast(self):
        self.assertEqual(0, arg_value("0"))
        self.assertEqual(42, arg_value("42"))
        self.assertEqual(0.5, arg_value("0.5"))
        self.assertEqual(12.34, arg_value("12.34"))
        self.assertEqual(0.5, arg_value(".5"))
        self.assertEqual(0.25, arg_value(".25"))
        # JS has one Number type; an integral literal surfaces as int.
        self.assertIsInstance(arg_value("12.0"), int)
        self.assertEqual(12, arg_value("12.0"))


class TrailingDotTests(unittest.TestCase):
    """``12.`` keeps the dot outside the NUMBER."""

    def test_trailing_dot_is_number_then_dot(self):
        self.assertEqual([("NUMBER", "12", 1, 1), ("DOT", ".", 1, 3)], toks("12."))

    def test_trailing_dot_before_identifier(self):
        self.assertEqual([("NUMBER", "12", 1, 1), ("DOT", ".", 1, 3),
                          ("IDENT", "foo", 1, 4)], toks("12.foo"))

    def test_zero_dot_and_five_dot(self):
        self.assertEqual([("NUMBER", "0", 1, 1), ("DOT", ".", 1, 2)], toks("0."))
        self.assertEqual([("NUMBER", "5", 1, 1), ("DOT", ".", 1, 2)], toks("5."))

    def test_dot_not_adjacent_to_digit_stays_dot(self):
        self.assertEqual([("DOT", ".", 1, 1), ("NUMBER", "5", 1, 3)], toks(". 5"))

    def test_trailing_dot_literal_is_rejected(self):
        diag = parse_error("12.")
        self.assertEqual("P002", diag["code"])
        self.assertEqual((2, LITERAL_COL + 2), (diag["location"]["line"],
                                                diag["location"]["column"]))
        self.assertIn("Expect ')'", diag["message"])


class MultiDotTests(unittest.TestCase):
    """A second dot opens a fresh leading-dot NUMBER instead of merging."""

    def test_one_two_three(self):
        self.assertEqual([("NUMBER", "1.2", 1, 1), ("NUMBER", ".3", 1, 4)],
                         toks("1.2.3"))

    def test_double_dot_splits(self):
        self.assertEqual([("NUMBER", "1", 1, 1), ("DOT", ".", 1, 2),
                          ("NUMBER", ".2", 1, 3)], toks("1..2"))
        self.assertEqual([("NUMBER", ".5", 1, 1), ("NUMBER", ".5", 1, 3)],
                         toks(".5.5"))

    def test_second_dot_is_not_folded_into_the_first_number(self):
        first, second = toks("1.2.3")
        self.assertEqual(1, first[1].count("."))   # only the intra-digits dot
        self.assertEqual("1.2", first[1])
        self.assertEqual(".3", second[1])

    def test_multi_dot_literal_is_rejected(self):
        diag = parse_error("1.2.3")
        self.assertEqual("P002", diag["code"])
        self.assertEqual((2, LITERAL_COL + 3), (diag["location"]["line"],
                                                diag["location"]["column"]))


class NoScientificNotationTests(unittest.TestCase):
    """Rule 17: exponent suffixes are split, then rejected by the parser."""

    CASES = {
        "1e5": [("NUMBER", "1", 1, 1), ("IDENT", "e5", 1, 2)],
        "1.5e-3": [("NUMBER", "1.5", 1, 1), ("IDENT", "e", 1, 4),
                   ("MINUS", "-", 1, 5), ("NUMBER", "3", 1, 6)],
        "1E5": [("NUMBER", "1", 1, 1), ("IDENT", "E5", 1, 2)],
        "2.5E+2": [("NUMBER", "2.5", 1, 1), ("IDENT", "E", 1, 4),
                   ("PLUS", "+", 1, 5), ("NUMBER", "2", 1, 6)],
        "1e": [("NUMBER", "1", 1, 1), ("IDENT", "e", 1, 2)],
        "1e-": [("NUMBER", "1", 1, 1), ("IDENT", "e", 1, 2), ("MINUS", "-", 1, 3)],
    }

    def test_exponent_is_never_absorbed(self):
        for literal, expected in self.CASES.items():
            with self.subTest(literal=literal):
                self.assertEqual(expected, toks(literal))

    def test_no_number_lexeme_carries_an_exponent(self):
        for literal in self.CASES:
            with self.subTest(literal=literal):
                for kind, lexeme, _, _ in toks(literal):
                    if kind == "NUMBER":
                        self.assertNotRegex(lexeme.lower(), "e")

    def test_exponent_literal_is_a_syntax_error(self):
        for literal in ("1e5", "1.5e-3", "1E5", "2.5E+2"):
            with self.subTest(literal=literal):
                with self.assertRaises((LexError, ParseError)) as ctx:
                    parse(lex(prog(literal)))
                diag = ctx.exception.diagnostic
                self.assertEqual("P002", diag["code"])
                self.assertEqual(2, diag["location"]["line"])
                ident_col = [c for kind, _, _, c in self.CASES[literal]
                             if kind == "IDENT"][0]
                self.assertEqual(LITERAL_COL + ident_col - 1,
                                 diag["location"]["column"])

    def test_exponent_literal_never_compiles(self):
        for literal in self.CASES:
            with self.subTest(literal=literal), \
                    self.assertRaises((LexError, ParseError)):
                dsl_compile(prog(literal))

    def test_exponent_shaped_identifier_is_plain_ident(self):
        self.assertEqual([("IDENT", "e5", 1, 1)], toks("e5"))


class CoordinateTests(unittest.TestCase):
    """Line/col stay accurate for numbers after multi-line and comment tokens."""

    def test_after_triple_quoted_string(self):
        self.assertEqual([("NUMBER", ".5", 3, 1)],
                         [t for t in toks('t = """a\nbb"""\n.5') if t[0] == "NUMBER"])

    def test_after_newlines(self):
        self.assertEqual([("NUMBER", "12.34", 3, 1)], toks("\n\n12.34"))

    def test_after_block_comment(self):
        self.assertEqual([("NUMBER", "1.2", 2, 5), ("NUMBER", ".3", 2, 8)],
                         [t for t in toks("/*\nx*/ 1.2.3") if t[0] == "NUMBER"])

    def test_trailing_dot_after_comment_keeps_columns(self):
        self.assertEqual([("NUMBER", "12", 2, 1), ("DOT", ".", 2, 3)],
                         [t for t in toks("// c\n12.") if t[0] != "COMMENT"])


if __name__ == "__main__":
    unittest.main()
