"""Number-literal edge cases in the 2.x DSL lexer.

Pins the behaviour of the scanner's number rules against the reference
grammar (``reference/01-dsl-frontend.md`` rules 13/17, and rule 17's
``parseFloat(lexeme)`` conversion):

  * rule 13 -- leading dot: ``.`` followed by a digit is one NUMBER (``.5``);
  * rule 17 -- digits with an optional ``.`` + digits, where the trailing
    ``.`` REQUIRES a following digit, so ``1.`` is NUMBER then DOT;
  * dotted runs are never one token, which is what lets the ``shaders``
    pragma reassemble ``1.0.353`` from NUMBER + leading-dot NUMBER;
  * digits are scanned with no octal/legacy-zero rule, and the letter ``e``
    is never part of a NUMBER (no exponent syntax).

Stdlib ``unittest`` only; no Blender, no GL, no reference harness.
"""
import os
import sys
import unittest

ROOT = os.path.dirname(os.path.dirname(os.path.abspath(__file__)))
sys.path.insert(0, os.path.join(ROOT, "blender"))

from noisemaker_blender.compiler.lexer import lex  # noqa: E402
from noisemaker_blender.compiler.parser import parse  # noqa: E402


def tokens(src):
    """(type, lexeme) pairs with the trailing EOF dropped."""
    return [(t["type"], t["lexeme"]) for t in lex(src)[:-1]]


def program(literal):
    return "search synth\nnoise(scaleX: %s).write(o0)\nrender(o0)\n" % literal


def number_value(literal):
    """The double the parser records for a literal used as a call argument."""
    ast = parse(lex(program(literal)))
    arg = ast["plans"][0]["chain"][0]["kwargs"]["scaleX"]
    assert arg["type"] == "Number", arg
    return arg["value"]


class LeadingDotFloatTests(unittest.TestCase):
    def test_leading_dot_is_a_single_number_token(self):
        for src, lexeme in ((".5", ".5"), (".25", ".25"), (".125", ".125")):
            with self.subTest(src=src):
                self.assertEqual(tokens(src), [("NUMBER", lexeme)])

    def test_leading_dot_value(self):
        self.assertEqual(number_value(".5"), 0.5)
        self.assertEqual(number_value(".25"), 0.25)

    def test_bare_dot_without_digit_is_dot_token(self):
        self.assertEqual(tokens("."), [("DOT", ".")])

    def test_dot_run_keeps_only_last_as_leading_dot_number(self):
        # First '.' has no digit after it, second one does.
        self.assertEqual(tokens("..5"), [("DOT", "."), ("NUMBER", ".5")])


class TrailingDotTests(unittest.TestCase):
    def test_trailing_dot_is_not_part_of_the_number(self):
        self.assertEqual(tokens("1."), [("NUMBER", "1"), ("DOT", ".")])

    def test_trailing_dot_before_paren(self):
        self.assertEqual(
            tokens("1.)"), [("NUMBER", "1"), ("DOT", "."), ("RPAREN", ")")]
        )

    def test_trailing_dot_never_yields_a_float_lexeme(self):
        for tok_type, lexeme in tokens("1."):
            if tok_type == "NUMBER":
                self.assertEqual(lexeme, "1")
                self.assertNotIn(".", lexeme)

    def test_double_dot_between_numbers(self):
        self.assertEqual(
            tokens("1..2"), [("NUMBER", "1"), ("DOT", "."), ("NUMBER", ".2")]
        )


class MultiDotTests(unittest.TestCase):
    def test_doubly_dotted_literal_splits_into_two_numbers(self):
        # Relied on by version directives such as ``shaders 1.0.353``.
        self.assertEqual(tokens("1.2.3"), [("NUMBER", "1.2"), ("NUMBER", ".3")])

    def test_number_dot_ident_after_member_access(self):
        self.assertEqual(
            tokens("0.5.foo"),
            [("NUMBER", "0.5"), ("DOT", "."), ("IDENT", "foo")],
        )

    def test_shaders_version_reassembles_from_split_tokens(self):
        ast = parse(lex("search synth\nshaders 1.0.353\nnoise().write(o0)\nrender(o0)\n"))
        self.assertEqual(ast["shaders"]["value"], "1.0.353")


class LeadingZeroTests(unittest.TestCase):
    def test_leading_zero_integer_is_decimal(self):
        self.assertEqual(tokens("007"), [("NUMBER", "007")])
        self.assertEqual(number_value("007"), 7)

    def test_leading_zero_fraction(self):
        self.assertEqual(tokens("00.5"), [("NUMBER", "00.5")])
        self.assertEqual(number_value("00.5"), 0.5)

    def test_no_octal_error_for_padded_digits(self):
        for literal in ("007", "00.5", "0123", "000.250"):
            with self.subTest(literal=literal):
                self.assertEqual(len(tokens(literal)), 1)


class ExponentLetterTests(unittest.TestCase):
    def test_exponent_letter_is_an_identifier(self):
        self.assertEqual(tokens("1e5"), [("NUMBER", "1"), ("IDENT", "e5")])

    def test_signed_exponent_is_split_into_four_tokens(self):
        self.assertEqual(
            tokens("2e-3"),
            [("NUMBER", "2"), ("IDENT", "e"), ("MINUS", "-"), ("NUMBER", "3")],
        )

    def test_no_number_lexeme_contains_an_e(self):
        for src in ("1e5", "2e-3"):
            for tok_type, lexeme in tokens(src):
                if tok_type == "NUMBER":
                    self.assertNotIn("e", lexeme.lower())


if __name__ == "__main__":
    unittest.main()
