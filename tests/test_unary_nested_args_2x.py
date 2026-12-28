"""Unary ``-``/``+`` and nested call arguments in the 2.x DSL.

The reference front end (``reference/01-dsl-frontend.md`` §3 grammar and §4.4)
defines

    Unary          ::= '+' Unary | '-' Unary | Primary
    Primary        ::= ... | '(' Additive ')'

and constant-folds unary arithmetic at parse time into ``{type:'Number'}``.
So the guarantees pinned here are:

  * ``-0.5``, ``+2.0``, ``--1``, ``-+1``, ``+-1``, ``-(-0.5)``, ``((2.0))``,
    ``-(-(-3))``, ``-(2*-1)``, ``2*-1``, ``-180/2`` and ``---1`` each fold to
    the double an independent evaluation of the same expression yields, and the
    *compiled* ``effects`` uniforms carry exactly that double;
  * unary minus never joins the numeric lexeme (sign stays a token);
  * ``-0`` keeps its negative zero but still equals ``0`` numerically;
  * ``vec2(-1, -0.5)`` keeps both component values through compilation into a
    real ``vec2`` parameter (``media(imageSize: ...)``), and nested
    ``vec2(vec2(...), ...)`` keeps both levels instead of collapsing;
  * parenthesised nesting and chained unary signs are stable well past the
    depths the grammar is used with, without ``RecursionError`` or a wrong
    value;
  * ``1e-3`` is outside the grammar, so ``-1e-3`` is a deterministic ``P002``
    rejection (never a silently mis-valued number) and ``-0.001`` is the
    decimal spelling that does work;
  * unary ``+`` is the grammar's no-op: it is dropped, and on a non-number the
    operand is passed through unchanged (``-"a"`` is a ``P001``).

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


def prog(call):
    """A minimal well-formed program whose first chain element is ``call``."""
    return "search synth\n%s.write(o0)\nrender(o0)\n" % call


def arg(expr, key="scaleX"):
    ast = parse(lex(prog("noise(%s: %s)" % (key, expr))))
    return ast["plans"][0]["chain"][0]["kwargs"][key]


def number(expr):
    node = arg(expr)
    assert node["type"] == "Number", node
    return node["value"]


def evaluated(expr):
    """The constant this DSL expression must fold to, computed independently.

    The sub-grammar of signed/grouped numeric literals is a subset of Python's,
    so evaluating the same text is an independent oracle for the parser's
    parse-time folding (§4.4) rather than a restatement of it.
    """
    return float(eval(expr, {"__builtins__": {}}, {}))  # noqa: S307 - fixed literals


def effects_uniforms(expr):
    """Compile ``expr`` as the ``offsetX``/``offsetY`` pair of ``effects``.

    ``classicNoisedeck.effects`` declares both as signed floats in -100..100, so
    the value reaches the pass uniforms without the discrete-integer snapping
    that unrelated integer parameters apply.
    """
    src = ("search synth, classicNoisedeck\n"
           "noise().effects(offsetX: %s, offsetY: %s).write(o0)\n"
           "render(o0)\n" % (expr, expr))
    graph = compile_graph(src)
    passes = [p for p in graph["passes"] if p["func"] == "effects"]
    assert len(passes) == 1, graph["passes"]
    return passes[0]["uniforms"]["offsetX"], passes[0]["uniforms"]["offsetY"]


# Every case is paired with the constant an independent evaluation produces;
# the values are checked for consistency in ``test_cases_are_paired_with_their
# _evaluated_constant`` so the table cannot drift into a restatement.
CASES = (
    ("-0.5", -0.5),
    ("+2.0", 2.0),
    ("--1", 1.0),
    ("-+1", -1.0),
    ("+-1", -1.0),
    ("---1", -1.0),
    ("-(-0.5)", 0.5),
    ("((2.0))", 2.0),
    ("-(-(-3))", -3.0),
    ("-(2*-1)", 2.0),
    ("2*-1", -2.0),
    ("-180/2", -90.0),
)


class UnaryFoldingTests(unittest.TestCase):
    """Each unary expression folds to its evaluated constant, parsed *and* compiled."""

    def test_cases_are_paired_with_their_evaluated_constant(self):
        self.assertGreaterEqual(len(CASES), 12)
        for expr, expected in CASES:
            with self.subTest(expr=expr):
                self.assertEqual(expected, evaluated(expr), expr)
        # Non-vacuity: the table really does reach both signs.
        self.assertTrue(any(v < 0 for _e, v in CASES))
        self.assertTrue(any(v > 0 for _e, v in CASES))

    def test_parsed_value_matches_the_evaluated_constant(self):
        for expr, expected in CASES:
            with self.subTest(expr=expr):
                self.assertEqual(number(expr), expected)
                self.assertEqual(number(expr), evaluated(expr))

    def test_compiled_uniform_matches_the_evaluated_constant(self):
        for expr, expected in CASES:
            with self.subTest(expr=expr):
                pair = effects_uniforms(expr)
                self.assertEqual(pair, (expected, expected))
                self.assertEqual(pair, (evaluated(expr), evaluated(expr)))

    def test_sign_is_never_baked_into_the_number_lexeme(self):
        for expr in ("-0.5", "--1", "-(-0.5)", "+2.0"):
            with self.subTest(expr=expr):
                for tok in lex(expr):
                    if tok["type"] == "NUMBER":
                        self.assertFalse(tok["lexeme"].startswith(("-", "+")), tok)

    def test_negative_zero_keeps_its_sign_but_equals_zero(self):
        value = number("-0")
        self.assertEqual(value, 0.0)
        self.assertEqual(math.copysign(1.0, value), -1.0)
        self.assertEqual(number("--0"), 0.0)
        self.assertEqual(effects_uniforms("-0"), (0.0, 0.0))


class NestedCallArgumentTests(unittest.TestCase):
    """Negative components inside nested calls survive instead of collapsing."""

    def test_negative_vector_components(self):
        node = arg("vec2(-1, -0.5)")
        self.assertEqual(node["type"], "Call")
        self.assertEqual(node["name"], "vec2")
        self.assertEqual([a["value"] for a in node["args"]],
                         [evaluated("-1"), evaluated("-0.5")])

    def test_negative_vector_components_reach_the_compiled_uniform(self):
        src = ("search synth\n"
               "media(imageSize: vec2(-1, -0.5)).write(o0)\n"
               "render(o0)\n")
        graph = compile_graph(src)
        passes = [p for p in graph["passes"] if p["func"] == "media"]
        self.assertEqual(len(passes), 1)
        self.assertEqual(list(passes[0]["uniforms"]["imageSize"]),
                         [evaluated("-1"), evaluated("-0.5")])
        self.assertEqual([-1, -0.5], list(passes[0]["uniforms"]["imageSize"]))

    def test_nested_vectors_keep_both_levels(self):
        node = arg("vec2(vec2(-1, -0.5), vec2(+2.0, --1))")
        outer = [a for a in node["args"]]
        self.assertEqual([a["name"] for a in outer], ["vec2", "vec2"])
        self.assertEqual([a["value"] for a in outer[0]["args"]],
                         [evaluated("-1"), evaluated("-0.5")])
        self.assertEqual([a["value"] for a in outer[1]["args"]],
                         [evaluated("+2.0"), evaluated("--1")])

    def test_array_literal_with_signed_elements(self):
        node = arg("[(--1), +2.0, -0.5]")
        self.assertEqual(node["type"], "ArrayLiteral")
        self.assertEqual([e["value"] for e in node["elements"]],
                         [evaluated("(--1)"), evaluated("+2.0"), evaluated("-0.5")])

    def test_parenthesized_arguments_in_call_position(self):
        self.assertEqual([a["value"] for a in arg("vec2((-1), (-0.5))")["args"]],
                         [evaluated("(-1)"), evaluated("(-0.5)")])

    def test_deep_nesting_does_not_recurse_away(self):
        depth = 64
        self.assertEqual(number("(" * depth + "-0.5" + ")" * depth), -0.5)
        self.assertEqual(number("-" * depth + "0.5"), 0.5)
        self.assertEqual(number("-" * (depth + 1) + "0.5"), -0.5)
        self.assertEqual(number("-(" * 32 + "0.25" + ")" * 32), 0.25)

    def test_deeply_nested_call_arguments_do_not_recurse_away(self):
        depth = 32
        node = arg("vec2(" * depth + "-0.5" + ", 0)" * depth)
        inner = node
        for _ in range(depth):
            self.assertEqual(inner["name"], "vec2")
            inner = inner["args"][0]
        self.assertEqual(inner["value"], -0.5)


class ExponentSpellingTests(unittest.TestCase):
    """``1e-3`` is out of grammar: ``-1e-3`` must reject, not mis-value."""

    def test_minus_exponent_is_a_deterministic_rejection(self):
        seen = []
        for _ in range(2):
            with self.assertRaises(SyntaxError_) as ctx:
                parse(lex(prog("noise(scaleX: -1e-3)")))
            diag = ctx.exception.diagnostic
            self.assertEqual(diag["code"], "P002")
            seen.append((diag["message"], diag["location"]))
        self.assertEqual(seen[0], seen[1])

    def test_decimal_spelling_is_accepted_with_the_same_value(self):
        self.assertEqual(number("-0.001"), evaluated("-0.001"))
        self.assertEqual(effects_uniforms("-0.001"),
                         (evaluated("-0.001"), evaluated("-0.001")))


class UnaryPlusIsNoOpTests(unittest.TestCase):
    """Rule ``Unary ::= '+' Unary | ...``: plus adds nothing and drops nothing."""

    def test_plus_leaves_a_number_unchanged(self):
        self.assertEqual(number("+2.0"), evaluated("+2.0"))
        self.assertEqual(number("++2.0"), evaluated("++2.0"))

    def test_plus_passes_a_non_number_through_unchanged(self):
        node = arg('+"a"')
        self.assertEqual((node["type"], node["value"]), ("String", "a"))

    def test_minus_on_a_non_number_is_rejected(self):
        with self.assertRaises(SyntaxError_) as ctx:
            parse(lex(prog('noise(scaleX: -"a")')))
        self.assertEqual(ctx.exception.diagnostic["code"], "P001")


if __name__ == "__main__":
    unittest.main()
