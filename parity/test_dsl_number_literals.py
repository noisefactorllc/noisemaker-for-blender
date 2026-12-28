#!/usr/bin/env python3
"""Numeric-literal parity for the ported DSM lexer (Blender 2.x).

Reference semantics (reference/01-dsl-frontend.md rule 17, noisemaker 2.x
``lexer.js``): a NUMBER is ``digits`` optionally followed by ``.`` + digits,
where the point only joins when a digit follows it; leading-dot literals
(``.5``) are their own NUMBER. Rule 17 states explicitly: "No exponent, no hex,
no leading +/- (sign handled by parser unary)". So a scientific-notation
lexeme must never be produced: ``1e-3`` lexes as NUMBER/IDENT/MINUS/NUMBER and
the parser then rejects it with P001/P002 at the offending token -- loudly,
never a NaN or a silently truncated operand.

Stdlib only; no pytest and no Blender imports.
"""

import math
import sys
import unittest
from pathlib import Path


sys.path.insert(0, str(Path(__file__).resolve().parents[1] / "blender"))

from noisemaker_blender.compiler import compile as compile_dsl        # noqa: E402
from noisemaker_blender.compiler import lexer, parser                # noqa: E402
from noisemaker_blender.compiler.lexer import lex                    # noqa: E402
from noisemaker_blender.compiler.parser import parse                 # noqa: E402

# The two stages raise distinct SyntaxError subclasses; either may reject input.
Diagnostic = (lexer.SyntaxError_, parser.SyntaxError_)

# Column of the first character of the literal under test: in
# "noise(scaleX: <lit>)", 'scaleX' spans cols 7-12, ':' is 13, the space 14,
# so the literal starts at 15 (1-based, matching token ``col``).
LITERAL_COL = 15


def _lex(literal):
    return [(t["type"], t["lexeme"], t["col"]) for t in lex(literal)[:-1]]


def _program(literal):
    return "search synth\nnoise(scaleX: %s).write(o0)\nrender(o0)\n" % literal


def _value(literal):
    """Exact double the parser records for a literal in a call argument."""
    node = parse(lex(_program(literal)))["plans"][0]["chain"][0]["kwargs"]["scaleX"]
    assert node["type"] == "Number", node
    return node["value"]


class ValidLiteralTests(unittest.TestCase):
    def test_integer_and_decimal_lexemes(self):
        self.assertEqual(_lex("12"), [("NUMBER", "12", 1)])
        self.assertEqual(_lex("3.5"), [("NUMBER", "3.5", 1)])
        self.assertEqual(_lex("0.25"), [("NUMBER", "0.25", 1)])

    def test_leading_dot_lexeme(self):
        self.assertEqual(_lex(".5"), [("NUMBER", ".5", 1)])

    def test_values_reach_the_ast_unchanged(self):
        self.assertEqual(_value("12"), 12)
        self.assertEqual(_value("3.5"), 3.5)
        self.assertEqual(_value("0.125"), 0.125)
        self.assertEqual(_value(".5"), 0.5)
        # JS Number has no integer type: an integral literal round-trips as int.
        self.assertEqual(_value("12.0"), 12)
        self.assertIsInstance(_value("12.0"), int)

    def test_subnormal_scale_digits_are_kept(self):
        self.assertEqual(_value("0." + "0" * 300 + "1"), 1e-301)

    def test_oversized_literal_saturates_like_double(self):
        self.assertEqual(_value("9" * 400), math.inf)


class ScientificNotationTests(unittest.TestCase):
    """Exponent syntax is out of grammar and must be split, then rejected."""

    CASES = {
        "1e-3": [("NUMBER", "1", 1), ("IDENT", "e", 2), ("MINUS", "-", 3),
                 ("NUMBER", "3", 4)],
        "1.5e3": [("NUMBER", "1.5", 1), ("IDENT", "e3", 4)],
        "1E5": [("NUMBER", "1", 1), ("IDENT", "E5", 2)],
        "2.5E+2": [("NUMBER", "2.5", 1), ("IDENT", "E", 4), ("PLUS", "+", 5),
                   ("NUMBER", "2", 6)],
    }

    def test_exponent_is_never_absorbed_into_one_number(self):
        for literal, expected in self.CASES.items():
            with self.subTest(literal=literal):
                self.assertEqual(_lex(literal), expected)

    def _rejected(self, literal):
        """Parse ``literal`` in argument position; return its diagnostic."""
        with self.assertRaises(Diagnostic) as ctx:
            parse(lex(_program(literal)))
        diag = ctx.exception.diagnostic
        self.assertEqual("P002", diag["code"], literal)
        self.assertEqual(2, diag["location"]["line"], literal)
        # The parser stops on the IDENT that follows the leading NUMBER.
        ident_col = [c for t, _, c in self.CASES[literal] if t == "IDENT"][0]
        stop_col = LITERAL_COL + ident_col - 1
        self.assertEqual(stop_col, diag["location"]["column"], literal)
        self.assertIn("line 2 col %d" % stop_col, diag["message"], literal)
        return diag

    def test_negative_exponent_rejected(self):
        self._rejected("1e-3")

    def test_positive_exponent_rejected(self):
        self._rejected("2.5E+2")

    def test_exponent_without_sign_rejected(self):
        self._rejected("1.5e3")
        self._rejected("1E5")

    def test_no_nan_or_partial_graph_from_rejected_literals(self):
        for literal in self.CASES:
            with self.subTest(literal=literal), self.assertRaises(Diagnostic):
                compile_dsl(_program(literal))


class IncompleteExponentTests(unittest.TestCase):
    def test_dangling_marker_and_sign_split_and_fail(self):
        for literal, expected in {
            "1e": [("NUMBER", "1", 1), ("IDENT", "e", 2)],
            "1e+": [("NUMBER", "1", 1), ("IDENT", "e", 2), ("PLUS", "+", 3)],
            "1e-": [("NUMBER", "1", 1), ("IDENT", "e", 2), ("MINUS", "-", 3)],
        }.items():
            with self.subTest(literal=literal):
                self.assertEqual(_lex(literal), expected)
                with self.assertRaises(Diagnostic) as ctx:
                    compile_dsl(_program(literal))
                self.assertEqual("P002", ctx.exception.diagnostic["code"])


class MalformedLiteralTests(unittest.TestCase):
    def test_trailing_dot_is_a_separate_dot_token(self):
        self.assertEqual(_lex("3."), [("NUMBER", "3", 1), ("DOT", ".", 2)])

    def test_double_dot_never_merges(self):
        self.assertEqual(_lex("1..2"),
                         [("NUMBER", "1", 1), ("DOT", ".", 2), ("NUMBER", ".2", 3)])
        self.assertEqual(_lex("1.2.3"), [("NUMBER", "1.2", 1), ("NUMBER", ".3", 4)])

    def test_identifier_or_hex_tail_forms_a_separate_ident(self):
        for literal, tail in (("12abc", "abc"), ("0x1f", "x1f"), ("1_000", "_000")):
            with self.subTest(literal=literal):
                toks = _lex(literal)
                self.assertEqual(2, len(toks), toks)
                self.assertEqual("NUMBER", toks[0][0])
                self.assertEqual(("IDENT", tail), toks[1][:2])

    def test_leading_dot_without_digit_is_not_a_number(self):
        self.assertEqual(_lex(".e5"), [("DOT", ".", 1), ("IDENT", "e5", 2)])
        with self.assertRaises(Diagnostic) as ctx:
            parse(lex(_program(".e5")))
        self.assertEqual("P001", ctx.exception.diagnostic["code"])

    def test_malformed_literals_never_compile_to_a_truncated_operand(self):
        for literal in ("3.", "1..2", "1.2.3", "12abc", "0x1f", "1_000", ".e5"):
            with self.subTest(literal=literal), self.assertRaises(Diagnostic):
                compile_dsl(_program(literal))


class SeparateTokenRegressionsTests(unittest.TestCase):
    def test_dotted_version_pragma_still_reassembles(self):
        ast = parse(lex("search synth\nshaders 1.0.353\nnoise().write(o0)\nrender(o0)\n"))
        self.assertEqual("1.0.353", ast["shaders"]["value"])

    def test_hex_color_with_e_character_stays_one_token(self):
        self.assertEqual([("HEX", "#006e94", 1)], _lex("#006e94"))

    def test_exponent_looking_identifier_is_still_an_identifier(self):
        self.assertEqual(_lex("e5"), [("IDENT", "e5", 1)])


if __name__ == "__main__":
    unittest.main()
