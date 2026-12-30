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


def _rejects(src):
    """True when the lexer raises a diagnostic instead of returning tokens."""
    try:
        lex(src)
    except SyntaxError:
        return True
    return False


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


class TripleQuotedBodyTests(unittest.TestCase):
    """A ``\"\"\"…\"\"\"`` literal is one string, whichever quote it contains."""

    def test_triple_quoted_comma_and_paren_do_not_split_body(self):
        self.assertEqual(func_lexeme('x = () => """a,b(c)"""'), '"""a,b(c)"""')

    def test_triple_quoted_embedded_double_quote_keeps_body(self):
        # A lone \" inside the literal must not be read as its closing quote.
        self.assertEqual(func_lexeme('x = () => """a"b"""'), '"""a"b"""')
        self.assertEqual(func_lexeme('x = () => """a""b"""'), '"""a""b"""')

    def test_triple_quoted_newline_inside_body_is_not_a_stop(self):
        self.assertEqual(func_lexeme('x = () => """a\nb,c"""'), '"""a\nb,c"""')

    def test_triple_quoted_body_matches_plain_literal_scan(self):
        # Same literal, arrow or not: the closing delimiter is the first \`\"\"\"\`.
        for literal in ('"""a"b"""', '"""a)b"""', '"""x,y"""'):
            with self.subTest(literal=literal):
                plain = [lexeme for lexeme in toks("x = " + literal) if lexeme[0] == "STRING"]
                self.assertEqual(1, len(plain))
                self.assertEqual(literal, func_lexeme("x = () => " + literal))

    def test_body_terminates_after_triple_quoted_literal(self):
        self.assertEqual(toks('f(() => """x\ny""", 2)'), [
            ("IDENT", "f"),
            ("LPAREN", "("),
            ("FUNC", '"""x\ny"""'),
            ("COMMA", ","),
            ("NUMBER", "2"),
            ("RPAREN", ")"),
        ])

    def test_unterminated_triple_quoted_body_rejects_l002(self):
        for src in ('x = () => """open', 'x = () => """a\nb'):
            with self.subTest(src=src):
                with self.assertRaises(SyntaxError) as ctx:
                    lex(src)
                self.assertEqual(ctx.exception.diagnostic["code"], "L002")
                self.assertIn("triple-quoted", ctx.exception.diagnostic["message"])

    def test_empty_triple_quoted_literal_is_a_whole_body(self):
        # Six quotes are one empty literal, not a body that ends at the first
        # closing delimiter. Boundary: the literal starts and ends on the body.
        self.assertEqual(func_lexeme('x = () => """"""'), '""""""')
        self.assertEqual(toks('f(() => """""", 1)'), [
            ("IDENT", "f"),
            ("LPAREN", "("),
            ("FUNC", '""""""'),
            ("COMMA", ","),
            ("NUMBER", "1"),
            ("RPAREN", ")"),
        ])

    def test_quote_runs_agree_with_plain_literal_scan(self):
        # Boundary sweep: for every run of 1..9 quotes the arrow body must
        # accept exactly the sources a plain literal accepts (six and eight
        # quotes are a closed empty literal; odd/short runs are unterminated).
        for count in range(1, 10):
            quotes = '"' * count
            with self.subTest(quotes=count):
                plain_rejected = _rejects("x = " + quotes)
                self.assertEqual(plain_rejected, _rejects("x = () => " + quotes))
                if not plain_rejected:
                    self.assertEqual(quotes, func_lexeme("x = () => " + quotes))

    def test_adjacent_triple_quoted_literals_stay_in_one_body(self):
        self.assertEqual(
            func_lexeme('x = () => """a""" + """b,c"""'),
            '"""a""" + """b,c"""',
        )
        self.assertEqual(toks('f(() => """a""" + """b,c""", 2)'), [
            ("IDENT", "f"),
            ("LPAREN", "("),
            ("FUNC", '"""a""" + """b,c"""'),
            ("COMMA", ","),
            ("NUMBER", "2"),
            ("RPAREN", ")"),
        ])

    def test_comment_markers_inside_triple_quoted_body_are_content(self):
        for body in ('"""// not a comment"""', '"""/* not a comment */"""'):
            with self.subTest(body=body):
                self.assertEqual(func_lexeme("x = () => " + body), body)


class BoundaryTests(unittest.TestCase):
    def test_deeply_nested_body_stays_one_token(self):
        body = "(" * 40 + "1" + ")" * 40
        self.assertEqual(func_lexeme("x = () => " + body + "\ny"), body)

    def test_empty_body_of_only_whitespace_variants_rejects(self):
        for src in ("x = () => \t", "x = () => \r\n", "f(() => , 1)"):
            with self.subTest(src=src):
                assert_l001(self, src)

    def test_body_after_crlf_line_break_is_not_swallowed(self):
        self.assertEqual(toks("x = () => 1 + 2\r\ny"), [
            ("IDENT", "x"),
            ("EQUAL", "="),
            ("FUNC", "1 + 2"),
            ("IDENT", "y"),
        ])

    def test_lf_and_crlf_sources_agree_after_normalisation(self):
        lf = 'f(() => """a\nb""", 2)\ny'
        crlf = lf.replace("\n", "\r\n")
        self.assertEqual(
            [(t, x.replace("\r\n", "\n")) for t, x in toks(lf)],
            [(t, x.replace("\r\n", "\n")) for t, x in toks(crlf)],
        )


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

    def test_position_after_multiline_triple_quoted_body(self):
        # A newline inside the literal must not shift the coordinates of the
        # tokens that follow the body: the comma sits at line 2, column 5.
        src = 'f(() => """a,\nb""", 2)'
        func = [t for t in lex(src) if t["type"] == "FUNC"][0]
        self.assertEqual(func.position, {
            "line": 1,
            "column": 3,
            "start": src.index("() =>"),
            "end": src.index('""",') + 3,
        })
        comma = [t for t in lex(src) if t["type"] == "COMMA"][0]
        self.assertEqual((comma.position["line"], comma.position["column"]), (2, 5))
        self.assertEqual(comma.position["start"], src.index('", 2)') + 1)


if __name__ == "__main__":
    unittest.main()
