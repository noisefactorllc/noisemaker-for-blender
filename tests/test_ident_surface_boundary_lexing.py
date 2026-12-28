"""Surface-ref boundary, identifier/case and unexpected-character lexing (2.x DSL).

Pins the reference lexer's rules (``shaders/src/lang/lexer.js`` lines 204-296 and
473-485, documented in ``reference/01-dsl-frontend.md`` rules 4-10, 18, 19):

  * rules 4-10 are *bare fixed-offset character compares* -- the surface prefix
    only tokenizes when a digit follows it immediately, and the identifier update
    happens afterwards. So a digit run that is part of a longer word
    (``o0_foo``, ``vol0_tmp``, ``rgba0_bg``...) falls through to rule 18 and the
    whole word is a single ``IDENT``;
  * rule 4's range check (``/^o[0-7]$/``, skipped for a member segment after
    ``DOT``) only runs on the ``OUTPUT_REF`` path, so ``o8`` alone raises L004
    while ``o8_custom`` (rule 18) and ``x.o8`` (member segment) do not;
  * rule 18 starts at ``[A-Za-z_]`` and keywords are an exact lowercase match,
    so ``_``, ``_a``, ``_0``, ``O0``, ``S0``, ``Let``, ``True``, ``Render`` are
    all ``IDENT``;
  * rule 19 throws L001 for any other character outside strings/comments, with
    the line/column of that character.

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


def lexeme_boundary_words():
    return [
        "o0_foo",
        "o0a",
        "s1_copy",
        "vol0_tmp",
        "geo1x",
        "xyz0_pos",
        "vel2_in",
        "rgba0_bg",
        "mesh0_hi",
    ]


class SurfaceRefBoundaryTests(unittest.TestCase):
    def test_ref_prefix_inside_word_is_plain_ident(self):
        for src in lexeme_boundary_words():
            with self.subTest(src=src):
                self.assertEqual(toks(src), [("IDENT", src)])

    def test_ref_prefix_with_identifier_tail_is_plain_ident(self):
        for src in ("s07x", "vol10a", "mesh07_", "_o0", "geo0_1"):
            with self.subTest(src=src):
                self.assertEqual(toks(src), [("IDENT", src)])

    def test_digit_run_is_greedy(self):
        self.assertEqual(toks("xyz100"), [("XYZ_REF", "xyz100")])
        self.assertEqual(toks("vol10"), [("VOL_REF", "vol10")])
        self.assertEqual(toks("s07"), [("SOURCE_REF", "s07")])

    def test_bare_refs_still_tokenize(self):
        expected = [
            ("OUTPUT_REF", ["o0", "o7"]),
            ("SOURCE_REF", ["s0", "s7"]),
            ("VOL_REF", ["vol0", "vol7"]),
            ("GEO_REF", ["geo0", "geo7"]),
            ("XYZ_REF", ["xyz0", "xyz7"]),
            ("VEL_REF", ["vel0", "vel7"]),
            ("RGBA_REF", ["rgba0", "rgba7"]),
            ("MESH_REF", ["mesh0", "mesh7"]),
        ]
        for token_type, lexemes in expected:
            for lexeme in lexemes:
                with self.subTest(lexeme=lexeme):
                    self.assertEqual(toks(lexeme), [(token_type, lexeme)])

    def test_ref_before_plain_punctuation_still_tokenizes(self):
        self.assertEqual(
            toks("o3)"),
            [("OUTPUT_REF", "o3"), ("RPAREN", ")")],
        )
        self.assertEqual(toks("s2;"), [("SOURCE_REF", "s2"), ("SEMICOLON", ";")])

    def test_every_family_allows_member_dot_after_ref(self):
        self.assertEqual(
            toks("a.vol1.b"),
            [
                ("IDENT", "a"),
                ("DOT", "."),
                ("VOL_REF", "vol1"),
                ("DOT", "."),
                ("IDENT", "b"),
            ],
        )
        self.assertEqual(toks("mesh7"), [("MESH_REF", "mesh7")])

    def test_boundary_word_then_ref_keeps_positions_and_resumes(self):
        self.assertEqual(
            toks("o0_foo + o1"),
            [
                ("IDENT", "o0_foo"),
                ("PLUS", "+"),
                ("OUTPUT_REF", "o1"),
            ],
        )
        tokens = lex("vol0_tmp vol1")
        self.assertEqual(tokens[0], {"type": "IDENT", "lexeme": "vol0_tmp", "line": 1, "col": 1})
        self.assertEqual(tokens[1], {"type": "VOL_REF", "lexeme": "vol1", "line": 1, "col": 10})

    def test_trailing_underscore_boundary_is_ident(self):
        for src in ("o8_", "mesh0_", "vel0_", "s0_"):
            with self.subTest(src=src):
                self.assertEqual(toks(src), [("IDENT", src)])


class OutOfRangeOutputRefTests(unittest.TestCase):
    def assert_l004(self, src, lexeme):
        with self.assertRaises(SyntaxError) as ctx:
            lex(src)
        diagnostic = ctx.exception.diagnostic
        self.assertEqual(diagnostic["code"], "L004")
        self.assertEqual(diagnostic["stage"], "lexer")
        self.assertEqual(diagnostic["severity"], "error")
        self.assertEqual(diagnostic["location"], {"line": 1, "column": 1})
        self.assertEqual(diagnostic["span"], {"start": 0, "end": len(lexeme)})
        self.assertIn(lexeme, diagnostic["message"])

    def test_standalone_out_of_range_raises(self):
        for lexeme in ("o8", "o9", "o10"):
            with self.subTest(lexeme=lexeme):
                self.assert_l004(lexeme, lexeme)

    def test_out_of_range_line_and_column_track_source(self):
        with self.assertRaises(SyntaxError) as ctx:
            lex("let a = 1\n  o9")
        diagnostic = ctx.exception.diagnostic
        self.assertEqual(diagnostic["code"], "L004")
        self.assertEqual(diagnostic["location"], {"line": 2, "column": 3})

    def test_out_of_range_with_identifier_tail_does_not_raise(self):
        for src in lexeme_boundary_words():
            with self.subTest(src=src):
                lex(src)
        self.assertEqual(toks("o8_custom"), [("IDENT", "o8_custom")])
        self.assertEqual(toks("o10x"), [("IDENT", "o10x")])

    def test_out_of_range_after_dot_is_member_segment(self):
        self.assertEqual(
            toks("a.o8"),
            [("IDENT", "a"), ("DOT", "."), ("OUTPUT_REF", "o8")],
        )
        self.assertEqual(
            toks("a.o8.b"),
            [
                ("IDENT", "a"),
                ("DOT", "."),
                ("OUTPUT_REF", "o8"),
                ("DOT", "."),
                ("IDENT", "b"),
            ],
        )

    def test_out_of_range_word_then_member_segment(self):
        self.assertEqual(
            toks("o0_foo.o8"),
            [
                ("IDENT", "o0_foo"),
                ("DOT", "."),
                ("OUTPUT_REF", "o8"),
            ],
        )


class IdentifierCaseTests(unittest.TestCase):
    def test_underscore_and_uppercase_are_idents(self):
        for src in ("_", "_a", "_0", "O0", "S0", "Let", "True", "Render"):
            with self.subTest(src=src):
                self.assertEqual(toks(src), [("IDENT", src)])

    def test_keywords_are_lowercase_only(self):
        for src, token_type in (
            ("let", "LET"),
            ("true", "TRUE"),
            ("render", "RENDER"),
        ):
            with self.subTest(src=src):
                self.assertEqual(toks(src), [(token_type, src)])

    def test_underscore_prefixed_keyword_lookalike_is_ident(self):
        self.assertEqual(toks("_let"), [("IDENT", "_let")])
        self.assertEqual(toks("letx"), [("IDENT", "letx")])


class UnexpectedCharacterTests(unittest.TestCase):
    def assert_l001(self, src, line, column, char):
        with self.assertRaises(SyntaxError) as ctx:
            lex(src)
        diagnostic = ctx.exception.diagnostic
        self.assertEqual(diagnostic["code"], "L001")
        self.assertEqual(diagnostic["stage"], "lexer")
        self.assertEqual(diagnostic["location"], {"line": line, "column": column})
        self.assertIn("Unexpected character '%s'" % char, diagnostic["message"])

    def test_ascii_symbols_raise(self):
        for char in ("@", "$", "~", "?", "|", "\\", "&", "%"):
            with self.subTest(char=char):
                self.assert_l001(char, 1, 1, char)

    def test_column_tracks_offset(self):
        self.assert_l001("let x = @", 1, 9, "@")
        self.assert_l001("let a = 1\n  $", 2, 3, "$")

    def test_line_and_column_after_block_comment(self):
        self.assert_l001("/* a\nb */ @", 2, 6, "@")

    def test_non_ascii_symbols_raise(self):
        self.assert_l001("\u00a7", 1, 1, "\u00a7")
        self.assert_l001("let a = 1\n  \u20ac", 2, 3, "\u20ac")

    def test_unexpected_char_inside_string_or_comment_is_clean(self):
        self.assertEqual(
            toks("let a = 'x@y'"),
            [("LET", "let"), ("IDENT", "a"), ("EQUAL", "="), ("STRING", "x@y")],
        )
        self.assertEqual(toks("// @ $\n1"), [("COMMENT", "// @ $"), ("NUMBER", "1")])
        self.assertEqual(toks('"""a\nb@"""'), [("STRING", "a\nb@")])
        self.assertEqual(toks("/* @ $ */"), [("COMMENT", "/* @ $ */")])


if __name__ == "__main__":
    unittest.main()
