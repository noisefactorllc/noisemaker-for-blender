"""Single-line ``/*...*/`` block comments must separate tokens like whitespace.

stdlib unittest only; no Blender/bpy imports and no pytest. The contract under test
is the stage-1 lexer (``noisemaker_blender.compiler.lexer.lex``): a block comment is
emitted as its own ``COMMENT`` token, so it can never glue two adjacent tokens
together and never shifts the reported line/column of later tokens beyond its own
width.

Reference: reference/01-dsl-frontend.md 1.4 rules 2-3 -- comments are emitted as
``COMMENT`` tokens with the full lexeme (delimiters included), and the lexer resumes
scanning on the character right after ``*/``.
"""

import sys
import unittest
from pathlib import Path

_ROOT = Path(__file__).resolve().parents[1]
sys.path.insert(0, str(_ROOT / "blender"))

from noisemaker_blender.compiler.lexer import lex  # noqa: E402


def _tk(src):
    """(type, lexeme, line, col) for every token, EOF included."""
    return [(t["type"], t["lexeme"], t["line"], t["col"]) for t in lex(src)]


def _non_eof(src):
    return [row for row in _tk(src) if row[0] != "EOF"]


class BlockCommentSeparatesTokens(unittest.TestCase):
    def test_search_namespace_is_not_glued_to_keyword(self):
        self.assertEqual(
            [("SEARCH", "search", 1, 1), ("COMMENT", "/*c*/", 1, 7), ("IDENT", "synth", 1, 12)],
            _non_eof("search/*c*/synth"),
        )

    def test_let_binding_separates_let_name_and_callee(self):
        self.assertEqual(
            [
                ("LET", "let", 1, 1),
                ("COMMENT", "/*c*/", 1, 4),
                ("IDENT", "x", 1, 9),
                ("EQUAL", "=", 1, 10),
                ("IDENT", "noise", 1, 11),
                ("LPAREN", "(", 1, 16),
                ("RPAREN", ")", 1, 17),
            ],
            _non_eof("let/*c*/x=noise()"),
        )

    def test_kwarg_value_after_colon(self):
        self.assertEqual(
            [
                ("IDENT", "noise", 1, 1),
                ("LPAREN", "(", 1, 6),
                ("IDENT", "scale", 1, 7),
                ("COLON", ":", 1, 12),
                ("COMMENT", "/*c*/", 1, 13),
                ("NUMBER", "2", 1, 18),
                ("RPAREN", ")", 1, 19),
            ],
            _non_eof("noise(scale:/*c*/2)"),
        )

    def test_operator_after_number_stays_an_operator(self):
        self.assertEqual(
            [
                ("NUMBER", "1", 1, 1),
                ("COMMENT", "/*c*/", 1, 2),
                ("PLUS", "+", 1, 7),
                ("NUMBER", "2", 1, 8),
            ],
            _non_eof("1/*c*/+2"),
        )

    def test_two_numbers_around_a_comment_stay_two_numbers(self):
        self.assertEqual(
            [("NUMBER", "1", 1), ("COMMENT", "/*c*/", 1), ("NUMBER", "2", 1)],
            [(t, x, l) for t, x, l, _c in _non_eof("1/*c*/2")],
        )

    def test_empty_comment_still_separates(self):
        self.assertEqual(
            [("COMMENT", "/**/", 1, 1), ("IDENT", "a", 1, 5), ("COMMENT", "/**/", 1, 6), ("IDENT", "b", 1, 10)],
            _non_eof("/**/a/**/b"),
        )


class BlockCommentKeepsLocations(unittest.TestCase):
    CASES = (
        "search/*c*/synth",
        "let/*c*/x=noise()",
        "noise(scale:/*c*/2)",
        "1/*c*/+2",
        "a/*c*//*d*/b",
        "x/* a * b */y",
        "o0/*c*/.write(/*y*/o0)",
        "x/*c*/\r\ny",
    )

    def test_reported_position_matches_source_offsets(self):
        for src in self.CASES:
            with self.subTest(src=src):
                for tok in lex(src):
                    if tok["type"] == "EOF":
                        continue
                    pos = tok.position
                    head = src[: pos["start"]]
                    line = head.count("\n") + 1
                    col = pos["start"] - head.rfind("\n")
                    self.assertEqual((line, col), (tok["line"], tok["col"]))
                    self.assertEqual(src[pos["start"]: pos["end"]], tok["lexeme"])

    def test_comment_contains_no_adjacent_source(self):
        # The COMMENT lexeme is exactly the /*...*/ text: nothing glued on either side.
        for src in self.CASES:
            with self.subTest(src=src):
                for tok in lex(src):
                    if tok["type"] == "COMMENT":
                        self.assertTrue(tok["lexeme"].startswith("/*"))
                        self.assertTrue(tok["lexeme"].endswith("*/"))
                        self.assertEqual(1, tok["lexeme"].count("*/"))

    def test_single_line_comment_keeps_following_tokens_on_same_line(self):
        toks = _non_eof("x/* c */ y")
        self.assertEqual([1, 1, 1], [row[2] for row in toks])
        self.assertEqual([("IDENT", "x"), ("COMMENT", "/* c */"), ("IDENT", "y")],
                         [(t, x) for t, x, _l, _c in toks])

    def test_newline_after_comment_still_starts_next_line(self):
        self.assertEqual(
            [("IDENT", "x", 1, 1), ("COMMENT", "/*c*/", 1, 2), ("IDENT", "y", 2, 1)],
            _non_eof("x/*c*/\r\ny"),
        )

    def test_multiple_adjacent_comments_each_stay_separate_tokens(self):
        self.assertEqual(
            [
                ("COMMENT", "/*c*/", 1, 1),
                ("COMMENT", "/*d*/", 1, 6),
                ("COMMENT", "/*e*/", 1, 11),
                ("IDENT", "x", 1, 16),
            ],
            _non_eof("/*c*//*d*//*e*/x"),
        )

    def test_star_or_slash_inside_comment_does_not_end_it_early(self):
        self.assertEqual(
            [("IDENT", "x", 1, 1), ("COMMENT", "/*a*b*/", 1, 2), ("IDENT", "y", 1, 9)],
            _non_eof("x/*a*b*/y"),
        )
        self.assertEqual(
            [("IDENT", "x", 1, 1), ("COMMENT", "/*a/b*/", 1, 2), ("IDENT", "y", 1, 9)],
            _non_eof("x/*a/b*/y"),
        )


class UnterminatedBlockComment(unittest.TestCase):
    def test_unterminated_comment_is_a_lex_error(self):
        with self.assertRaises(Exception) as ctx:
            lex("x /*c")
        self.assertIn("Unterminated comment", str(ctx.exception))
        self.assertEqual("L003", getattr(ctx.exception, "diagnostic", {}).get("code"))


if __name__ == "__main__":
    unittest.main()
