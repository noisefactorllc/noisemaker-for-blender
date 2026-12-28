"""Nested parentheses/calls/arrays and unmatched-delimiter diagnostics in the 2.x DSL.

Authority is the in-repo reference front end, ``reference/01-dsl-frontend.md``
(the ``shaders/`` submodule holding ``parser.js`` is an empty folder in this
checkout, so every expectation below was cross-checked against the spec text and
then observed on the port).

What the spec pins:

  * §3 nests freely: ``Primary ::= ... | '(' Additive ')'``,
    ``Call ::= IDENT '(' ArgList ')'`` and ``ArrayLiteral ::= '[' ... ']'``, so
    a group may hold further groups, a kwarg value may be a call whose kwargs
    hold calls, and an array element may be an array, to arbitrary depth.
  * §2 ``expect(type, msg)`` is the unterminated-group reporter and throws at
    the token where the expected delimiter should have been: a missing ``)`` is
    ``P002`` "Expect ')'", a missing ``]`` is ``P001`` "Expected ']'".
    Because the check is on token *kind*, a ``]`` cannot close a ``(`` and a
    ``)`` cannot close a ``[``.
  * §2.1: ``exprStartTokens`` does **not** contain ``LBRACE``, and §4.2
    ``parseKwarg`` throws ``P001`` "Expected expression after '='" when the
    value token is not in that set. So ``{`` never begins an expression; an
    unclosed brace in value position is reported *at the brace*, not at the
    ``)`` where a missing ``}`` would go (no ``}`` diagnostic exists -- see
    ``test_dsl_nested_dicts_2x``). This is the one place where the observed
    column differs from a "missing ``}``" reading: the real reference token is
    the ``{``, and a *balanced* ``{ ... }`` reports the identical diagnostic,
    which proves the imbalance is not on a separate code path.
  * A surplus ``)`` is not a delimiter error of its own: §3.3 falls through to
    ``parseChain``/§4.1 ``parseCall``, which reports ``P001`` "Expected
    identifier" at the point the chain wanted a call name.

Stdlib ``unittest`` only; no Blender, no GL, no reference harness.
"""
import os
import sys
import unittest

ROOT = os.path.dirname(os.path.dirname(os.path.abspath(__file__)))
sys.path.insert(0, os.path.join(ROOT, "blender"))

from noisemaker_blender.compiler.lexer import lex          # noqa: E402
from noisemaker_blender.compiler.parser import parse      # noqa: E402
from noisemaker_blender.compiler.parser import SyntaxError_  # noqa: E402


def prog(call):
    """A minimal well-formed program whose first chain element is ``call``."""
    return "search synth\n%s.write(o0)\nrender(o0)\n" % call


def first_call(call):
    return parse(lex(prog(call)))["plans"][0]["chain"][0]


def diagnostic(call):
    with unittest.TestCase().assertRaises(SyntaxError_) as ctx:
        parse(lex(prog(call)))
    found = ctx.exception.diagnostic
    assert set(found) >= {"code", "location", "message"}, found
    return found


class NestedDelimitersParseTests(unittest.TestCase):
    """Balanced nesting is accepted and keeps its structure."""

    def test_deeply_nested_parenthesized_expression(self):
        node = first_call("noise(scale: (((((1 + 2)))) ))")
        self.assertEqual((node["type"], node["name"]), ("Call", "noise"))
        # Grouping is transparent in the AST and constant-folded at parse time.
        self.assertEqual(node["kwargs"]["scale"]["type"], "Number")
        self.assertEqual(node["kwargs"]["scale"]["value"], 3)
        # Insignificant whitespace between groups.
        spaced = first_call("noise(scale: ( ( ( ( ( 1 + 2 ) ) ) ) ))")
        self.assertEqual(spaced["kwargs"]["scale"]["value"], 3)

    def test_nested_calls_with_nested_arguments(self):
        node = first_call("blend(a: noise(octaves: 2), "
                          "b: solid(color: vec4(0.1, 0.2, 0.3, 1.0)))")
        self.assertEqual(node["name"], "blend")
        a = node["kwargs"]["a"]
        self.assertEqual((a["type"], a["name"]), ("Call", "noise"))
        self.assertEqual(a["kwargs"]["octaves"]["value"], 2)
        b = node["kwargs"]["b"]
        self.assertEqual(b["name"], "solid")
        inner = b["kwargs"]["color"]
        self.assertEqual(inner["name"], "vec4")
        self.assertEqual([arg["value"] for arg in inner["args"]],
                         [0.1, 0.2, 0.3, 1.0])

    def test_nested_array_literals(self):
        points = first_call("noise(points: [[1, 2], [3, [4, 5]]])")["kwargs"]["points"]
        self.assertEqual(points["type"], "ArrayLiteral")
        outer = points["elements"]
        self.assertEqual([e["type"] for e in outer],
                         ["ArrayLiteral", "ArrayLiteral"])
        self.assertEqual([e["value"] for e in outer[0]["elements"]], [1, 2])
        self.assertEqual(outer[1]["elements"][0]["value"], 3)
        deepest = outer[1]["elements"][1]
        self.assertEqual(deepest["type"], "ArrayLiteral")
        self.assertEqual([e["value"] for e in deepest["elements"]], [4, 5])

    def test_nesting_depth_is_not_capped_at_ordinary_depth(self):
        for depth in (8, 32, 64):
            with self.subTest(depth=depth):
                grouped = first_call("noise(scale: %s1%s)"
                                     % ("(" * depth, ")" * depth))
                self.assertEqual(grouped["kwargs"]["scale"]["value"], 1)
                arrayed = first_call("noise(points: %s1%s)"
                                     % ("[" * depth, "]" * depth))
                self.assertEqual(arrayed["kwargs"]["points"]["type"],
                                 "ArrayLiteral")


class UnmatchedDelimiterDiagnosticsTests(unittest.TestCase):
    """Each imbalance is a located parser diagnostic at the reference's token."""

    def assert_located(self, call, code, line, column, message_part):
        found = diagnostic(call)
        self.assertEqual(found["code"], code, call)
        self.assertEqual(found["location"], {"line": line, "column": column}, call)
        self.assertEqual(found["stage"], "parser", call)
        self.assertIn(message_part, found["message"], call)
        # Deterministic: the same text reports the same diagnostic again.
        self.assertEqual(diagnostic(call), found, call)
        return found

    def test_unclosed_grouped_paren_is_p002(self):
        # '.' at 2:21 is where the missing ')' belongs (§2 expect).
        self.assert_located("noise(scale: (1 + 2).write(o0)",
                            "P002", 2, 21, "')'")

    def test_extra_closing_paren_is_p001(self):
        # Surplus ')' at 2:16 is where the chain wanted a call name (§4.1).
        self.assert_located("noise(scale: 1)).write(o0)",
                            "P001", 2, 16, "identifier")

    def test_unclosed_array_bracket_is_p001(self):
        # '.' at 2:19 is where the missing ']' belongs (§4.5 ArrayLiteral).
        self.assert_located("noise(color: [1, 2).write(o0)",
                            "P001", 2, 19, "']'")

    def test_unclosed_object_brace_is_p001_at_the_brace(self):
        # 'LBRACE' is absent from exprStartTokens (§2.1), so §4.2 parseKwarg
        # reports the brace itself. No '}' diagnostic exists in the grammar.
        unclosed = self.assert_located("noise(cfg: { a: 1 ).write(o0)",
                                       "P001", 2, 12, "expression")
        # Control: closing the brace changes nothing -- not an imbalance path.
        self.assertEqual(diagnostic("noise(cfg: { a: 1 })"), unclosed)

    def test_delimiter_kind_is_matched_not_just_count(self):
        # A ']' cannot close a '(' and a ')' cannot close a '['.
        self.assert_located("noise(points: [(1, 2])", "P002", 2, 18, "')'")
        self.assert_located("noise(scale: ([1, 2))", "P001", 2, 20, "']'")

    def test_imbalances_inside_deep_nesting_are_located(self):
        cases = {
            "noise(scale: ((((1 + 2))))": ("P002", 2, 27),   # EOF in groups
            "noise(points: [[1, 2], [3, [4, 5]]": ("P001", 2, 35),  # EOF in arrays
            "noise(points: [1, 2]])": ("P002", 2, 21),       # surplus ']'
        }
        for call, (code, line, column) in cases.items():
            with self.subTest(call=call):
                found = diagnostic(call)
                self.assertEqual(found["code"], code)
                self.assertEqual(found["location"], {"line": line, "column": column})


if __name__ == "__main__":
    unittest.main()
