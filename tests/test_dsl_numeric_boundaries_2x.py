"""Numeric-literal boundaries of the stable 2.x DSL lexer.

Pins the lexer contract that the reference scanner (shaders/src/lang/lexer.js,
rules 13/17 in reference/01-dsl-frontend.md) encodes:

  * ``.5`` is one NUMBER at the dot; ``0.25`` is one NUMBER;
  * ``12.`` is NUMBER ``12`` then DOT ``.`` -- a trailing dot requires a digit;
  * ``1.2.3`` never merges: NUMBER ``1.2`` then leading-dot NUMBER ``.3``;
  * ``e`` is never part of a NUMBER (no exponent syntax), so ``1e5`` is
    NUMBER + IDENT and ``1e-3`` is NUMBER, IDENT, MINUS, NUMBER.

Every case asserts the full (type, lexeme, line, col) tuple, so a lexer that
merges, splits or shifts any of these tokens fails here.

Stdlib ``unittest`` only; run with
``python3 -m unittest tests.test_dsl_numeric_boundaries_2x -v``.
"""
import os
import sys
import unittest

ROOT = os.path.dirname(os.path.dirname(os.path.abspath(__file__)))
sys.path.insert(0, os.path.join(ROOT, "blender"))

from noisemaker_blender.compiler.lexer import lex  # noqa: E402


def toks(src):
    """(type, lexeme, line, col) tuples with the trailing EOF dropped."""
    return [(t["type"], t["lexeme"], t["line"], t["col"]) for t in lex(src)[:-1]]


class LeadingDotBoundaryTests(unittest.TestCase):
    def test_leading_dot_literal_is_one_number_at_the_dot(self):
        self.assertEqual(toks(".5"), [("NUMBER", ".5", 1, 1)])

    def test_fractional_literal_starts_at_the_digit(self):
        self.assertEqual(toks("0.25"), [("NUMBER", "0.25", 1, 1)])

    def test_bare_dot_is_a_dot_token(self):
        self.assertEqual(toks("."), [("DOT", ".", 1, 1)])

    def test_only_the_last_of_a_dot_run_can_be_a_leading_dot_number(self):
        self.assertEqual(
            toks("..5"), [("DOT", ".", 1, 1), ("NUMBER", ".5", 1, 2)]
        )


class TrailingDotBoundaryTests(unittest.TestCase):
    def test_trailing_dot_splits_number_and_dot_with_positions(self):
        self.assertEqual(
            toks("12."), [("NUMBER", "12", 1, 1), ("DOT", ".", 1, 3)]
        )

    def test_trailing_dot_number_lexeme_carries_no_decimal_point(self):
        number = toks("12.")[0]
        self.assertEqual(number[1], "12")
        self.assertNotIn(".", number[1])

    def test_trailing_dot_before_call_is_member_access(self):
        self.assertEqual(
            toks("12.blur()"),
            [
                ("NUMBER", "12", 1, 1),
                ("DOT", ".", 1, 3),
                ("IDENT", "blur", 1, 4),
                ("LPAREN", "(", 1, 8),
                ("RPAREN", ")", 1, 9),
            ],
        )


class MultiDotBoundaryTests(unittest.TestCase):
    def test_doubly_dotted_literal_is_two_numbers(self):
        # The shaders pragma relies on this split to rebuild "1.0.353".
        self.assertEqual(
            toks("1.2.3"), [("NUMBER", "1.2", 1, 1), ("NUMBER", ".3", 1, 4)]
        )

    def test_doubly_dotted_second_number_keeps_leading_dot_in_lexeme(self):
        second = toks("1.2.3")[1]
        self.assertEqual(second[1], ".3")
        self.assertEqual(second[3], 4)


class NonScientificExponentTests(unittest.TestCase):
    def test_e_after_digits_is_an_identifier(self):
        self.assertEqual(
            toks("1e5"), [("NUMBER", "1", 1, 1), ("IDENT", "e5", 1, 2)]
        )

    def test_signed_exponent_splits_into_number_ident_minus_number(self):
        self.assertEqual(
            toks("1e-3"),
            [
                ("NUMBER", "1", 1, 1),
                ("IDENT", "e", 1, 2),
                ("MINUS", "-", 1, 3),
                ("NUMBER", "3", 1, 4),
            ],
        )

    def test_no_number_lexeme_absorbs_the_exponent_letter(self):
        for src in ("1e5", "1e-3", "1E5"):
            with self.subTest(src=src):
                numbers = [t for t in toks(src) if t[0] == "NUMBER"]
                self.assertTrue(numbers)
                for _, lexeme, _, _ in numbers:
                    self.assertNotIn("e", lexeme.lower())
                    self.assertTrue(lexeme.isdigit(), lexeme)

    def test_uppercase_exponent_letter_is_an_identifier(self):
        self.assertEqual(
            toks("1E5"), [("NUMBER", "1", 1, 1), ("IDENT", "E5", 1, 2)]
        )


if __name__ == "__main__":
    unittest.main()
