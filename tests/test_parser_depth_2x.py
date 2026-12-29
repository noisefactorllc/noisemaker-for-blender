"""Expression nesting depth guard in the 2.x DSL parser.

The reference front end is a recursive-descent parser, so deeply nested
expressions are bounded by a fixed nesting budget (512): anything past it is an
ordinary located syntax error. A Python port that simply recurses dies with
``RecursionError`` -- an interpreter failure, not a diagnostic -- on input the
reference rejects with a diagnostic.

Nesting is counted per level, and *enclosing calls share the budget*: one
parenthesized group, one array literal, one unary ``+``/``-`` and one enclosing
call argument list each cost exactly one level. So ``'(' * n`` and ``'[' * n``
are ``n`` levels, a fully mixed prefix of ``n`` signs/groups is ``n`` levels,
and ``noise(EXPR)`` spends one level before ``EXPR`` starts.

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

# The ``noise(...)`` wrapper in ``prog`` is itself one enclosing call, so a
# snippet nested ``n`` deep around the value costs ``n + 1`` of the budget.
ENCLOSING_LEVELS = 1

# The exact budget boundary for a snippet inside the wrapper.
AT_BUDGET = MAX_EXPRESSION_DEPTH - ENCLOSING_LEVELS        # 511 levels: accepted
OVER_BUDGET = MAX_EXPRESSION_DEPTH - ENCLOSING_LEVELS + 1  # 512 levels: rejected

# Bare ``let a = EXPR`` has no enclosing call, so it reaches the full budget.
BARE_AT_BUDGET = MAX_EXPRESSION_DEPTH
BARE_OVER_BUDGET = MAX_EXPRESSION_DEPTH + 1

# Depths named by the 2.x contract that must terminate cleanly.
CONTRACT_DEPTHS = (513, 1329)


def prog(expr):
    """A minimal well-formed program whose first chain element uses ``expr``."""
    return "search synth\nnoise(scale: %s).write(o0)\nrender(o0)\n" % expr


def let_prog(expr):
    """A minimal program binding ``expr`` with no enclosing call around it."""
    return "search synth\nlet a = %s\nrender(o0)\n" % expr


def parse_expr(expr):
    return parse(lex(prog(expr)))


def diagnostic(expr, build=prog):
    with unittest.TestCase().assertRaises(SyntaxError_) as ctx:
        parse(lex(build(expr)))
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


def nested_calls(n):
    """``n`` enclosing calls: ``noise(noise( ... 1 ... ))``."""
    return "noise(" * n + "1" + ")" * n


def chained_blurs(n):
    """One flat ``noise()`` call followed by ``n`` sibling ``.blur()`` links."""
    return "search synth\nnoise()" + ".blur()" * n + ".write(o0)\nrender(o0)\n"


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
        # The enclosing call spends one level, so 511 inner levels fill the 512
        # budget exactly -- and must be accepted, not rejected early.
        for shape, build in sorted(SHAPES.items()):
            with self.subTest(shape=shape):
                self.assert_parses(build(AT_BUDGET))

    def test_one_below_budget_is_accepted(self):
        for shape, build in sorted(SHAPES.items()):
            with self.subTest(shape=shape):
                self.assert_parses(build(AT_BUDGET - 1))

    def test_bare_expression_reaches_the_full_budget(self):
        # Without an enclosing call the whole 512 levels are available.
        ast = parse(lex(let_prog(parens(BARE_AT_BUDGET))))
        self.assertEqual(ast["vars"][0]["name"], "a")
        ast = parse(lex(let_prog(brackets(BARE_AT_BUDGET))))
        self.assertEqual(ast["vars"][0]["name"], "a")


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

    def test_keyword_argument_is_charged_for_its_enclosing_call(self):
        # The 2.x contract's example: 511 inner levels inside noise(EXPR)
        # succeed, and 512 reject at line 2 because the call spends one.
        parse(lex("search synth\nlet a = noise(%s)\nrender(o0)\n"
                  % parens(MAX_EXPRESSION_DEPTH - 1)))
        found = diagnostic(parens(MAX_EXPRESSION_DEPTH),
                           build=lambda e: "search synth\nlet a = noise(%s)\nrender(o0)\n" % e)
        self.assertEqual(found["code"], "P001")
        self.assertEqual(found["location"]["line"], 2)

    def test_bare_expression_one_past_budget_is_rejected(self):
        for shape, build in sorted(SHAPES.items()):
            with self.subTest(shape=shape):
                found = diagnostic(build(BARE_OVER_BUDGET), build=let_prog)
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


class EnclosingCallBudgetTests(unittest.TestCase):
    """Enclosing calls are charged against the same budget as groups."""

    def test_enclosing_calls_are_rejected_one_past_the_budget(self):
        # ``noise(`` repeated over its own argument: 512 works, 513 does not.
        found = diagnostic(nested_calls(MAX_EXPRESSION_DEPTH + 1), build=let_prog)
        self.assertEqual(found["code"], "P001")
        self.assertEqual(found["location"]["line"], 2)

    def test_enclosing_calls_fit_the_budget(self):
        parse(lex(let_prog(nested_calls(MAX_EXPRESSION_DEPTH))))

    def test_calls_and_groups_share_one_budget(self):
        # Alternating a call and a group costs two levels per pair, so 256
        # pairs (512 levels) is the last accepted size and 257 is rejected.
        def alternating(pairs):
            return "(noise(" * pairs + "1" + "))" * pairs

        parse(lex(let_prog(alternating(MAX_EXPRESSION_DEPTH // 2))))
        found = diagnostic(alternating(MAX_EXPRESSION_DEPTH // 2 + 1), build=let_prog)
        self.assertEqual(found["code"], "P001")
        self.assertEqual(found["location"]["line"], 2)

    def test_sibling_arguments_unwind_between_arguments(self):
        # Each argument releases its levels, so two deep siblings in one call
        # both fit; a leaked level would push the second one over.
        pair = "%s, %s" % (parens(AT_BUDGET), parens(AT_BUDGET))
        ast = parse(lex(let_prog("vec2(%s)" % pair)))
        args = ast["vars"][0]["expr"]["args"]
        self.assertEqual([a["value"] for a in args], [1, 1])

    def test_sibling_arguments_do_not_accumulate(self):
        # Each sibling is valued against its own depth: one argument that
        # overflows the shared budget is rejected even though it is the first.
        pair = "%s, %s" % (parens(OVER_BUDGET), parens(OVER_BUDGET))
        found = diagnostic("vec2(%s)" % pair, build=let_prog)
        self.assertEqual(found["code"], "P001")
        self.assertEqual(found["location"]["line"], 2)


class FlatChainTests(unittest.TestCase):
    """A flat chain is sibling links, not nesting: it never spends the budget."""

    def test_long_chain_succeeds(self):
        # noise() plus the blur links plus the terminal .write().
        ast = parse(lex(chained_blurs(513)))
        self.assertEqual(len(ast["plans"][0]["chain"]), 513 + 2)

    def test_very_long_chain_succeeds(self):
        ast = parse(lex(chained_blurs(2000)))
        self.assertEqual(len(ast["plans"][0]["chain"]), 2000 + 2)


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


class MutationSensitivityTests(unittest.TestCase):
    """The boundary must track the shared budget, not a hard-coded depth."""

    def test_lowered_budget_moves_the_rejection_point(self):
        from noisemaker_blender.compiler import parser as parser_module

        original = parser_module.MAX_EXPRESSION_DEPTH
        try:
            parser_module.MAX_EXPRESSION_DEPTH = 32
            # 31 nested levels plus the enclosing call fill a budget of 32.
            parse(lex(prog(parens(31))))
            found = diagnostic(parens(32))
            self.assertEqual(found["code"], "P001")
            self.assertIn("32", found["message"])
            # Calls answer to the same lowered budget, so a separate call
            # counter would keep 33 nested calls alive and fail here.
            parse(lex(let_prog(nested_calls(32))))
            found = diagnostic(nested_calls(33), build=let_prog)
            self.assertEqual(found["code"], "P001")
            self.assertIn("32", found["message"])
        finally:
            parser_module.MAX_EXPRESSION_DEPTH = original

        # Restoring the budget restores the boundary.
        parse(lex(prog(parens(AT_BUDGET))))


if __name__ == "__main__":
    unittest.main()
