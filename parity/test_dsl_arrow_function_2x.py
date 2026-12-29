"""Arrow-function (``() => expr``) body lexing for the Blender 2.x DSL port.

Contract pinned from the stable reference lexer (``shaders/src/lang/lexer.js``
``scanArrowSource``, rule 12 of ``reference/01-dsl-frontend.md``):

  * the body is captured as ONE ``FUNC`` token whose lexeme is the trimmed body
    source and which stops cleanly at a top-level ``,`` ``;`` newline ``}`` or
    at the ``)`` closing the enclosing argument list;
  * ``(`` / ``[`` nest by depth, so ``() => 1 + (2 * 3)``,
    ``() => (time * 2 + Math.sin(time))`` and ``() => [1, 2][0]`` stay single
    tokens with their inner commas intact;
  * quoted strings and block/line comments are skipped, so a ``,`` or ``)``
    inside ``() => "a,b)" /* ) */`` never truncates the body;
  * an empty body raises ``L001`` (``Empty arrow function body``) located at
    the ``()``;
  * an unclosed or mismatched delimiter in the body raises ``L001``.

Stdlib ``unittest`` only; no pytest, no Blender, no reference harness.
"""
import os
import sys
import unittest

ROOT = os.path.dirname(os.path.dirname(os.path.abspath(__file__)))
sys.path.insert(0, os.path.join(ROOT, "blender"))

from noisemaker_blender.compiler.compile import compile as dsl_compile  # noqa: E402
from noisemaker_blender.compiler.lexer import SyntaxError_, lex           # noqa: E402
from noisemaker_blender.compiler.parser import parse                      # noqa: E402


def toks(src):
    return [(t["type"], t["lexeme"]) for t in lex(src) if t["type"] != "EOF"]


def func_tokens(src):
    return [t for t in lex(src) if t["type"] == "FUNC"]


def one_func(src):
    found = func_tokens(src)
    assert len(found) == 1, found
    return found[0]


def assert_l001(test, src, fragment=None):
    with test.assertRaises(SyntaxError_) as ctx:
        lex(src)
    diagnostic = ctx.exception.diagnostic
    test.assertEqual("L001", diagnostic["code"])
    test.assertEqual("lexer", diagnostic["stage"])
    test.assertEqual("error", diagnostic["severity"])
    test.assertIsNotNone(diagnostic["location"])
    if fragment is not None:
        test.assertIn(fragment, diagnostic["message"])
    return diagnostic


class BalancedBodyTests(unittest.TestCase):
    def test_simple_paren_group_keeps_inner_products(self):
        self.assertEqual("1 + (2 * 3)", one_func("f(() => 1 + (2 * 3), 2)")["lexeme"])

    def test_time_expression_body(self):
        self.assertEqual(
            "(time * 2 + Math.sin(time))",
            one_func("f(() => (time * 2 + Math.sin(time)), 1)")["lexeme"],
        )

    def test_index_expression_is_one_token(self):
        self.assertEqual(
            [("IDENT", "f"), ("LPAREN", "("), ("FUNC", "[1, 2][0]"), ("RPAREN", ")")],
            toks("f(() => [1, 2][0])"),
        )

    def test_sibling_arrows_both_keep_their_bodies(self):
        self.assertEqual(
            [("IDENT", "f"), ("LPAREN", "("), ("FUNC", "1 + 2"), ("COMMA", ","),
             ("FUNC", "[3]"), ("RPAREN", ")")],
            toks("f(() => 1 + 2, () => [3])"),
        )

    def test_nested_call_parens_do_not_end_body(self):
        self.assertEqual("a.b(1)", one_func("f(() => a.b(1))")["lexeme"])
        self.assertEqual("g(1, (2))", one_func("f(() => g(1, (2)), 3)")["lexeme"])


class TopLevelStopTests(unittest.TestCase):
    def test_stops_at_comma_before_next_argument(self):
        self.assertEqual(
            [("IDENT", "f"), ("LPAREN", "("), ("FUNC", "1"),
             ("COMMA", ","), ("NUMBER", "2"), ("RPAREN", ")")],
            toks("f(() => 1, 2)"),
        )

    def test_stops_at_semicolon(self):
        self.assertEqual("1 + 2", one_func("x = () => 1 + 2; y")["lexeme"])

    def test_stops_at_newline_and_resumes_next_line(self):
        self.assertEqual(
            [("FUNC", "1"), ("NUMBER", "2"), ("RPAREN", ")")],
            [t for t in toks("f(() => 1\n2)") if t[0] != "LPAREN"][1:],
        )

    def test_stops_at_closing_paren_without_trailing_comma(self):
        self.assertEqual(
            [("IDENT", "f"), ("LPAREN", "("), ("FUNC", "1 + (2 * 3)"), ("RPAREN", ")")],
            toks("f(() => 1 + (2 * 3))"),
        )

    def test_body_keeps_newline_inside_nested_group(self):
        self.assertEqual("(1\n2)", one_func("f(() => (1\n2), 3)")["lexeme"])


class StringAndCommentTests(unittest.TestCase):
    def test_string_and_block_comment_are_not_delimiters(self):
        self.assertEqual(
            '"a,b)" /* ) */',
            one_func('f(() => "a,b)" /* ) */, 2)')["lexeme"],
        )

    def test_single_quoted_string_with_comma_and_paren(self):
        self.assertEqual(
            [("IDENT", "f"), ("LPAREN", "("), ("FUNC", "'a),b'"),
             ("COMMA", ","), ("NUMBER", "2"), ("RPAREN", ")")],
            toks("f(() => 'a),b', 2)"),
        )

    def test_comment_containing_opener_does_not_open_a_group(self):
        self.assertEqual("1 /* ( , */ + 2", one_func("f(() => 1 /* ( , */ + 2, 3)")["lexeme"])

    def test_line_comment_swallows_close_paren_up_to_newline(self):
        self.assertEqual("1 // c )", one_func("f(() => 1 // c )\n, 2)")["lexeme"])

    def test_semicolon_inside_string_is_not_a_stop(self):
        self.assertEqual('"a;b"', one_func('f(() => "a;b", 2)')["lexeme"])


class EmptyBodyTests(unittest.TestCase):
    def test_empty_body_at_end_of_input(self):
        diagnostic = assert_l001(self, "x = () => ", "Empty arrow function body")
        self.assertEqual({"line": 1, "column": 5}, diagnostic["location"])

    def test_empty_body_before_comma(self):
        assert_l001(self, "f(() => , 1)", "Empty arrow function body")

    def test_empty_body_before_closing_paren(self):
        assert_l001(self, "f(() => )", "Empty arrow function body")


class MalformedBodyTests(unittest.TestCase):
    def test_mismatched_bracket_for_paren(self):
        diagnostic = assert_l001(self, "f(() => (1 + 2], 3)")
        self.assertIn("Mismatched ']'", diagnostic["message"])
        self.assertEqual({"line": 1, "column": 15}, diagnostic["location"])

    def test_mismatched_paren_for_bracket(self):
        diagnostic = assert_l001(self, "f(() => [1, 2), 3)")
        self.assertIn("Mismatched ')'", diagnostic["message"])
        self.assertEqual({"line": 1, "column": 14}, diagnostic["location"])

    def test_unclosed_paren(self):
        diagnostic = assert_l001(self, "f(() => (time + 1", "Unclosed '('")
        self.assertEqual({"line": 1, "column": 9}, diagnostic["location"])

    def test_unclosed_bracket(self):
        assert_l001(self, "f(() => [1, 2", "Unclosed '['")


class TokenShapeTests(unittest.TestCase):
    def test_func_token_starts_at_the_body(self):
        token = one_func("f(() => 1 + (2 * 3), 2)")
        self.assertEqual("1 + (2 * 3)", token["lexeme"])
        self.assertEqual((1, 3), (token["line"], token["col"]))

    def test_next_token_line_follows_multiline_body(self):
        tokens = lex("f(() => [1,\n2], 3)")
        self.assertEqual([("FUNC", 1), ("COMMA", 1), ("NUMBER", 1), ("RPAREN", 1)],
                         [(t["type"], t["line"]) for t in tokens[2:6]])


class ParserIntegrationTests(unittest.TestCase):
    def test_kwarg_arrow_becomes_func_node(self):
        src = (
            "search synth\n"
            "read(o0).blur(amount: () => (time * 2 + Math.sin(time))).write(o1)\n"
            "render(o1)\n"
        )
        node = parse(lex(src))["plans"][0]["chain"][1]["kwargs"]["amount"]
        self.assertEqual({"type": "Func", "src": "(time * 2 + Math.sin(time))"}, node)

    def test_var_arrow_survives_compile(self):
        src = "search synth\nlet a = () => [1, 2][0]\nread(o0).write(o1)\nrender(o0)\n"
        compiled = dsl_compile(src)
        self.assertEqual({"type": "Func", "src": "[1, 2][0]"}, compiled["vars"][0]["expr"])

    def test_compile_raises_l001_for_empty_body(self):
        src = "search synth\nlet a = () => \nrender(o0)\n"
        with self.assertRaises(SyntaxError_) as ctx:
            dsl_compile(src)
        self.assertEqual("L001", ctx.exception.diagnostic["code"])


if __name__ == "__main__":
    unittest.main()
