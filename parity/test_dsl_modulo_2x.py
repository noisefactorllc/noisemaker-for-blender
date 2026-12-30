"""``%`` (PERCENT) modulo parity for the 2.x DSL lexer and parser.

Pinned to the live noisemaker 2.x reference (569f3f93dc):

  * ``%`` lexes to ``PERCENT`` at multiplicative precedence, alongside ``*`` and
    ``/``, and binds left-associatively.
  * Remainder is truncating (``math.fmod`` / JS ``%`` / Rust ``%``), so the sign
    follows the dividend: ``-7 % 3 == -1`` and ``7 % -3 == 1``, *not* Python's
    floored modulo results (2 and -2).
  * ``x % 0`` is not folded: the parser keeps a deferred
    ``Binary(op="%", ...)`` node instead of raising or producing NaN/0.
  * ``/`` stays real scalar division even for integer operands: ``1 / 4 == 0.25``.

Stdlib ``unittest`` only; no Blender, no GL, no reference harness.
"""
import os
import sys
import unittest

ROOT = os.path.dirname(os.path.dirname(os.path.abspath(__file__)))
sys.path.insert(0, os.path.join(ROOT, "blender"))

from noisemaker_blender.compiler.compile import compile as compile_source  # noqa: E402
from noisemaker_blender.compiler.lexer import lex  # noqa: E402
from noisemaker_blender.compiler.parser import parse  # noqa: E402

# A one-chain program whose colour argument is the expression under test.
PROGRAM = (
    "search synth\n"
    "solid(color: %s).write(o0)\n"
    "render(o0)\n"
)


def color_node(expression):
    program = parse(lex(PROGRAM % expression))
    return program["plans"][0]["chain"][0]["kwargs"]["color"]


def color_value(expression):
    return color_node(expression)["value"]


def diagnostics(expression):
    return compile_source(PROGRAM % expression).get("diagnostics") or []


def errors(expression):
    return [d for d in diagnostics(expression) if d.get("severity") == "error"]


class PercentTokenTests(unittest.TestCase):
    def test_percent_lexes_to_percent_token(self):
        self.assertEqual(
            [(t["type"], t["lexeme"]) for t in lex("7 % 3")],
            [("NUMBER", "7"), ("PERCENT", "%"), ("NUMBER", "3"), ("EOF", "")],
        )

    def test_percent_sits_with_star_and_slash(self):
        for src, expected in (("*", "STAR"), ("/", "SLASH"), ("%", "PERCENT")):
            with self.subTest(op=src):
                self.assertEqual(lex("a %s b" % src)[1]["type"], expected)


class TruncatingRemainderTests(unittest.TestCase):
    def test_positive_remainder(self):
        self.assertEqual(color_value("7 % 3"), 1)

    def test_negative_dividend_keeps_negative_sign(self):
        # Python's -7 % 3 is 2; the DSL must yield -1.
        self.assertEqual(color_value("-7 % 3"), -1)

    def test_negative_divisor_keeps_positive_sign(self):
        # Python's 7 % -3 is -2; the DSL must yield 1.
        self.assertEqual(color_value("7 % -3"), 1)

    def test_fractional_dividend(self):
        self.assertEqual(color_value("5.5 % 2"), 1.5)

    def test_binds_tighter_than_addition_and_left_associatively(self):
        self.assertEqual(color_value("1 + 7 % 3 * 2"), 3)

    def test_left_associative_chain(self):
        # Left fold: (10 % 4) % 3 == 2. A right fold would give 10 % 1 == 0.
        self.assertEqual(color_value("10 % 4 % 3"), 2)

    def test_reference_chain_from_oracle(self):
        self.assertEqual(color_value("10 % 6 % 3"), 1)


class DeferredModuloTests(unittest.TestCase):
    def test_modulo_by_zero_is_deferred_not_folded(self):
        node = color_node("7 % 0")

        self.assertEqual(node["type"], "Binary")
        self.assertEqual(node["op"], "%")
        self.assertEqual((node["left"]["type"], node["left"]["value"]), ("Number", 7))
        self.assertEqual((node["right"]["type"], node["right"]["value"]), ("Number", 0))

    def test_modulo_by_zero_does_not_fold_to_nan(self):
        node = color_node("7 % 0")

        self.assertNotIn("value", node)

    def test_infinite_dividend_defers_instead_of_raising(self):
        # math.fmod(inf, 3) raises ValueError; JS gives NaN, so the parser keeps
        # the Binary deferred and the evaluator reports a diagnostic.
        node = color_node("(1 / 0) % 3")

        self.assertEqual(node["type"], "Binary")
        self.assertEqual(node["op"], "%")
        self.assertEqual(errors("(1 / 0) % 3"), [])


class RealDivisionTests(unittest.TestCase):
    def test_integer_operands_use_real_division(self):
        value = color_value("1 / 4")

        self.assertEqual(value, 0.25)
        self.assertIsInstance(value, float)


class PipelineTests(unittest.TestCase):
    """The deferred ``%`` node must survive validator + random expansion.

    ``solid(color:)`` warns S002 when a folded value falls outside 0..1, which
    also fires for the reference ``1 / 4``; these checks look at
    ``severity == "error"`` unless a specific code is asserted.
    """

    def test_modulo_compiles_without_a_keyerror(self):
        for expression in ("rand() % 3", "(rand() + 1) % 3", "7 % 3"):
            with self.subTest(expression=expression):
                self.assertEqual(errors(expression), [])

    def test_literal_modulo_by_zero_compiles_and_stays_deferred(self):
        # A literal expression is never handed to the draw resolver, so the
        # deferred Binary just flows through: no error, no crash.
        self.assertEqual(errors("7 % 0"), [])

    def test_random_modulo_by_zero_reports_a_diagnostic_not_a_crash(self):
        found = [d for d in diagnostics("rand() % 0") if d["severity"] == "error"]

        self.assertEqual([d["code"] for d in found], ["S012"])
        self.assertIn("modulo by zero", found[0]["message"])

    def test_division_by_zero_keeps_its_own_message(self):
        # The modulo guard must not repaint the existing '/' diagnostic.
        found = [d for d in diagnostics("rand() / 0") if d["severity"] == "error"]

        self.assertEqual([d["code"] for d in found], ["S012"])
        self.assertIn("division by zero", found[0]["message"])


if __name__ == "__main__":
    unittest.main()
