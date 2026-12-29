"""Array-literal parity for the 2.x DSL parser: ``[]``, nesting, trailing comma, P001.

Pinned by the reference front end (``reference/01-dsl-frontend.md`` §3, §4.5):

  * ``LBRACKET`` → ``{type:'ArrayLiteral', elements, loc:{line,col}}``; elements
    are comma-separated ``parseArg()`` results, so numbers, folded unary and
    arithmetic expressions, strings, hex colours and nested arrays all nest
    unchanged (never flattened, never reordered).
  * A trailing comma immediately before ``]`` contributes no element, so
    ``[1, 2,]`` and ``[1, 2]`` build the same ``elements`` list.
  * Comments are separate ``COMMENT`` tokens; a comment before an element and a
    comment before the closing ``]`` are skipped, and an array containing only a
    comment is still empty.
  * A missing ``]`` (end of input, a foreign token, or a missing comma) raises a
    located ``P001`` syntax error, never a bare exception.

Stdlib ``unittest`` only; no Blender, no GL, no reference harness.
"""
import os
import sys
import unittest

ROOT = os.path.dirname(os.path.dirname(os.path.abspath(__file__)))
sys.path.insert(0, os.path.join(ROOT, "blender"))

from noisemaker_blender.compiler.compile import compile as dsl_compile  # noqa: E402
from noisemaker_blender.compiler.lexer import lex                       # noqa: E402
from noisemaker_blender.compiler.parser import parse                   # noqa: E402


def program(literal):
    """A one-chain program whose colour argument is the literal under test."""
    return (
        "search synth\n"
        "solid(color: %s).write(o0)\n"
        "render(o0)\n"
    ) % literal


def array_node(literal):
    parsed = parse(lex(program(literal)))
    return parsed["plans"][0]["chain"][0]["kwargs"]["color"]


class EmptyAndSimpleArrayTests(unittest.TestCase):
    def test_empty_array_has_no_elements(self):
        node = array_node("[]")
        self.assertEqual(node["type"], "ArrayLiteral")
        self.assertEqual(node["elements"], [])

    def test_single_element(self):
        node = array_node("[7]")
        self.assertEqual(node["type"], "ArrayLiteral")
        self.assertEqual([e["value"] for e in node["elements"]], [7])

    def test_multiple_elements_keep_source_order(self):
        node = array_node("[3, 1, 2]")
        self.assertEqual([e["value"] for e in node["elements"]], [3, 1, 2])

    def test_array_loc_is_the_opening_bracket(self):
        node = array_node("[4, 5]")
        self.assertEqual(node["loc"], {"line": 2, "col": 14})

    def test_whitespace_inside_brackets(self):
        node = array_node("[ 1 , 2 ]")
        self.assertEqual([e["value"] for e in node["elements"]], [1, 2])

    def test_newlines_between_elements(self):
        node = array_node("[\n1,\n2,\n]")
        self.assertEqual([e["value"] for e in node["elements"]], [1, 2])


class ElementKindTests(unittest.TestCase):
    def test_unary_and_arithmetic_are_folded(self):
        node = array_node("[-1, +2, 3 * 4 - 1]")
        self.assertEqual(
            [e["type"] for e in node["elements"]],
            ["Number", "Number", "Number"],
        )
        self.assertEqual([e["value"] for e in node["elements"]], [-1, 2, 11])

    def test_strings_keep_raw_lexemes(self):
        node = array_node('["a", "b"]')
        self.assertEqual([e["type"] for e in node["elements"]], ["String", "String"])
        self.assertEqual([e["value"] for e in node["elements"]], ["a", "b"])

    def test_hex_colours_become_color_nodes(self):
        node = array_node("[#fff, #ff0000, #ff000080]")
        colours = node["elements"]
        self.assertEqual([c["type"] for c in colours], ["Color", "Color", "Color"])
        self.assertEqual(colours[0]["value"], [1.0, 1.0, 1.0, 1.0])
        self.assertEqual(colours[1]["value"], [1.0, 0.0, 0.0, 1.0])
        self.assertEqual(colours[2]["value"][3], 128 / 255)

    def test_mixed_element_kinds_stay_in_order(self):
        node = array_node('["s", #fff, 1 + 2 * 3, -4]')
        self.assertEqual(
            [e["type"] for e in node["elements"]],
            ["String", "Color", "Number", "Number"],
        )
        self.assertEqual(node["elements"][2]["value"], 7)
        self.assertEqual(node["elements"][3]["value"], -4)


class NestedArrayTests(unittest.TestCase):
    def test_nested_arrays_are_not_flattened(self):
        node = array_node("[[1, 2], [3], []]")
        self.assertEqual([e["type"] for e in node["elements"]], ["ArrayLiteral"] * 3)
        self.assertEqual([e["value"] for e in node["elements"][0]["elements"]], [1, 2])
        self.assertEqual([e["value"] for e in node["elements"][1]["elements"]], [3])
        self.assertEqual(node["elements"][2]["elements"], [])

    def test_deeply_nested_empty_array(self):
        node = array_node("[[[]]]")
        inner = node["elements"][0]["elements"][0]
        self.assertEqual(inner["type"], "ArrayLiteral")
        self.assertEqual(inner["elements"], [])

    def test_nested_array_carries_its_own_loc(self):
        node = array_node("[[1]]")
        self.assertEqual(node["loc"], {"line": 2, "col": 14})
        self.assertEqual(node["elements"][0]["loc"], {"line": 2, "col": 15})


class TrailingCommaTests(unittest.TestCase):
    def test_trailing_comma_adds_no_element(self):
        self.assertEqual(array_node("[1, 2,]")["elements"], array_node("[1, 2]")["elements"])

    def test_trailing_comma_after_single_element(self):
        self.assertEqual([e["value"] for e in array_node("[9,]")["elements"]], [9])

    def test_trailing_comma_with_space_before_closer(self):
        self.assertEqual([e["value"] for e in array_node("[1, 2 , ]")["elements"]], [1, 2])

    def test_trailing_comma_in_nested_literal(self):
        node = array_node("[[1,],]")
        self.assertEqual(len(node["elements"]), 1)
        self.assertEqual([e["value"] for e in node["elements"][0]["elements"]], [1])


class CommentTests(unittest.TestCase):
    def test_block_comment_before_element(self):
        node = array_node("[/*c*/ 1, 2]")
        self.assertEqual([e["value"] for e in node["elements"]], [1, 2])

    def test_block_comment_before_closing_bracket(self):
        node = array_node("[1, 2 /*c*/ ]")
        self.assertEqual([e["value"] for e in node["elements"]], [1, 2])

    def test_line_comment_before_closing_bracket(self):
        node = array_node("[1, 2, //c\n]")
        self.assertEqual([e["value"] for e in node["elements"]], [1, 2])

    def test_line_comment_before_element(self):
        node = array_node("[//c\n 1, 2]")
        self.assertEqual([e["value"] for e in node["elements"]], [1, 2])

    def test_comment_only_array_is_empty(self):
        self.assertEqual(array_node("[/*c*/]")["elements"], [])
        self.assertEqual(array_node("[//c\n]")["elements"], [])

    def test_comment_between_element_and_trailing_comma(self):
        node = array_node("[1 /*c*/, 2]")
        self.assertEqual([e["value"] for e in node["elements"]], [1, 2])

    def test_comment_only_before_trailing_comma(self):
        node = array_node("[1, /*c*/]")
        self.assertEqual([e["value"] for e in node["elements"]], [1])

    def test_comments_around_nested_elements(self):
        node = array_node("[/*a*/[/*b*/1/*c*/,/*d*/2/*e*/]/*f*/]")
        inner = node["elements"][0]
        self.assertEqual([e["value"] for e in inner["elements"]], [1, 2])


class UnclosedArrayDiagnosticTests(unittest.TestCase):
    def assert_p001(self, source):
        for entry_point in (lambda s: parse(lex(s)), dsl_compile):
            with self.assertRaises(SyntaxError) as ctx:
                entry_point(source)
            diagnostic = ctx.exception.diagnostic
            self.assertEqual(diagnostic["code"], "P001")
            self.assertEqual(diagnostic["stage"], "parser")
            self.assertEqual(diagnostic["severity"], "error")
            self.assertEqual(diagnostic["message"], str(ctx.exception))
            self.assertIsNotNone(diagnostic["location"])
        return diagnostic

    def test_unclosed_at_end_of_input(self):
        diagnostic = self.assert_p001(program("[1, 2"))
        self.assertEqual(
            diagnostic["message"], "Expected ']' at line 2 col 19"
        )
        self.assertEqual(diagnostic["location"], {"line": 2, "column": 19})

    def test_missing_comma_between_elements(self):
        diagnostic = self.assert_p001(program("[1 2]"))
        self.assertEqual(
            diagnostic["message"], "Expected ']' at line 2 col 17"
        )
        self.assertEqual(diagnostic["location"], {"line": 2, "column": 17})

    def test_unclosed_outer_literal_with_closed_inner(self):
        diagnostic = self.assert_p001(program("[[1, 2]"))
        self.assertEqual(diagnostic["location"], {"line": 2, "column": 21})

    def test_unclosed_across_newline_reports_eof_line(self):
        diagnostic = self.assert_p001("search synth\nlet v = [1,\n 2,\n 3\n")
        self.assertEqual(diagnostic["location"], {"line": 5, "column": 1})
        self.assertIn("Expected ']'", diagnostic["message"])

    def test_foreign_closer_is_a_located_diagnostic(self):
        diagnostic = self.assert_p001(program("[1,)"))
        self.assertEqual(diagnostic["location"], {"line": 2, "column": 17})
        self.assertIn("RPAREN", diagnostic["message"])

    def test_dangling_comma_then_end_of_input(self):
        diagnostic = self.assert_p001("search synth\nlet v = [1,\n2,\n")
        self.assertEqual(diagnostic["code"], "P001")
        self.assertEqual(diagnostic["location"], {"line": 4, "column": 1})

    def test_elided_element_is_rejected(self):
        diagnostic = self.assert_p001(program("[1,,2]"))
        self.assertEqual(diagnostic["location"], {"line": 2, "column": 17})

    def test_lone_comma_is_rejected(self):
        diagnostic = self.assert_p001(program("[,]"))
        self.assertEqual(diagnostic["location"], {"line": 2, "column": 15})


class NoLeakTests(unittest.TestCase):
    REJECTED = ("[1, 2", "[1 2]", "[[1, 2]", "[1,)", "[,]", "[1,,2]", "[1, 2,,]")

    def test_only_located_syntax_errors_escape(self):
        for literal in self.REJECTED:
            with self.subTest(literal=literal):
                with self.assertRaises(SyntaxError) as ctx:
                    parse(lex(program(literal)))
                diagnostic = ctx.exception.diagnostic
                self.assertEqual(diagnostic["code"], "P001")
                self.assertIsNotNone(diagnostic["location"])


if __name__ == "__main__":
    unittest.main()
