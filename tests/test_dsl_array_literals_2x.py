"""Array-literal edge cases in the 2.x DSL parser.

The reference front end (``reference/01-dsl-frontend.md``) pins the shape:

  * lexer rule 14 emits bare ``[`` / ``]`` as ``LBRACKET`` / ``RBRACKET`` and
    never pairs them, so bracket balance is the parser's job;
  * grammar (§3) has ``Primary ::= ... | ArrayLiteral | ...``, i.e. an array is
    a primary expression and therefore nests anywhere a primary may appear;
  * §4.5 ``LBRACKET`` consumes ``[``, parses comma-separated ``parseArg()``
    elements until ``]``, and throws ``"Expected ']' …"`` when the closer is
    missing;
  * rule 13 makes a trailing comma before a closer legal and lossless, which
    §4.5's array loop applies to ``]`` the same way ``ArgList`` applies it to
    ``)``.

So the guarantees pinned here are:

  * ``[]``, ``[1]``, ``[1, 2, 3]`` and ``[[1, 2], [3, 4]]`` build an
    ``ArrayLiteral`` node whose ``elements`` are exactly the parsed primaries,
    in order, with nesting preserved (never flattened, never reordered);
  * a trailing comma before ``]`` is accepted and drops nothing, including
    after a comment and across newlines;
  * a leading or doubled comma inside brackets fails on the offending comma;
  * an unclosed literal (``[1, 2``, ``[1,``, ``[[1, 2]``) and a stray ``]``
    both fail with a deterministic ``P001``/``P002`` diagnostic carrying a
    1-based line/column, and parsing the same source twice reports the
    identical error -- never a hang, never a leaked ``IndexError`` or
    ``AttributeError``.

Stdlib ``unittest`` only; no Blender, no GL, no reference harness.
"""
import os
import sys
import unittest

ROOT = os.path.dirname(os.path.dirname(os.path.abspath(__file__)))
sys.path.insert(0, os.path.join(ROOT, "blender"))

from noisemaker_blender.compiler.lexer import lex              # noqa: E402
from noisemaker_blender.compiler.parser import parse          # noqa: E402

SyntaxError_ = SyntaxError


def prog(call):
    """A minimal well-formed program whose first chain element is ``call``."""
    return "search synth\n%s.write(o0)\nrender(o0)\n" % call


def parse_call(call):
    ast = parse(lex(prog(call)))
    return ast["plans"][0]["chain"][0]


def array_arg(expr):
    """Parse ``expr`` in a real argument position and return the AST node."""
    return parse_call("vec3(%s)" % expr)["args"][0]


def shape(node):
    """Structure-only view of an expression: no locs, no other node fields."""
    assert node["type"] == "ArrayLiteral", node
    out = []
    for element in node["elements"]:
        if element["type"] == "ArrayLiteral":
            out.append(shape(element))
        else:
            out.append(element["value"])
    return out


class SimpleArrayTests(unittest.TestCase):
    """``[]``, ``[1]``, ``[1, 2, 3]`` -- the direct §4.5 construction."""

    def test_empty_literal(self):
        node = array_arg("[]")
        self.assertEqual(node["type"], "ArrayLiteral")
        self.assertEqual(node["elements"], [])

    def test_empty_literal_with_whitespace(self):
        self.assertEqual(array_arg("[   ]")["elements"], [])
        self.assertEqual(array_arg("[\n\n]")["elements"], [])

    def test_empty_literal_with_comment(self):
        self.assertEqual(array_arg("[ // note\n]")["elements"], [])

    def test_single_element(self):
        self.assertEqual(shape(array_arg("[1]")), [1])

    def test_three_elements_keep_source_order(self):
        self.assertEqual(shape(array_arg("[1, 2, 3]")), [1, 2, 3])

    def test_elements_are_expressions_not_just_literals(self):
        # Each element goes through parseArg(), so unary and arithmetic fold.
        self.assertEqual(shape(array_arg("[1.5, -2, 3 * 2]")), [1.5, -2, 6])

    def test_multiline_elements(self):
        self.assertEqual(shape(array_arg("[\n  1,\n  2,\n]")), [1, 2])

    def test_loc_points_at_the_opening_bracket(self):
        node = array_arg("[1, 2]")
        self.assertEqual(node["loc"], {"line": 2, "col": 6})

    def test_survives_as_argument_to_a_real_call(self):
        call = parse_call("vec3([1, 2, 3])")
        self.assertEqual(len(call["args"]), 1)
        self.assertEqual(shape(call["args"][0]), [1, 2, 3])


class TrailingCommaTests(unittest.TestCase):
    """Rule 13 applies to ``]`` exactly as it does to ``)``."""

    def test_trailing_comma_drops_nothing(self):
        self.assertEqual(shape(array_arg("[1, 2,]")), [1, 2])

    def test_trailing_comma_equals_no_trailing_comma(self):
        self.assertEqual(shape(array_arg("[1, 2,]")), shape(array_arg("[1, 2]")))

    def test_trailing_comma_after_single_element(self):
        self.assertEqual(shape(array_arg("[1,]")), [1])

    def test_trailing_comma_with_space_before_closer(self):
        self.assertEqual(shape(array_arg("[1, 2, ]")), [1, 2])

    def test_trailing_comma_after_comment_and_newline(self):
        self.assertEqual(shape(array_arg("[1, // note\n2,]")), [1, 2])

    def test_trailing_comma_in_nested_literal(self):
        self.assertEqual(shape(array_arg("[[1, 2], [3, 4],]")), [[1, 2], [3, 4]])

    def test_doubled_trailing_comma_is_rejected(self):
        with self.assertRaises(SyntaxError_) as ctx:
            parse(lex(prog("vec3([1, 2,,])")))
        self.assertEqual(ctx.exception.diagnostic["code"], "P001")
        self.assertEqual(ctx.exception.diagnostic["location"], {"line": 2, "column": 12})


class NestedArrayTests(unittest.TestCase):
    """Nesting is preserved: an inner literal is one element, not a flush."""

    def test_two_by_two(self):
        self.assertEqual(shape(array_arg("[[1, 2], [3, 4]]")), [[1, 2], [3, 4]])

    def test_inner_loc_is_its_own_bracket(self):
        node = array_arg("[[1, 2], [3, 4]]")
        self.assertEqual(node["loc"], {"line": 2, "col": 6})
        self.assertEqual([e["loc"]["col"] for e in node["elements"]], [7, 15])

    def test_empty_and_single_inner_literals(self):
        self.assertEqual(shape(array_arg("[[], [1], []]")), [[], [1], []])

    def test_deep_nesting_is_not_flattened(self):
        self.assertEqual(shape(array_arg("[[[[[1]]]]]")), [[[[[1]]]]])

    def test_nested_literal_under_a_let(self):
        ast = parse(lex("search synth\nlet v = [1, [2, 3]]\n"))
        self.assertEqual(shape(ast["vars"][0]["expr"]), [1, [2, 3]])


class UnclosedArrayTests(unittest.TestCase):
    """Missing ``]`` is the §4.5 throw, never a silent truncation."""

    def assert_diagnostic(self, call, code, line, column):
        seen = []
        for _ in range(2):
            with self.assertRaises(SyntaxError_) as ctx:
                parse(lex(prog(call)))
            diag = ctx.exception.diagnostic
            self.assertEqual(diag["code"], code, call)
            self.assertEqual(diag["location"], {"line": line, "column": column}, call)
            seen.append((diag["message"], diag["location"]))
        self.assertEqual(seen[0], seen[1], "%s must fail the same way twice" % call)

    def test_missing_closer_before_paren(self):
        # The closer is absent, so the ``)`` is where the array expected ``]``.
        self.assert_diagnostic("vec3([1, 2)", "P001", 2, 11)

    def test_missing_closer_before_end_of_line(self):
        self.assert_diagnostic("vec3([1, 2", "P001", 2, 11)

    def test_missing_closer_after_newline(self):
        self.assert_diagnostic("vec3([1,\n2)", "P001", 3, 2)

    def test_dangling_comma_then_end_of_input(self):
        self.assert_diagnostic("vec3([1,", "P001", 2, 9)

    def test_missing_outer_closer_with_complete_inner_literal(self):
        self.assert_diagnostic("vec3([[1, 2]", "P001", 2, 13)

    def test_message_names_the_missing_closer(self):
        with self.assertRaises(SyntaxError_) as ctx:
            parse(lex(prog("vec3([1, 2)")))
        self.assertIn("Expected ']'", str(ctx.exception))

    def test_element_separator_missing(self):
        # ``[1 2]`` never reaches the closer: ``2`` is not a legal separator.
        self.assert_diagnostic("vec3([1 2])", "P001", 2, 9)

    def test_unclosed_literal_in_let_binding(self):
        with self.assertRaises(SyntaxError_) as ctx:
            parse(lex("search synth\nlet v = [1, 2\n"))
        self.assertEqual(ctx.exception.diagnostic["code"], "P001")


class StrayClosingBracketTests(unittest.TestCase):
    """A ``]`` with no open literal is a deterministic diagnostic."""

    def test_bracket_where_an_argument_is_expected(self):
        with self.assertRaises(SyntaxError_) as ctx:
            parse(lex(prog("vec3(])")))
        diag = ctx.exception.diagnostic
        self.assertEqual(diag["code"], "P001")
        self.assertEqual(diag["location"], {"line": 2, "column": 6})
        self.assertIn("RBRACKET", str(ctx.exception))

    def test_second_bracket_after_a_closed_literal(self):
        # ``[1]]`` closes the array, then the extra ``]`` ends the arg list.
        with self.assertRaises(SyntaxError_) as ctx:
            parse(lex(prog("vec3([1]])")))
        diag = ctx.exception.diagnostic
        self.assertEqual(diag["code"], "P002")
        self.assertEqual(diag["location"], {"line": 2, "column": 9})

    def test_bracket_at_statement_start(self):
        with self.assertRaises(SyntaxError_) as ctx:
            parse(lex("search synth\n]\n"))
        diag = ctx.exception.diagnostic
        self.assertEqual(diag["code"], "P001")
        self.assertEqual(diag["location"], {"line": 2, "column": 1})

    def test_bracket_after_assignment_operator(self):
        with self.assertRaises(SyntaxError_) as ctx:
            parse(lex("search synth\nlet v = ]\n"))
        diag = ctx.exception.diagnostic
        self.assertEqual(diag["code"], "P001")
        self.assertEqual(diag["location"], {"line": 2, "column": 9})


class NoLeakTests(unittest.TestCase):
    """Every rejection is a located parser diagnostic, never a crash."""

    REJECTED = (
        "vec3([1, 2",
        "vec3([1, 2)",
        "vec3([1,",
        "vec3([[1, 2]",
        "vec3([1 2])",
        "vec3([1,,2])",
        "vec3([,])",
        "vec3([1, 2,,])",
        "vec3(])",
        "vec3([1]])",
    )

    def test_only_located_syntax_errors_escape(self):
        for call in self.REJECTED:
            try:
                parse(lex(prog(call)))
            except SyntaxError_ as exc:
                diag = exc.diagnostic
                self.assertIn(diag["code"], ("P001", "P002"), call)
                location = diag["location"]
                self.assertIsInstance(location, dict, call)
                self.assertEqual(sorted(location), ["column", "line"], call)
                self.assertGreaterEqual(location["line"], 1, call)
                self.assertGreaterEqual(location["column"], 1, call)
            except Exception as exc:  # pragma: no cover - regression guard
                self.fail("%s raised %s, not SyntaxError" % (call, type(exc).__name__))
            else:
                self.fail("%s parsed without an error" % call)

    def test_rejections_build_no_ast(self):
        holder = []
        for call in self.REJECTED:
            with self.assertRaises(SyntaxError_):
                holder.append(parse(lex(prog(call))))
        self.assertEqual(holder, [])

    def test_accepted_forms_are_indistinguishable_after_parse(self):
        self.assertEqual(shape(array_arg("[]")), [])
        self.assertEqual(shape(array_arg("[1]")), [1])
        self.assertEqual(shape(array_arg("[1, 2, 3]")), [1, 2, 3])
        self.assertEqual(shape(array_arg("[1, 2, 3,]")), [1, 2, 3])


if __name__ == "__main__":
    unittest.main()
