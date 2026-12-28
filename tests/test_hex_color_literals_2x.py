"""Hex colour literal lengths and L001 diagnostics (Blender 2.x DSL lexer).

Pinned canonical noisemaker 2.x behaviour (``shaders/src/lang/lexer.js`` rule 11):

  * ``#`` consumes a greedy ``[0-9a-fA-F]`` run and emits ``HEX`` only when the
    lexeme (including ``#``) is exactly 4, 7 or 9 characters *and* the run is not
    followed by an identifier character ``[A-Za-z0-9_]``;
  * every other ``#`` form falls through to the catch-all and raises ``L001``
    ("Unexpected character '#' at line 1 col 1").

Stdlib ``unittest`` only; no Blender, no GL, no reference harness.
"""
import os
import sys
import unittest

ROOT = os.path.dirname(os.path.dirname(os.path.abspath(__file__)))
sys.path.insert(0, os.path.join(ROOT, "blender"))

from noisemaker_blender.compiler.lang_data import DIAGNOSTICS  # noqa: E402
from noisemaker_blender.compiler.lexer import lex  # noqa: E402

VALID = (
    "#fff",
    "#123456",
    "#12345678",
    "#aBc",
    "#AbCdEf09",
)

INVALID = (
    "#",
    "#1",
    "#12",
    "#1234",
    "#12345",
    "#1234567",
    "#123456789",
    "#ggg",
    "#123g",
    "#123456z",
    "#123_",
)


def tokens(src):
    """(type, lexeme) pairs with the trailing EOF dropped."""
    return [(t["type"], t["lexeme"]) for t in lex(src)[:-1]]


def diagnostic(src):
    """Lex ``src`` expecting a located error; return its diagnostic dict."""
    try:
        lex(src)
    except SyntaxError as exc:
        diag = getattr(exc, "diagnostic", None)
        if diag is None:  # pragma: no cover - the port always attaches one
            raise AssertionError("error carried no diagnostic: %r" % (exc,))
        return diag
    raise AssertionError("expected a located error for %r, none was raised" % (src,))


class ValidHexLiteralTests(unittest.TestCase):
    def test_valid_literals_emit_a_single_hex_token(self):
        for src in VALID:
            with self.subTest(src=src):
                self.assertEqual(tokens(src), [("HEX", src)])

    def test_hex_lexeme_keeps_leading_hash_and_original_case(self):
        for src in VALID:
            with self.subTest(src=src):
                token = lex(src)[0]
                self.assertEqual(token["lexeme"], src)
                self.assertEqual((token["line"], token["col"]), (1, 1))

    def test_valid_lengths_are_four_seven_and_nine(self):
        for src in VALID:
            with self.subTest(src=src):
                self.assertIn(len(src), (4, 7, 9))

    def test_valid_literal_followed_by_punctuation_or_space(self):
        for src in VALID:
            with self.subTest(src=src):
                self.assertEqual(tokens(src + " )"), [("HEX", src), ("RPAREN", ")")])
                self.assertEqual(tokens(src + "."), [("HEX", src), ("DOT", ".")])
                self.assertEqual(tokens(src + ";"), [("HEX", src), ("SEMICOLON", ";")])

    def test_valid_literal_inside_a_color_argument(self):
        src = "solid(color: #aBc).write(o0)"
        self.assertEqual(
            [(t["type"], t["lexeme"]) for t in lex(src)][:3],
            [("IDENT", "solid"), ("LPAREN", "("), ("IDENT", "color")],
        )
        self.assertEqual(
            [t["lexeme"] for t in lex(src) if t["type"] == "HEX"], ["#aBc"]
        )


class InvalidHexLiteralTests(unittest.TestCase):
    def test_invalid_literals_raise_l001(self):
        for src in INVALID:
            with self.subTest(src=src):
                self.assertEqual(diagnostic(src)["code"], "L001")

    def test_diagnostic_message_and_location_at_the_hash(self):
        for src in INVALID:
            with self.subTest(src=src):
                diag = diagnostic(src)
                self.assertEqual(
                    diag["message"], "Unexpected character '#' at line 1 col 1"
                )
                self.assertEqual(diag["location"], {"line": 1, "column": 1})
                self.assertEqual(diag["span"], {"start": 0, "end": 1})
                self.assertEqual(diag["stage"], DIAGNOSTICS["L001"]["stage"])
                self.assertEqual(diag["stage"], "lexer")
                self.assertEqual(diag["severity"], "error")

    def test_invalid_literal_never_yields_a_partial_hex_token(self):
        # No shorter HEX token plus an IDENT: '#123g', '#123456z' and '#123_'
        # are whole-literal failures.
        for src in INVALID:
            with self.subTest(src=src):
                with self.assertRaises(SyntaxError):
                    lex(src)

    def test_hash_at_non_zero_column_reports_that_column(self):
        for src in INVALID:
            with self.subTest(src=src):
                self.assertEqual(
                    diagnostic("x = " + src)["location"], {"line": 1, "column": 5}
                )

    def test_invalid_literal_on_a_later_line_reports_that_line(self):
        for src in INVALID:
            with self.subTest(src=src):
                self.assertEqual(
                    diagnostic("\n\nsolid(color: " + src + ")")["location"],
                    {"line": 3, "column": 14},
                )


if __name__ == "__main__":
    unittest.main()
