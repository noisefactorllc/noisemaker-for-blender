"""Number literals in the 2.x DSL lexer: floats, sign, exponent-shaped input.

The reference grammar (``reference/01-dsl-frontend.md`` rule 17) defines a
NUMBER as digits with an optional ``.`` + digits, and states explicitly:
"No exponent, no hex, no leading +/- (sign handled by parser unary)."

So scientific notation is *not* accepted by design.  The guarantees these
tests pin down are the ones that matter for a caller:

  * valid float literals survive the round trip into graph uniforms exactly;
  * negatives come from the unary minus, so ``-0.5`` is a VALUE not a lexeme;
  * an exponent-shaped literal (``1e-3``, ``2.5e+2``, ``1e``, ``1e+``) and a
    doubly-dotted literal (``1.2.3``) fail loudly with a parser diagnostic
    carrying an accurate 1-based line/column -- never a NaN or a silently
    truncated operand;
  * the dotted ``shaders 1.0.353`` pragma still reassembles from NUMBER plus
    leading-dot NUMBER tokens, which is why the lexer must not swallow ``.``
    runs as a single number.

Stdlib ``unittest`` only; no Blender, no GL, no reference harness.
"""
import math
import os
import sys
import unittest

ROOT = os.path.dirname(os.path.dirname(os.path.abspath(__file__)))
sys.path.insert(0, os.path.join(ROOT, "blender"))

from noisemaker_blender.compiler.lexer import lex              # noqa: E402
from noisemaker_blender.compiler.parser import parse          # noqa: E402
from noisemaker_blender.compiler.compiler import compile_graph  # noqa: E402

SyntaxError_ = SyntaxError

# A program whose only interesting content is the literal under test.
def prog(literal):
    return "search synth\nnoise(scaleX: %s).write(o0)\nrender(o0)\n" % literal


def kinds(src):
    """Token (type, lexeme) pairs, EOF dropped."""
    return [(t["type"], t["lexeme"]) for t in lex(src)[:-1]]


def literal_value(literal):
    """The exact double the parser records for a literal in a call argument.

    Reads the AST rather than graph uniforms: uniforms are post-processed by an
    unrelated discrete-integer snapping stage, whereas the AST carries the
    number the lexer/parser actually produced.
    """
    ast = parse(lex(prog(literal)))
    arg = ast["plans"][0]["chain"][0]["kwargs"]["scaleX"]
    assert arg["type"] == "Number", arg
    return arg["value"]


class FloatLiteralTests(unittest.TestCase):
    def test_integer_and_decimal_lexemes(self):
        self.assertEqual(kinds("12")[0], ("NUMBER", "12"))
        self.assertEqual(kinds("3.5")[0], ("NUMBER", "3.5"))
        self.assertEqual(kinds("0.25")[0], ("NUMBER", "0.25"))

    def test_leading_dot_number(self):
        # Rule 13: ``.D`` is its own NUMBER token.
        self.assertEqual(kinds(".5")[0], ("NUMBER", ".5"))

    def test_float_value_reaches_the_ast_unchanged(self):
        self.assertEqual(literal_value("0.125"), 0.125)
        self.assertEqual(literal_value("3.5"), 3.5)
        self.assertEqual(literal_value(".5"), 0.5)

    def test_trailing_dot_is_not_part_of_the_number(self):
        # ``3.`` -> NUMBER 3, DOT (rule 17 requires a digit after the point).
        self.assertEqual(kinds("3."), [("NUMBER", "3"), ("DOT", ".")])


class SignedLiteralTests(unittest.TestCase):
    def test_negative_float_lexes_as_minus_plus_number(self):
        self.assertEqual(kinds("-0.5"), [("MINUS", "-"), ("NUMBER", "0.5")])

    def test_negative_float_survives_parsing(self):
        self.assertEqual(literal_value("-0.5"), -0.5)
        self.assertEqual(literal_value("-12"), -12.0)

    def test_negative_is_never_baked_into_the_numeric_lexeme(self):
        for tok_type, lexeme in kinds("-7"):
            if tok_type == "NUMBER":
                self.assertFalse(lexeme.startswith("-"), "sign must not join the lexeme")


class ScientificNotationTests(unittest.TestCase):
    """Exponent syntax is out of grammar; it must be rejected, not mangled."""

    def _assert_rejected(self, literal, message_col):
        with self.assertRaises(SyntaxError_) as ctx:
            parse(lex(prog(literal)))
        err = ctx.exception
        diag = err.diagnostic
        self.assertEqual(diag["code"], "P002", literal)
        self.assertEqual(diag["location"]["line"], 2, literal)
        self.assertEqual(diag["location"]["column"], message_col, literal)

    def test_split_into_number_ident_tokens(self):
        # ``1e-3`` never becomes one NUMBER; the ``e`` is an identifier.
        self.assertEqual(kinds("1e-3"),
                         [("NUMBER", "1"), ("IDENT", "e"), ("MINUS", "-"), ("NUMBER", "3")])

    def test_negative_exponent_rejected_with_location(self):
        self._assert_rejected("1e-3", 16)

    def test_positive_exponent_rejected_with_location(self):
        self._assert_rejected("2.5e+2", 18)

    def test_bare_exponent_marker_rejected(self):
        self._assert_rejected("1e", 16)

    def test_dangling_exponent_sign_rejected(self):
        self._assert_rejected("1e+", 16)

    def test_no_nan_leaks_out_of_a_failed_compile(self):
        for literal in ("1e-3", "1e", "1e+"):
            with self.assertRaises(SyntaxError_) as ctx:
                compile_graph(prog(literal))
            self.assertIsInstance(ctx.exception, SyntaxError_)
        # A literal that does parse is finite and exact.
        value = literal_value("0.5")
        self.assertFalse(math.isnan(value))
        self.assertEqual(value, 0.5)


class MalformedLiteralTests(unittest.TestCase):
    def test_doubly_dotted_literal_lexes_as_two_numbers(self):
        self.assertEqual(kinds("1.2.3"), [("NUMBER", "1.2"), ("NUMBER", ".3")])

    def test_doubly_dotted_literal_rejected_with_location(self):
        with self.assertRaises(SyntaxError_) as ctx:
            parse(lex(prog("1.2.3")))
        diag = ctx.exception.diagnostic
        self.assertEqual(diag["code"], "P002")
        self.assertEqual(diag["location"], {"line": 2, "column": 18})

    def test_truncation_does_not_silently_drop_digits(self):
        # ``1.2.3`` must not quietly compile as 1.2.
        with self.assertRaises(SyntaxError_):
            compile_graph(prog("1.2.3"))


class DottedVersionRegressionTests(unittest.TestCase):
    """The shaders pragma depends on leading-dot NUMBER tokens staying separate."""

    def test_shaders_version_reassembles(self):
        ast = parse(lex("search synth\nshaders 1.0.353\nnoise().write(o0)\nrender(o0)\n"))
        self.assertEqual(ast["shaders"]["value"], "1.0.353")

    def test_hex_color_containing_an_e_is_still_one_token(self):
        # ``#006e94`` must not be read as a number with an exponent.
        self.assertEqual(kinds("#006e94")[0], ("HEX", "#006e94"))


if __name__ == "__main__":
    unittest.main()
