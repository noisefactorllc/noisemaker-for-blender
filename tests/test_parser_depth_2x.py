"""Expression nesting depth guard in the 2.x DSL parser.

The reference front end is a recursive-descent parser, so deeply nested
expressions are bounded by a fixed nesting budget (512): anything past it is an
ordinary located syntax error. A Python port that simply recurses dies with
``RecursionError`` -- an interpreter failure, not a diagnostic -- on input the
reference rejects with a diagnostic.

Nesting is counted per level: one parenthesized group, one array literal, or
one unary ``+``/``-`` is one level, so ``'(' * n`` and ``'[' * n`` are ``n``
levels while a fully mixed prefix of ``n`` signs/groups is also ``n`` levels.

Every snippet below sits on line 2 of an otherwise minimal program, so a
rejected snippet must report ``P001`` at ``line`` 2.

Stdlib ``unittest`` only; no Blender, no GL, no reference harness.
"""
import os
import sys
import unittest

ROOT = os.path.dirname(os.path.dirname(os.path.abspath(__file__)))
sys.path.insert(0, os.path.join(ROOT, "blender"))

from noisemaker_blender.compiler.lexer import lex                      # noqa: E402
from noisemaker_blender.compiler.parser import parse                  # noqa: E402
from noisemaker_blender.compiler.parser import SyntaxError_           # noqa: E402
from noisemaker_blender.compiler.parser import MAX_EXPRESSION_DEPTH   # noqa: E402

# Nesting the reference accepts with room to spare.
IN_BUDGET = 64

# The exact budget boundary.
AT_BUDGET = MAX_EXPRESSION_DEPTH          # 512 levels: accepted
OVER_BUDGET = MAX_EXPRESSION_DEPTH + 1    # 513 levels: rejected

# Depths named by the 2.x contract that must terminate cleanly.
CONTRACT_DEPTHS = (513, 1329)


def prog(expr):
    """A minimal well-formed program whose first chain element uses ``expr``."""
    return "search synth\nnoise(scale: %s).write(o0)\nrender(o0)\n" % expr


def parse_expr(expr):
    return parse(lex(prog(expr)))


def diagnostic(expr):
    with unittest.TestCase().assertRaises(SyntaxError_) as ctx:
        parse_expr(expr)
    found = ctx.exception.diagnostic
    assert set(found) >= {"code", "location", "message"}, found
    return found


def parens(n):
    return "(" * n + "1" + ")" * n


def brackets(n):
    return "[" * n + "1" + "]" * n


def unary(prefix, n):
    return prefix * n + "1"


def mixed(n):
    """``n`` alternating levels of unary sign and grouping: ``-(-( ... 1``."""
    prefix = "".join("-" if i % 2 == 0 else "(" for i in range(n))
    return prefix + "1" + ")" * (n // 2)


SHAPES = {
    "parens": parens,
    "brackets": brackets,
    "unary_minus": lambda n: unary("-", n),
    "unary_plus": lambda n: unary("+", n),
    "mixed_unary_parens": mixed,
}


class WithinBudgetTests(unittest.TestCase):
    """Nesting up to and including the budget is ordinary, accepted syntax."""

    def assert_parses(self, expr):
        ast = parse_expr(expr)
        self.assertEqual(ast["plans"][0]["chain"][0]["name"], "noise")

    def test_parenthesized_expression(self):
        self.assert_parses(parens(IN_BUDGET))

    def test_array_literal(self):
        self.assert_parses(brackets(IN_BUDGET))

    def test_unary_chains(self):
        for prefix in ("-", "+"):
            with self.subTest(prefix=prefix):
                self.assert_parses(unary(prefix, IN_BUDGET))

    def test_mixed_unary_and_grouping(self):
        self.assert_parses(mixed(IN_BUDGET))

    def test_exact_budget_is_accepted(self):
        # A budget of 512 must accept 512 levels of each shape, not half of it.
        for shape, build in sorted(SHAPES.items()):
            with self.subTest(shape=shape):
                self.assert_parses(build(AT_BUDGET))

    def test_one_below_budget_is_accepted(self):
        for shape, build in sorted(SHAPES.items()):
            with self.subTest(shape=shape):
                self.assert_parses(build(AT_BUDGET - 1))


class OverBudgetTests(unittest.TestCase):
    """Nesting past the budget is a located syntax error, never a crash."""

    def test_shapes_are_covered(self):
        self.assertEqual(sorted(SHAPES), sorted(
            ["parens", "brackets", "unary_minus", "unary_plus",
             "mixed_unary_parens"]))

    def test_one_past_budget_is_rejected(self):
        for shape, build in sorted(SHAPES.items()):
            with self.subTest(shape=shape):
                found = diagnostic(build(OVER_BUDGET))
                self.assertEqual(found["code"], "P001")
                self.assertEqual(found["location"]["line"], 2)

    def test_excessive_nesting_reports_located_error(self):
        for shape, build in sorted(SHAPES.items()):
            for n in CONTRACT_DEPTHS:
                with self.subTest(shape=shape, n=n):
                    found = diagnostic(build(n))
                    self.assertEqual(found["code"], "P001")
                    self.assertEqual(found["location"]["line"], 2)
                    self.assertIsInstance(found["location"]["column"], int)
                    self.assertGreater(found["location"]["column"], 0)
                    self.assertIn("nesting", found["message"].lower())
                    self.assertIn(str(MAX_EXPRESSION_DEPTH), found["message"])

    def test_message_is_self_locating(self):
        # The message body repeats the position, so a log line stands alone.
        found = diagnostic(parens(OVER_BUDGET))
        loc = found["location"]
        self.assertIn("line %d" % loc["line"], found["message"])
        self.assertIn("col %d" % loc["column"], found["message"])


class RecursionLimitTests(unittest.TestCase):
    """The depth guard must not leave Blender's process-wide limit changed."""

    def test_limit_is_restored_after_deep_parse(self):
        before = sys.getrecursionlimit()
        parse_expr(parens(AT_BUDGET))
        self.assertEqual(sys.getrecursionlimit(), before)

        before = sys.getrecursionlimit()
        diagnostic(parens(OVER_BUDGET))
        self.assertEqual(sys.getrecursionlimit(), before)

    def test_low_limit_still_reaches_budget(self):
        before = sys.getrecursionlimit()
        try:
            sys.setrecursionlimit(1000)
            ast = parse_expr(brackets(AT_BUDGET))
            self.assertEqual(ast["plans"][0]["chain"][0]["name"], "noise")
        finally:
            sys.setrecursionlimit(before)


if __name__ == "__main__":
    unittest.main()
