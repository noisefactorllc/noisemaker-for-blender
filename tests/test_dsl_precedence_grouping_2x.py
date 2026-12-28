"""Operator precedence, chained unary and parenthesised grouping in the 2.x DSL.

The reference front end (``reference/01-dsl-frontend.md`` §3 grammar and §4.4)
pins exactly three arithmetic levels and no others:

    Additive       ::= Multiplicative (('+'|'-') Multiplicative)*
    Multiplicative ::= Unary (('*'|'/') Unary)*
    Unary          ::= '+' Unary | '-' Unary | Primary
    Primary        ::= ... | '(' Additive ')'

§4.4 adds that the three levels are constant-folded at parse time in IEEE-754
double, "evaluation order is strictly left-to-right within each precedence
level", and that unary binds tightest while ``()`` groups.  §3's note states
outright that there is *no* comparison/boolean/relational operator grammar.

So the guarantees pinned here are:

  * ``*`` and ``/`` bind tighter than ``+`` and ``-``, and mixed chains match
    an independent evaluation of the same text;
  * ``+ - * /`` associate left-to-right (``100 / 10 / 2`` is ``5``, not
    ``20``; ``3 - 2 - 1`` is ``0`` but ``3 - (2 - 1)`` is ``2``);
  * unary binds tightest, so ``-2 * 3`` negates the literal and
    ``-rand(0,1) * 0 + 4`` is ``4`` while ``-(rand(0,1) * 0 + 4)`` is ``-4``;
  * chained unary is nested, not collapsed (``--x`` is minus of minus), unary
    ``+`` is dropped, and on a literal the whole chain folds to the double an
    independent evaluation gives;
  * ``()`` only groups: parens are transparent to the resulting node, nest to
    at least 128 levels, and group correctly inside call arguments, array
    literals, ``let`` bindings and ``if`` conditions;
  * because the grammar has no boolean operators, ``!true`` / ``&&`` / ``||``
    / ``==`` are deterministic rejections with a 1-based location, never a
    silently mis-grouped expression;
  * folded doubles and resolved deferred (``Random``) expressions reach the
    compiled uniforms with the same grouping the AST shows.

Stdlib ``unittest`` only; no Blender, no GL, no reference harness.
"""
import math
import os
import sys
import unittest

ROOT = os.path.dirname(os.path.dirname(os.path.abspath(__file__)))
sys.path.insert(0, os.path.join(ROOT, "blender"))

from noisemaker_blender.compiler.lexer import lex, SyntaxError_ as LexerSyntaxError   # noqa: E402
from noisemaker_blender.compiler.parser import parse, SyntaxError_ as ParserSyntaxError  # noqa: E402
from noisemaker_blender.compiler.compiler import compile_graph  # noqa: E402
from noisemaker_blender.compiler import draws                   # noqa: E402


def prog(call):
    """A minimal well-formed program whose first chain element is ``call``."""
    return "search synth\n%s.write(o0)\nrender(o0)\n" % call


def kwarg(expr, key="scaleX"):
    """The AST node a call kwarg value ``expr`` parses to."""
    ast = parse(lex(prog("noise(%s: %s)" % (key, expr))))
    return ast["plans"][0]["chain"][0]["kwargs"][key]


def number(expr):
    node = kwarg(expr)
    assert node["type"] == "Number", node
    return node["value"]


def shape(node):
    """A compact, total rendering of the expression tree under test.

    Node types the grammar can produce for these expressions are all covered;
    anything else fails the test rather than passing through opaquely.
    """
    kind = node["type"]
    if kind == "Number":
        return repr(node["value"])
    if kind == "Boolean":
        return "bool(%s)" % node["value"]
    if kind == "Random":
        return "R"
    if kind == "Unary":
        return "-(%s)" % shape(node["arg"])
    if kind == "Binary":
        return "(%s %s %s)" % (shape(node["left"]), node["op"], shape(node["right"]))
    if kind == "Call":
        return "%s(%s)" % (node["name"], ", ".join(shape(a) for a in node["args"]))
    if kind == "ArrayLiteral":
        return "[%s]" % ", ".join(shape(e) for e in node["elements"])
    raise AssertionError("unexpected node type %r in %r" % (kind, node))


def evaluated(expr):
    """The double this expression must fold to, computed independently.

    The signed/grouped numeric sub-grammar is a subset of Python's, so
    evaluating the same text is an independent oracle for the parser's
    parse-time folding (§4.4) rather than a restatement of it.
    """
    return float(eval(expr, {"__builtins__": {}}, {}))  # noqa: S307 - fixed literals


def uniforms(expr):
    """Compile ``expr`` as both ``effects`` offset uniforms (-100..100 floats)."""
    src = ("search synth, classicNoisedeck\n"
           "noise().effects(offsetX: %s, offsetY: %s).write(o0)\n"
           "render(o0)\n" % (expr, expr))
    graph = compile_graph(src)
    passes = [p for p in graph["passes"] if p["func"] == "effects"]
    assert len(passes) == 1, graph["passes"]
    return passes[0]["uniforms"]["offsetX"], passes[0]["uniforms"]["offsetY"]


def resolved(expr, seed=11):
    """Resolve a deferred (``Random``-bearing) kwarg the way the validator does."""
    return draws.resolve(kwarg(expr), seed, "k", {}, None, {}, None)["value"]


# (expression, folded value) -- the value column is re-derived by ``evaluated``
# in ``test_mixed_chains_match_an_independent_evaluation`` so the table cannot
# drift into a restatement of the parser.
PRECEDENCE_CASES = (
    ("1 + 2 * 3", 7.0),
    ("2 * 3 + 1", 7.0),
    ("2 - 3 * 4", -10.0),
    ("2 * 3 - 4 / 2 + 1", 5.0),
    ("1 + 2 - 3 * 4 / 2", -3.0),
    ("2 * (3 + 4) / 7", 2.0),
    ("2 * 3 / 4", 1.5),
    ("8 / 4 * 2", 4.0),
    ("10 - 2 - 3", 5.0),
    ("100 / 10 / 2", 5.0),
    ("3 - 2 - 1", 0.0),
    ("1.5 + 2.25 * 4", 10.5),
)


class PrecedenceTests(unittest.TestCase):
    """``*``/``/`` bind tighter than ``+``/``-``; both levels go left-to-right."""

    def test_mixed_chains_match_an_independent_evaluation(self):
        self.assertGreaterEqual(len(PRECEDENCE_CASES), 12)
        for expr, expected in PRECEDENCE_CASES:
            with self.subTest(expr=expr):
                self.assertEqual(expected, evaluated(expr), expr)
                self.assertEqual(number(expr), evaluated(expr))
                self.assertEqual(uniforms(expr), (expected, expected))

    def test_grouping_changes_the_result_or_it_would_not_be_tested(self):
        # Non-vacuity: each pair below must actually differ from its ungrouped form.
        pairs = (
            ("(1 + 2) * 3", "1 + 2 * 3"),
            ("100 / (10 / 2)", "100 / 10 / 2"),
            ("3 - (2 - 1)", "3 - 2 - 1"),
            ("2 * (3 + 4) / 7", "2 * 3 + 4 / 7"),
        )
        for grouped, ungrouped in pairs:
            with self.subTest(grouped=grouped):
                self.assertNotEqual(number(grouped), number(ungrouped))
                self.assertEqual(number(grouped), evaluated(grouped))
                self.assertEqual(number(ungrouped), evaluated(ungrouped))

    def test_multiplication_is_parsed_before_addition_not_merely_folded(self):
        # A deferred operand cannot be folded, so the tree itself must show the
        # grouping: R + 2 * 3 keeps the literal product as one operand.
        self.assertEqual(shape(kwarg("rand(0, 1) + 2 * 3")), "(R + 6)")
        self.assertEqual(shape(kwarg("rand(0, 1) * 2 + 3")), "((R * 2) + 3)")
        self.assertEqual(shape(kwarg("2 * rand(0, 1) + 3 * 4")), "((2 * R) + 12)")

    def test_deferred_multiplicand_is_scaled_before_the_sum_is_added(self):
        # R * 0 + 5 is (R*0)+5 == 5; R * (0 + 5) is 5R, strictly below 5.
        self.assertEqual(resolved("rand(0, 1) * 0 + 5"), 5.0)
        self.assertLess(resolved("rand(0, 1) * (0 + 5)"), 5.0)

    def test_grouped_and_ungrouped_deferred_scaling_agree(self):
        # (0 + 6) folds to the literal 6, so both spellings produce the same
        # tree -- and therefore the same draw key and the same value.
        self.assertEqual(shape(kwarg("rand(0, 1) * (0 + 6)")),
                         shape(kwarg("rand(0, 1) * 6")))
        self.assertEqual(resolved("rand(0, 1) * (0 + 6)"), resolved("rand(0, 1) * 6"))
        # A group that keeps a live operand is a different tree and a different
        # draw key: (R + 0) * 6 must not be silently folded into R * 6.
        self.assertNotEqual(shape(kwarg("(rand(0, 1) + 0) * 6")),
                            shape(kwarg("rand(0, 1) * 6")))

    def test_pi_is_a_number_operand(self):
        self.assertEqual(number("Math.PI * 2"), math.pi * 2)
        self.assertEqual(number("Math.PI * 2"), evaluated("3.141592653589793 * 2"))
        self.assertEqual(number("-(Math.PI)"), -math.pi)

    def test_division_stays_float(self):
        self.assertEqual(number("1/3"), 1 / 3)
        self.assertIsInstance(number("1/3"), float)
        self.assertEqual(number("2*3/4"), 1.5)


class UnaryBindsTightestTests(unittest.TestCase):
    """``Unary`` sits below ``Primary`` and above ``Multiplicative``."""

    def test_sign_attaches_to_the_operand_not_the_product_or_sum(self):
        self.assertEqual(number("-2 * 3"), -6.0)
        self.assertEqual(number("2 * -3"), -6.0)
        self.assertEqual(number("-2 * -3"), 6.0)
        self.assertEqual(number("-2 * -3 * -1"), -6.0)
        self.assertEqual(number("2 - -3 * -4"), -10.0)
        self.assertEqual(number("3 - -2 - -1"), 6.0)

    def test_unary_applies_before_grouping_free_addition(self):
        # -(1+2)*3 == (-3)*3, never -( (1+2)*3 * 3 ) or -(1+2*3).
        self.assertEqual(number("-(1 + 2) * 3"), -9.0)
        self.assertEqual(number("-(1 + 2 * 3)"), -7.0)
        self.assertEqual(number("-(2)"), -2.0)
        self.assertEqual(number("2 - -3"), 5.0)

    def test_deferred_operand_shows_unary_inside_the_product(self):
        self.assertEqual(shape(kwarg("-rand(0, 1) * 2")), "(-(R) * 2)")
        self.assertEqual(shape(kwarg("2 * -rand(0, 1)")), "(2 * -(R))")
        self.assertEqual(shape(kwarg("-(rand(0, 1) * 2)")), "-((R * 2))")

    def test_unary_sign_is_not_hoisted_off_the_sum(self):
        # -R * 0 + 4 keeps the sign on R only: (-R)*0 + 4 == 4.
        self.assertEqual(resolved("-rand(0, 1) * 0 + 4"), 4.0)
        self.assertEqual(resolved("-(rand(0, 1) * 0 + 4)"), -4.0)


class ChainedUnaryTests(unittest.TestCase):
    """``Unary ::= '+' Unary | '-' Unary | Primary`` is right-recursive."""

    def test_chains_on_a_literal_fold_to_the_double(self):
        cases = ("--1", "-+1", "+-1", "---1", "--0.5", "-+0.5", "+-0.5",
                 "----1", "--+1", "-++1")
        for expr in cases:
            with self.subTest(expr=expr):
                self.assertEqual(number(expr), evaluated(expr))
                self.assertEqual(uniforms(expr), (evaluated(expr), evaluated(expr)))
        # The table must reach both signs.
        self.assertTrue(any(number(e) < 0 for e in cases))
        self.assertTrue(any(number(e) > 0 for e in cases))

    def test_double_negation_nests_instead_of_cancelling_at_parse_time(self):
        self.assertEqual(shape(kwarg("--rand(0, 1)")), "-(-(R))")
        self.assertEqual(shape(kwarg("---rand(0, 1)")), "-(-(-(R)))")
        self.assertEqual(shape(kwarg("-(-rand(0, 1))")), "-(-(R))")

    def test_unary_plus_is_dropped_from_a_chain(self):
        self.assertEqual(shape(kwarg("-+rand(0, 1)")), "-(R)")
        self.assertEqual(shape(kwarg("+-rand(0, 1)")), "-(R)")
        self.assertEqual(shape(kwarg("++++rand(0, 1)")), "R")
        # A dropped unary plus must not consume the operand that follows it.
        self.assertEqual(number("+1 + +2"), 3.0)
        self.assertEqual(number("-1 + +2"), 1.0)

    def test_chained_unary_inside_a_product_keeps_its_order(self):
        self.assertEqual(shape(kwarg("--rand(0, 1) * 2")), "(-(-(R)) * 2)")
        self.assertEqual(shape(kwarg("(-rand(0, 1)) * 2")), "(-(R) * 2)")

    def test_deep_chains_resolve_without_changing_the_sign_chain(self):
        # A deep chain must fold to a usable number at draw time: a chained
        # unary that mis-collapsed would leave a non-Number and raise instead.
        deep = "--" * 4 + "rand(0, 1)"
        self.assertTrue(0.0 <= resolved(deep) <= 1.0)
        self.assertAlmostEqual(resolved(deep), resolved(deep), places=12)
        for expr in ("--rand(0, 1) * 0 + 3", "-(-(-rand(0, 1))) * 0 + 3"):
            with self.subTest(expr=expr):
                self.assertEqual(resolved(expr), 3.0)

    def test_deep_unary_chains_do_not_recurse_away(self):
        for depth in (16, 64):
            with self.subTest(depth=depth):
                expr = "-" * depth + "0.5"
                self.assertEqual(number(expr), evaluated(expr))
        self.assertEqual(number("-" * 64 + "0.5"), 0.5)
        self.assertEqual(number("-" * 65 + "0.5"), -0.5)


class ParenthesizedGroupingTests(unittest.TestCase):
    """``Primary ::= ... | '(' Additive ')'`` -- grouping, nothing else."""

    def test_parens_are_transparent_to_the_resulting_node(self):
        cases = ("((2.0))", "((((5))))", "-(2)", "(1)")
        for expr in cases:
            with self.subTest(expr=expr):
                self.assertEqual(number(expr), evaluated(expr))
        self.assertEqual(kwarg("(rand(0, 1))")["type"], "Random")
        self.assertEqual(kwarg("(true)")["type"], "Boolean")
        self.assertEqual(kwarg("((false))")["value"], False)

    def test_nested_groups_across_levels(self):
        self.assertEqual(number("((1 + 2) * (3 - 1)) / ((2))"), 3.0)
        self.assertEqual(number("((1 + 2) * (3 - 1)) / ((2))"),
                         evaluated("((1 + 2) * (3 - 1)) / ((2))"))
        self.assertEqual(number("100/(10/2)"), 20.0)
        self.assertEqual(number("3 - (2 - 1)"), 2.0)
        self.assertEqual(number("-(-(-(2)))"), -2.0)

    def test_grouping_inside_call_arguments(self):
        node = kwarg("vec2((1 + 2) * 3, 1 + 2 * 3)")
        self.assertEqual(node["name"], "vec2")
        self.assertEqual([a["value"] for a in node["args"]], [9, 7])
        self.assertEqual(shape(kwarg("vec2(-(1 + 2) * 3, (1 + 2) * 3)")),
                         "vec2(-9, 9)")
        nested = kwarg("vec2(vec2((1 + 2) * 3, 1 + 2 * 3), 4)")
        self.assertEqual([a["value"] for a in nested["args"][0]["args"]], [9, 7])
        self.assertEqual(nested["args"][1]["value"], 4)

    def test_grouping_inside_array_literals(self):
        node = kwarg("[(1 + 1) * 3, 2 - 3 - 4, (2 - 3) - 4]")
        self.assertEqual(node["type"], "ArrayLiteral")
        self.assertEqual([e["value"] for e in node["elements"]], [6, -5, -5])
        self.assertEqual(kwarg("[((1 + 2) * 3) * (2 - 1)]")["elements"][0]["value"], 9.0)

    def test_grouping_in_let_bindings_and_if_conditions(self):
        src = ("search synth\n"
               "let a = 1 + 2 * 3\n"
               "let b = (1 + 2) * 3\n"
               "if (1 + 2 * 3) {\nnoise(scaleX: a).write(o0)\n}\n"
               "render(o0)\n")
        ast = parse(lex(src))
        self.assertEqual([v["expr"]["value"] for v in ast["vars"]], [7, 9])
        condition = [p for p in ast["plans"] if p["type"] == "IfStmt"][0]["condition"]
        self.assertEqual((condition["type"], condition["value"]), ("Number", 7))

    def test_deep_paren_nesting_does_not_recurse_away(self):
        for depth in (32, 64, 128):
            with self.subTest(depth=depth):
                self.assertEqual(number("(" * depth + "1.5" + ")" * depth), 1.5)
                self.assertEqual(number("(" * depth + "-2" + ")" * depth), -2.0)
        self.assertEqual(number("-(" * 32 + "0.25" + ")" * 32), 0.25)

    def test_unbalanced_parens_are_deterministic_rejections(self):
        seen = {}
        for src, code in (("(1 + 2", "P002"), ("1 + 2)", "P001"),
                          ("((1 + 2)", "P002"), ("()", "P001"), ("(())", "P001")):
            with self.subTest(src=src):
                diags = []
                for _ in range(2):
                    with self.assertRaises(ParserSyntaxError) as ctx:
                        parse(lex(prog("noise(scaleX: %s)" % src)))
                    diag = ctx.exception.diagnostic
                    self.assertEqual(diag["code"], code, diag)
                    self.assertGreaterEqual(diag["location"]["line"], 1)
                    self.assertGreaterEqual(diag["location"]["column"], 1)
                    diags.append((diag["message"], dict(diag["location"])))
                seen[src] = diags
        for src, diags in seen.items():
            self.assertEqual(diags[0], diags[1], src)


class NoBooleanOperatorGrammarTests(unittest.TestCase):
    """§3's note: there is no comparison/boolean/relational operator grammar."""

    def test_boolean_operators_are_lexical_rejections(self):
        for expr, code in (("!true", "L001"), ("!false", "L001"),
                           ("true && false", "L001"), ("true || false", "L001")):
            with self.subTest(expr=expr):
                with self.assertRaises(LexerSyntaxError) as ctx:
                    lex(prog("noise(scaleX: %s)" % expr))
                diag = ctx.exception.diagnostic
                self.assertEqual(diag["code"], code, diag)
                self.assertEqual(diag["stage"], "lexer")
                self.assertEqual(diag["location"]["line"], 2)
                # The same source fails identically when it goes through parse.
                with self.assertRaises(LexerSyntaxError) as again:
                    parse(lex(prog("noise(scaleX: %s)" % expr)))
                self.assertEqual(again.exception.diagnostic["code"], code)

    def test_comparison_spellings_are_parse_rejections(self):
        for expr in ("true == false", "not true"):
            with self.subTest(expr=expr):
                with self.assertRaises(ParserSyntaxError) as ctx:
                    parse(lex(prog("noise(scaleX: %s)" % expr)))
                self.assertEqual(ctx.exception.diagnostic["code"], "P002")

    def test_booleans_still_parse_and_do_not_take_unary_minus(self):
        self.assertEqual(kwarg("true")["value"], True)
        self.assertEqual(kwarg("false")["value"], False)
        # A leading unary plus is dropped, so the boolean survives it ...
        self.assertEqual(kwarg("+true")["type"], "Boolean")
        self.assertEqual(kwarg("+true")["value"], True)
        # ... but every '-' is a numeric operator and a boolean is not one.
        for expr in ("-true", "--true"):
            with self.subTest(expr=expr):
                with self.assertRaises(ParserSyntaxError) as ctx:
                    parse(lex(prog("noise(scaleX: %s)" % expr)))
                self.assertEqual(ctx.exception.diagnostic["code"], "P001")
        with self.assertRaises(ParserSyntaxError) as ctx:
            parse(lex(prog("noise(scaleX: true + 1)")))
        self.assertEqual(ctx.exception.diagnostic["code"], "P001")

    def test_arithmetic_on_a_non_number_operand_is_rejected(self):
        seen = []
        for expr in ("1 + scaleX", "scaleX * 2", '1 + "a"'):
            with self.subTest(expr=expr):
                with self.assertRaises(ParserSyntaxError) as ctx:
                    parse(lex(prog("noise(scaleX: %s)" % expr)))
                diag = ctx.exception.diagnostic
                self.assertEqual(diag["code"], "P001")
                self.assertEqual(diag["message"], "Expected number")
                seen.append((expr, diag["location"]["line"]))
        self.assertEqual(len(seen), 3)


class FoldedGroupingReachesCompiledUniformsTests(unittest.TestCase):
    """Folding and grouping survive into the pass uniforms, not just the AST."""

    def test_grouped_arithmetic_compiles_to_its_double(self):
        cases = ("(2 * (3 + 4)) / 7", "1 + 2 * 3", "-(2 * 3)", "-(-2) * 3",
                 "2 * 3 / 4", "100 / (10 / 2)")
        for expr in cases:
            with self.subTest(expr=expr):
                pair = uniforms(expr)
                self.assertEqual(pair, (evaluated(expr), evaluated(expr)))
                if pair[0] == int(pair[0]):
                    self.assertEqual(pair, (int(pair[0]), int(pair[0])))

    def test_deferred_grouping_compiles_to_the_same_double(self):
        # Each expression's leading Random term is multiplied by 0, so the
        # compiled uniform is exactly the trailing constant -- but only if the
        # parser grouped the sign and the operands the way the AST claims.
        cases = {
            "rand(0, 1) * 0 + 5": 5.0,
            "-rand(0, 1) * 0 + 4": 4.0,
            "+-rand(0, 1) * 0 + 3": 3.0,
            "(rand(0, 1) + 0) * 0 + 9": 9.0,
            "-(-rand(0, 1)) * 0 + 8": 8.0,
            "2 * (3 + 4) / 7": 2.0,
        }
        for expr, expected in cases.items():
            with self.subTest(expr=expr):
                self.assertEqual(uniforms(expr), (expected, expected))


if __name__ == "__main__":
    unittest.main()
