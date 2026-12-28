"""Arrow-function body lexing: nested delimiters, strings/comments, error cases.

Pins the reference lexer's arrow rule (``shaders/src/lang/lexer.js``
``scanArrowSource`` lines 27-131, wired in at lines 346-376; documented in
``reference/01-dsl-frontend.md`` rule 12):

  * ``() => expr`` becomes a single ``FUNC`` token whose lexeme is the trimmed
    body; the body scan stops at a top-level ``,`` ``;`` newline ``}`` or at the
    ``)`` closing the enclosing argument list;
  * ``(`` and ``[`` nest by depth, so ``() => (time * 2 + Math.sin(time))`` and
    ``() => [1, 2][0]`` are one token that keeps the commas inside the body;
  * quoted strings and block/line comments are skipped, so a ``)`` or ``,``
    inside them never truncates the token;
  * an empty body, an unclosed opener or a mismatched closer is malformed
    source: the lexer raises a ``L001`` diagnostic instead of silently emitting
    a truncated ``FUNC``.

Stdlib ``unittest`` only; no Blender, no GL, no reference harness.
"""

import os
import sys
import unittest

ROOT = os.path.dirname(os.path.dirname(os.path.abspath(__file__)))
sys.path.insert(0, ROOT)
sys.path.insert(0, os.path.join(ROOT, "blender"))

from noisemaker_blender.compiler.lexer import lex  # noqa: E402


def toks(src):
    """(type, lexeme) pairs with the trailing EOF dropped."""
    return [(t["type"], t["lexeme"]) for t in lex(src)[:-1]]


def func_lexeme(src):
    """Lexeme of the single FUNC token in ``src``."""
    found = [lexeme for token_type, lexeme in toks(src) if token_type == "FUNC"]
    assert len(found) == 1, found
    return found[0]


def assert_l001(testcase, src):
    with testcase.assertRaises(SyntaxError) as ctx:
        lex(src)
    diagnostic = ctx.exception.diagnostic
    testcase.assertEqual(diagnostic["code"], "L001")
    testcase.assertEqual(diagnostic["stage"], "lexer")
    testcase.assertEqual(diagnostic["severity"], "error")
    return diagnostic


class BalancedDelimiterTests(unittest.TestCase):
    def test_nested_call_parens_keep_whole_body(self):
        self.assertEqual(
            func_lexeme("x = () => (time * 2 + Math.sin(time))"),
            "(time * 2 + Math.sin(time))",
        )

    def test_index_expression_keeps_inner_comma(self):
        # one FUNC token, not FUNC("[1") + COMMA + NUMBER ...
        self.assertEqual(toks("x = () => [1, 2][0]"), [
            ("IDENT", "x"),
            ("EQUAL", "="),
            ("FUNC", "[1, 2][0]"),
        ])

    def test_mixed_nesting(self):
        for body in (
            "[f(1, [2, 3]), g(4)]",
            "((a + b) * (c - d))",
            "[[1, 2], [3, 4]][1][0]",
            "f(g(h(1, 2), 3), 4)",
        ):
            with self.subTest(body=body):
                self.assertEqual(func_lexeme("x = () => " + body), body)

    def test_trailing_ternary_parens(self):
        self.assertEqual(
            func_lexeme("x = () => time > 1 ? (a, b) : (c, d)"),
            "time > 1 ? (a, b) : (c, d)",
        )


class TopLevelStopTests(unittest.TestCase):
    def test_stops_at_top_level_comma(self):
        self.assertEqual(toks("x = () => [1, 2][0], y"), [
            ("IDENT", "x"),
            ("EQUAL", "="),
            ("FUNC", "[1, 2][0]"),
            ("COMMA", ","),
            ("IDENT", "y"),
        ])

    def test_stops_at_top_level_semicolon(self):
        self.assertEqual(toks("x = () => 1 + 2;"), [
            ("IDENT", "x"),
            ("EQUAL", "="),
            ("FUNC", "1 + 2"),
            ("SEMICOLON", ";"),
        ])

    def test_stops_at_newline(self):
        self.assertEqual(toks("x = () => 1 + 2\ny"), [
            ("IDENT", "x"),
            ("EQUAL", "="),
            ("FUNC", "1 + 2"),
            ("IDENT", "y"),
        ])

    def test_stops_at_closing_paren_of_enclosing_call(self):
        self.assertEqual(toks("f(() => [1, 2][0], 3)"), [
            ("IDENT", "f"),
            ("LPAREN", "("),
            ("FUNC", "[1, 2][0]"),
            ("COMMA", ","),
            ("NUMBER", "3"),
            ("RPAREN", ")"),
        ])

    def test_stops_at_top_level_brace(self):
        self.assertEqual(toks("x = () => {a: 1, b: 2}"), [
            ("IDENT", "x"),
            ("EQUAL", "="),
            ("FUNC", "{a: 1"),
            ("COMMA", ","),
            ("IDENT", "b"),
            ("COLON", ":"),
            ("NUMBER", "2"),
            ("RBRACE", "}"),
        ])

    def test_arrow_with_spaces_before_arrow(self):
        self.assertEqual(func_lexeme("x = () \t => 1"), "1")


class StringAndCommentTests(unittest.TestCase):
    def test_string_comma_and_paren_do_not_split_body(self):
        self.assertEqual(func_lexeme('x = () => "a,b(c)"'), '"a,b(c)"')

    def test_single_quoted_string(self):
        self.assertEqual(func_lexeme("x = () => 'a),b'"), "'a),b'")

    def test_escaped_quote_inside_string(self):
        self.assertEqual(
            func_lexeme('x = () => "a\\",b"'),
            '"a\\",b"',
        )

    def test_block_comment_comma_and_paren_are_skipped(self):
        self.assertEqual(
            func_lexeme("x = () => /* a, b(c) */ 1"),
            "/* a, b(c) */ 1",
        )

    def test_line_comment_does_not_end_body_at_comma(self):
        self.assertEqual(
            func_lexeme("x = () => 1 // a, b\n"),
            "1 // a, b",
        )

    def test_comment_containing_close_paren_keeps_body(self):
        self.assertEqual(toks("f(() => /* ) */ 1, 2)"), [
            ("IDENT", "f"),
            ("LPAREN", "("),
            ("FUNC", "/* ) */ 1"),
            ("COMMA", ","),
            ("NUMBER", "2"),
            ("RPAREN", ")"),
        ])

    def test_comments_and_strings_together(self):
        self.assertEqual(
            func_lexeme('x = () => [f("a,b"), /* c,d */ 2]'),
            '[f("a,b"), /* c,d */ 2]',
        )


class MalformedBodyTests(unittest.TestCase):
    def test_empty_body_rejects(self):
        diagnostic = assert_l001(self, "x = () => ")
        self.assertIn("Empty arrow function body", diagnostic["message"])

    def test_empty_body_before_comma_rejects(self):
        assert_l001(self, "f(() => , 1)")

    def test_empty_body_before_newline_rejects(self):
        assert_l001(self, "x = () => \ny")

    def test_unclosed_paren_rejects(self):
        diagnostic = assert_l001(self, "x = () => (time + 1")
        self.assertIn("Unclosed '('", diagnostic["message"])

    def test_unclosed_bracket_rejects(self):
        diagnostic = assert_l001(self, "x = () => [1, 2")
        self.assertIn("Unclosed '['", diagnostic["message"])

    def test_unclosed_nested_opener_rejects(self):
        assert_l001(self, "x = () => f([1, 2]")

    def test_mismatched_bracket_closing_paren_rejects(self):
        diagnostic = assert_l001(self, "x = () => (time])")
        self.assertIn("Mismatched", diagnostic["message"])

    def test_mismatched_paren_closing_bracket_rejects(self):
        assert_l001(self, "x = () => [time)")

    def test_stray_closing_bracket_rejects(self):
        assert_l001(self, "x = () => time]")

    def test_unterminated_string_in_body_rejects_l002(self):
        with self.assertRaises(SyntaxError) as ctx:
            lex('x = () => "a,b\n')
        self.assertEqual(ctx.exception.diagnostic["code"], "L002")

    def test_unterminated_block_comment_in_body_rejects_l003(self):
        with self.assertRaises(SyntaxError) as ctx:
            lex("x = () => /* a,b \n")
        self.assertEqual(ctx.exception.diagnostic["code"], "L003")


class TokenPositionTests(unittest.TestCase):
    def test_func_token_spans_full_body(self):
        src = "f(() => [1, 2][0], 3)"
        token = [t for t in lex(src) if t["type"] == "FUNC"][0]
        self.assertEqual(token.position["start"], 2)
        self.assertEqual(token.position["end"], src.index("[1") + len("[1, 2][0]"))
        self.assertEqual(token.position["line"], 1)

    def test_nested_body_position(self):
        src = "x = () => (a, b)\ny"
        token = [t for t in lex(src) if t["type"] == "FUNC"][0]
        self.assertEqual(token.position["start"], src.index("("))
        self.assertEqual(token.position["end"], src.index("\n"))

    def test_next_token_line_after_multiline_body(self):
        src = "f(() => [1,\n2], 3)"
        types = [(t["type"], t["line"]) for t in lex(src)[:-1]]
        self.assertIn(("FUNC", 1), types)
        self.assertEqual(types[-1][0], "RPAREN")


if __name__ == "__main__":
    unittest.main()
