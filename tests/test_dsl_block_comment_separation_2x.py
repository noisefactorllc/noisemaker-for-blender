"""Inline ``/*...*/`` block comments separate adjacent Blender 2.x DSL tokens.

stdlib unittest only; no Blender/bpy imports and no pytest. The contract under test
is the stage-1 lexer (``noisemaker_blender.compiler.lexer.lex``), verified against the
live reference (``shaders/src/lang/lexer.js``):

  - a block comment is its own ``COMMENT`` token and never glues neighbours:
    ``a/*c*/b`` -> IDENT@1:1, IDENT@1:7; ``1/*c*/2`` -> NUMBER@1:1, NUMBER@1:7;
    ``o0/*c*/.write`` -> OUTPUT_REF@1:1, DOT@1:8, WRITE@1:9;
  - block comments do NOT nest: the first ``*/`` closes the comment;
  - multiline block comments advance line/col to the character after ``*/``;
  - an unterminated block comment raises L003 at the comment's opening position.
"""

import sys
import unittest
from pathlib import Path

_ROOT = Path(__file__).resolve().parents[1]
sys.path.insert(0, str(_ROOT / "blender"))

from noisemaker_blender.compiler.lexer import lex  # noqa: E402


def _non_eof(src):
    """(type, lexeme, line, col) for every token, EOF dropped."""
    return [
        (t["type"], t["lexeme"], t["line"], t["col"])
        for t in lex(src)
        if t["type"] != "EOF"
    ]


class InlineBlockCommentSeparatesTokens(unittest.TestCase):
    def test_identifiers_around_comment_do_not_merge(self):
        self.assertEqual(
            [("IDENT", "a", 1, 1), ("COMMENT", "/*c*/", 1, 2), ("IDENT", "b", 1, 7)],
            _non_eof("a/*c*/b"),
        )

    def test_numbers_around_comment_stay_two_numbers(self):
        self.assertEqual(
            [("NUMBER", "1", 1, 1), ("COMMENT", "/*c*/", 1, 2), ("NUMBER", "2", 1, 7)],
            _non_eof("1/*c*/2"),
        )

    def test_surface_ref_dot_and_write_survive_comment(self):
        self.assertEqual(
            [
                ("OUTPUT_REF", "o0", 1, 1),
                ("COMMENT", "/*c*/", 1, 3),
                ("DOT", ".", 1, 8),
                ("WRITE", "write", 1, 9),
            ],
            _non_eof("o0/*c*/.write"),
        )


class BlockCommentStructure(unittest.TestCase):
    def test_block_comments_do_not_nest(self):
        # First ``*/`` closes the comment; the inner ``/*`` is plain comment text.
        self.assertEqual(
            [
                ("COMMENT", "/* a /* b */", 1, 1),
                ("IDENT", "c", 1, 14),
            ],
            _non_eof("/* a /* b */ c"),
        )

    def test_multiline_comment_advances_line_and_column(self):
        self.assertEqual(
            [
                ("IDENT", "a", 1, 1),
                ("COMMENT", "/* line1\nline2 */", 1, 3),
                ("IDENT", "b", 2, 10),
            ],
            _non_eof("a /* line1\nline2 */ b"),
        )


class UnterminatedBlockComment(unittest.TestCase):
    def test_unterminated_block_comment_is_l003_at_opening(self):
        with self.assertRaises(Exception) as ctx:
            lex("/* unterminated")
        self.assertIn("Unterminated comment", str(ctx.exception))
        diagnostic = getattr(ctx.exception, "diagnostic", {})
        self.assertEqual("L003", diagnostic.get("code"))
        self.assertEqual({"line": 1, "column": 1}, diagnostic.get("location"))


if __name__ == "__main__":
    unittest.main()
