#!/usr/bin/env python3
"""Operator precedence, unary chains, zero-divisor deferral and Math.PI parity.

Pins the stable noisemaker 2.x core expression contract (``parser.js``
``parseAdditive``/``parseMultiplicative``) for the port:

  * ``*``/``/`` bind tighter than ``+``/``-``; both levels fold left-to-right,
    so ``1 + 2 * 3`` is ``7``, ``(1 + 2) * 3`` is ``9``, ``10 - 3 - 2`` is
    ``5`` and ``20 / 4 / 2`` is ``2.5``;
  * ``parseUnary`` is right-recursive: ``--5`` is ``5``, ``-+3`` is ``-3``,
    ``+-2`` is ``-2`` and both ``-5``/``+5`` keep their sign;
  * a zero divisor is never folded: ``1 / 0`` and ``0 / 0`` stay
    ``{type: 'Binary', op: '/', left, right}`` (inf/NaN surface later, at draw
    time), while ``1 / 2`` and ``0 * 5`` fold to ``Number``;
  * ``Math.PI`` is a numeric constant (also under unary minus and in a
    product) while ``Math.E`` remains a ``Member`` node;
  * arithmetic on a non-number rejects with ``Expected number``, an unclosed
    ``(`` rejects with ``P002``, and a comment inside a binary expression is
    not skipped;
  * the port's nesting guard still bounds paren/unary depth with ``P001``
    rather than ``RecursionError``.

Stdlib ``unittest`` only -- no Blender, no pytest, no third-party packages.
"""
import math
import os
import sys
import unittest

ROOT = os.path.dirname(os.path.dirname(os.path.abspath(__file__)))
sys.path.insert(0, os.path.join(ROOT, "blender"))

from noisemaker_blender.compiler.lexer import lex, SyntaxError_ as LexError      # noqa: E402
from noisemaker_blender.compiler.parser import SyntaxError_ as ParseError       # noqa: E402
from noisemaker_blender.compiler.parser import MAX_EXPRESSION_DEPTH, parse      # noqa: E402
from noisemaker_blender.compiler import draws                                   # noqa: E402
from noisemaker_blender.compiler import CompilationError, compile_graph        # noqa: E402


def prog(expr):
    return "search synth\nnoise(scaleX: %s).write(o0)\nrender(o0)\n" % expr


def kwarg(expr):
    ast = parse(lex(prog(expr)))
    return ast["plans"][0]["chain"][0]["kwargs"]["scaleX"]


def number(expr):
    node = kwarg(expr)
    assert node["type"] == "Number", node
    return node["value"]


def parsed(expr):
    return parse(lex(prog(expr)))


def parse_src(src):
    return parse(lex(src))


class PrecedenceAndAssociativityTests(unittest.TestCase):
    def test_multiplicative_binds_before_additive(self):
        self.assertEqual(number("1 + 2 * 3"), 7)
        self.assertEqual(number("2 * 3 + 1"), 7)
        self.assertEqual(number("2 - 3 * 4"), -10)
        self.assertNotEqual(number("1 + 2 * 3"), 9)

    def test_parens_group_across_levels(self):
        self.assertEqual(number("(1 + 2) * 3"), 9)
        self.assertEqual(number("1 + 2 * 3"), 7)
        self.assertEqual(number("((1 + 2) * (3 - 1)) / ((2))"), 3)

    def test_additive_and_multiplicative_are_left_associative(self):
        self.assertEqual(number("10 - 3 - 2"), 5)
        self.assertNotEqual(number("10 - (3 - 2)"), 5)
        self.assertEqual(number("20 / 4 / 2"), 2.5)
        self.assertNotEqual(number("20 / (4 / 2)"), 2.5)
        self.assertEqual(number("100 / 10 / 2"), 5)
        self.assertIsInstance(number("20 / 4 / 2"), float)

    def test_precedence_is_visible_in_a_deferred_tree(self):
        node = kwarg("rand(0, 1) + 2 * 3")
        self.assertEqual(node["type"], "Binary")
        self.assertEqual(node["op"], "+")
        self.assertEqual((node["right"]["type"], node["right"]["value"]), ("Number", 6))


class ChainedUnaryTests(unittest.TestCase):
    def test_single_sign_and_chains_fold_to_the_literal_sign(self):
        self.assertEqual(number("-5"), -5)
        self.assertEqual(number("+5"), 5)
        self.assertEqual(number("--5"), 5)
        self.assertEqual(number("-+3"), -3)
        self.assertEqual(number("+-2"), -2)

    def test_chains_nest_on_a_deferred_operand(self):
        node = kwarg("--rand(0, 1)")
        self.assertEqual(node["type"], "Unary")
        self.assertEqual(node["arg"]["type"], "Unary")

    def test_unary_binds_tighter_than_the_product(self):
        self.assertEqual(number("-2 * 3"), -6)
        self.assertEqual(number("2 * -3"), -6)
        self.assertEqual(number("-(1 + 2) * 3"), -9)


class ZeroDivisorDeferralTests(unittest.TestCase):
    def assertDeferredDivision(self, expr, left, right):
        node = kwarg(expr)
        self.assertEqual(node["type"], "Binary", node)
        self.assertEqual(node["op"], "/", node)
        self.assertNotIn("value", node)
        self.assertEqual((node["left"]["type"], node["left"]["value"]), ("Number", left))
        self.assertEqual((node["right"]["type"], node["right"]["value"]), ("Number", right))

    def test_zero_divisor_stays_a_binary_node(self):
        # Not folded to inf/NaN: the tree itself is the contract.
        self.assertDeferredDivision("1 / 0", 1, 0)
        self.assertDeferredDivision("0 / 0", 0, 0)

    def test_nonzero_division_and_zero_product_still_fold(self):
        self.assertEqual(number("1 / 2"), 0.5)
        self.assertEqual(number("0 * 5"), 0)
        self.assertEqual(number("0 / 2"), 0)

    def test_grouped_or_signed_zero_divisor_is_still_deferred(self):
        for expr, left in (("1 / (0)", 1), ("2 / (1 - 1)", 2), ("-1 / 0", -1),
                           ("0 / -0", 0)):
            with self.subTest(expr=expr):
                self.assertDeferredDivision(expr, left, 0)

    def test_deferred_division_survives_an_outer_product(self):
        node = kwarg("1 / 0 * 2")
        self.assertEqual((node["type"], node["op"]), ("Binary", "*"))
        self.assertEqual((node["left"]["type"], node["left"]["op"]), ("Binary", "/"))
        self.assertEqual(node["right"]["value"], 2)

    def test_zero_divisor_reaches_draw_time_as_a_deferred_error(self):
        # The draw evaluator raises for a zero divisor (nonFinite) rather than
        # returning inf/NaN; the parser only defers the node.
        for expr in ("1 / 0", "-1 / 0", "0 / 0"):
            with self.subTest(expr=expr):
                with self.assertRaises(draws.DrawError) as ctx:
                    draws.resolve(kwarg(expr), 3, "k", {}, None, {}, None)
                self.assertEqual(str(ctx.exception), "division by zero")
                self.assertTrue(ctx.exception.non_finite)


class SeedZeroDivisorTests(unittest.TestCase):
    """A ``_seed`` zero divisor is an S012 literal, never an S013 random draw."""

    def compile_src(self, src):
        try:
            compile_graph(src)
        except CompilationError as error:
            return [(d["code"], d.get("identifier")) for d in error.diagnostics]
        return []

    def test_literal_zero_divisor_seed_is_s012_at_the_deferred_node(self):
        # The raw kwarg is validated, so the seed never folds: the diagnostic
        # points at the deferred Binary and names it ``[Binary]``.
        for expr in ("1/0", "0/0", "-1/0"):
            with self.subTest(expr=expr):
                diag = self.compile_src(
                    "search synth, filter\nnoise(_seed: %s).write(o0)\nrender(o0)\n" % expr)
                self.assertEqual(diag, [("S012", "[Binary]")])

    def test_random_divisor_seed_is_s013(self):
        diag = self.compile_src(
            "search synth, filter\nnoise(_seed: rand(0, 1) / 0).write(o0)\nrender(o0)\n")
        self.assertEqual(diag, [("S013", "noise")])

    def test_a_divisor_of_a_deferred_literal_stays_s012(self):
        diag = self.compile_src(
            "search synth, filter\nnoise(_seed: 1/0 + 1).write(o0)\nrender(o0)\n")
        self.assertEqual(diag, [("S012", "[Binary]")])

    def test_signed_and_grouped_zero_divisors_also_stay_s012_binary(self):
        # Distinct control: no seeding site folds, whatever the spelling of the
        # divisor, while a whole-number literal seed still compiles cleanly.
        for expr in ("2 / (1 - 1)", "0 / -0"):
            with self.subTest(expr=expr):
                self.assertEqual(
                    self.compile_src(
                        "search synth, filter\nnoise(_seed: %s).write(o0)\nrender(o0)\n" % expr),
                    [("S012", "[Binary]")])
        self.assertEqual(
            self.compile_src(
                "search synth, filter\nnoise(_seed: 7).write(o0)\nrender(o0)\n"), [])

    def test_part_use_never_folds_a_literal_zero_divisor(self):
        # use() reports on the use node, so its identifier is ``[Use]`` rather
        # than the deferred node's ``[Binary]``.
        for expr in ("1/0", "0/0", "-1/0"):
            with self.subTest(expr=expr):
                diag = self.compile_src(
                    "search synth, filter\npart p { noise() }\n"
                    "use(p, _seed: %s).write(o0)\nrender(o0)\n" % expr)
                self.assertEqual(diag, [("S012", "[Use]")])

    def test_part_use_random_divisor_seed_is_s013(self):
        diag = self.compile_src(
            "search synth, filter\npart p { noise() }\n"
            "use(p, _seed: rand(0, 1) / 0).write(o0)\nrender(o0)\n")
        self.assertEqual(diag, [("S013", "[Use]")])

    def test_contains_random_separates_a_literal_divisor_from_a_draw(self):
        self.assertFalse(draws.contains_random(kwarg("1 / 0")))
        self.assertTrue(draws.contains_random(kwarg("rand(0, 1) / 0")))

    def test_folding_a_literal_divisor_produces_no_op_number(self):
        import noisemaker_blender.compiler.validator as validator
        folded = validator._zero_divisor_number(kwarg("1 / 0"))
        self.assertEqual((folded["type"], folded["value"]), ("Number", math.inf))
        self.assertNotIn("op", folded)
        self.assertEqual(folded["loc"], kwarg("1 / 0")["loc"])


class MathPiTests(unittest.TestCase):
    def test_pi_folds_to_a_numeric_constant(self):
        self.assertEqual(number("Math.PI"), math.pi)
        self.assertEqual(number("-Math.PI"), -math.pi)
        self.assertEqual(number("Math.PI * 2"), math.pi * 2)
        self.assertNotEqual(number("Math.PI"), 3)

    def test_pi_participates_in_grouping_and_precedence(self):
        self.assertEqual(number("Math.PI + 1 * 0"), math.pi)
        self.assertEqual(number("(Math.PI) * 2"), 2 * math.pi)

    def test_math_e_is_not_a_numeric_constant(self):
        node = kwarg("Math.E")
        self.assertEqual(node["type"], "Member")
        self.assertEqual(node["path"], ["Math", "E"])
        with self.assertRaises(ParseError) as ctx:
            parsed("let y = Math.E + 1")
        self.assertEqual(ctx.exception.diagnostic["code"], "P001")


class ArithmeticErrorTests(unittest.TestCase):
    def test_non_number_arithmetic_is_rejected(self):
        for src in ("search synth\nlet x = 2\nlet y = x + 1\nrender(o0)\n",
                    "search synth\nlet x = 2\nnoise(scaleX: x + 1).write(o0)\nrender(o0)\n"):
            with self.subTest(src=src.splitlines()[2]):
                with self.assertRaises(ParseError) as ctx:
                    parse_src(src)
                self.assertEqual(ctx.exception.diagnostic["code"], "P001")
                self.assertEqual(ctx.exception.diagnostic["message"], "Expected number")

    def test_unclosed_paren_in_arithmetic_is_p002(self):
        with self.assertRaises(ParseError) as ctx:
            parsed("noise(scaleX: (1 + 2).write(o0)")
        diag = ctx.exception.diagnostic
        self.assertEqual(diag["code"], "P002")
        self.assertGreaterEqual(diag["location"]["column"], 1)

    def test_comment_inside_a_binary_expression_is_not_skipped(self):
        lex(prog("1 /*c*/ + 2"))  # the lexer itself accepts the comment
        with self.assertRaises(ParseError) as ctx:
            parsed("1 /*c*/ + 2")
        self.assertEqual(ctx.exception.diagnostic["code"], "P002")
        # The rejection is about expression position: a comment before a value
        # is skipped, and the same arithmetic without the comment folds to 3.
        self.assertEqual(number("1 + 2"), 3)
        self.assertEqual(
            parse(lex("search synth\nnoise(scaleX: /*c*/ 1 + 2).write(o0)\nrender(o0)\n"))
            ["plans"][0]["chain"][0]["kwargs"]["scaleX"]["value"], 3)


class NestingGuardTests(unittest.TestCase):
    def test_depth_at_the_limit_parses(self):
        # The noise(scaleX: ...) wrapper is itself one enclosing call, so it
        # spends one of the shared MAX_EXPRESSION_DEPTH levels.
        depth = MAX_EXPRESSION_DEPTH - 1
        self.assertEqual(number("(" * depth + "1.5" + ")" * depth), 1.5)
        self.assertEqual(number("-" * depth + "0.5"), 0.5 * (-1 if depth % 2 else 1))

    def test_depth_past_the_limit_is_a_located_p001(self):
        depth = MAX_EXPRESSION_DEPTH + 1
        for expr in ("(" * depth + "1" + ")" * depth, "-" * depth + "1"):
            with self.subTest(kind=expr[0]):
                with self.assertRaises(ParseError) as ctx:
                    parsed(expr)
                diag = ctx.exception.diagnostic
                self.assertEqual(diag["code"], "P001")
                self.assertIn("nesting", diag["message"])
                self.assertGreaterEqual(diag["location"]["line"], 1)


if __name__ == "__main__":
    unittest.main()
