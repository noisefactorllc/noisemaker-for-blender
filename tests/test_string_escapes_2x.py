"""Escaped quotes and unterminated string literals in the Blender 2.x DSL lexer.

Covers two user-visible contracts of ``noisemaker_blender.compiler.lexer``:

  * a backslash escapes exactly one following code unit, so ``\\"`` / ``\\\\``
    inside a string argument do not close the literal (and are NOT decoded --
    the raw text is kept, per reference/01-dsl-frontend.md rules 15/16);
  * an unterminated literal (EOF or a bare newline) raises ``SyntaxError_``
    with an L002 diagnostic whose ``location``/``span`` -- and whose message
    text -- point at the opening quote, never crash and never drift.

Stdlib unittest only; no bpy, no Blender GUI.
"""

import sys
import unittest
from pathlib import Path

ROOT = Path(__file__).resolve().parents[1]
sys.path.insert(0, str(ROOT / "blender"))

from noisemaker_blender.compiler.lexer import SyntaxError_, lex  # noqa: E402
from noisemaker_blender.compiler.parser import parse  # noqa: E402


def strings(src):
    return [t for t in lex(src) if t["type"] == "STRING"]


class EscapedQuoteTests(unittest.TestCase):
    def test_escaped_double_quote_does_not_close_the_literal(self):
        toks = strings('write "a\\"b" ;')
        self.assertEqual(1, len(toks))
        # Raw, undecoded content: backslash and quote both survive.
        self.assertEqual('a\\"b', toks[0]["lexeme"])
        self.assertEqual((1, 7), (toks[0]["line"], toks[0]["col"]))

    def test_escaped_backslash_does_not_escape_the_closing_quote(self):
        toks = strings('write "back\\\\slash" ;')
        self.assertEqual(1, len(toks))
        self.assertEqual("back\\\\slash", toks[0]["lexeme"])

    def test_escaped_quote_in_single_quoted_string(self):
        toks = strings("write 'it\\'s' ;")
        self.assertEqual(1, len(toks))
        self.assertEqual("it\\'s", toks[0]["lexeme"])

    def test_trailing_backslash_before_closing_quote_is_unterminated(self):
        # "a\" -- the backslash escapes the quote, so the literal stays open.
        with self.assertRaises(SyntaxError_) as ctx:
            lex('write "a\\"')
        self.assertEqual("L002", ctx.exception.diagnostic["code"])

    def test_escaped_quote_in_triple_quoted_string(self):
        toks = strings('write """a\\"b""" ;')
        self.assertEqual(1, len(toks))
        self.assertEqual('a\\"b', toks[0]["lexeme"])

    def test_backslash_newline_is_kept_raw_inside_literal(self):
        # A backslash swallows the newline while scanning, so the literal
        # continues; the raw text (backslash + newline) is preserved.
        toks = strings('write "a\\\nb" ;')
        self.assertEqual(1, len(toks))
        self.assertEqual("a\\\nb", toks[0]["lexeme"])

    def test_escaped_quote_and_backslash_in_subchain_argument(self):
        src = ('search synth, render\n'
               'perlin(scale: 8)\n'
               '  .subchain(name: "a\\"quoted\\" \\\\path", id: "x1") {\n'
               '    .grain(alpha: 0.2)\n'
               '  }\n')
        sub = parse(lex(src))["plans"][0]["chain"][1]
        self.assertEqual("Subchain", sub["type"])
        self.assertEqual('a\\"quoted\\" \\\\path', sub["name"])
        self.assertEqual("x1", sub["id"])
        self.assertEqual(["grain"], [c["name"] for c in sub["body"]])


class UnterminatedStringTests(unittest.TestCase):
    def assert_diagnostic(self, src, line, column, start, end, needle):
        with self.assertRaises(SyntaxError_) as ctx:
            lex(src)
        diag = ctx.exception.diagnostic
        self.assertEqual("L002", diag["code"])
        self.assertEqual(("lexer", "error"), (diag["stage"], diag["severity"]))
        self.assertEqual({"line": line, "column": column}, diag["location"])
        self.assertEqual({"start": start, "end": end}, diag["span"])
        # The human-readable message must agree with the structured location.
        self.assertIn(needle, diag["message"])
        return diag

    def test_unterminated_at_eof(self):
        self.assert_diagnostic('write "oops', 1, 7, 6, 11,
                               "Unterminated string literal at line 1 col 7")

    def test_unterminated_at_unescaped_newline(self):
        # span stops at the newline that ends the literal, not at EOF.
        self.assert_diagnostic('let a = 1;\nwrite "oops\nmore" ;\n', 2, 7, 17, 22,
                               "Unterminated string literal at line 2 col 7")

    def test_single_quoted_variant(self):
        self.assert_diagnostic("x = 'oops\nnext", 1, 5, 4, 9,
                               "Unterminated string literal at line 1 col 5")

    def test_lone_backslash_at_eof_does_not_crash(self):
        for src in ('"\\', "write 'a\\'", 'write "a\\\\\\'):
            with self.subTest(src=src):
                with self.assertRaises(SyntaxError_):
                    lex(src)

    def test_message_location_matches_after_escaped_newline_drift(self):
        # A preceding string whose backslash swallows a newline leaves the
        # scanner's legacy line counter one short; the diagnostic must still
        # report the real line/col in both message and location.
        diag = self.assert_diagnostic('let a = "x\\\ny";\nwrite "bad\n', 3, 7, 22, 26,
                                      "Unterminated string literal at line 3 col 7")
        self.assertNotIn("line 2 col 7", diag["message"])

    def test_unterminated_inside_subchain_does_not_crash(self):
        src = 'search synth, render\nperlin(scale: 8)\n  .subchain(name: "oops\n'
        with self.assertRaises(SyntaxError_) as ctx:
            parse(lex(src))
        diag = ctx.exception.diagnostic
        self.assertEqual("L002", diag["code"])
        self.assertEqual({"line": 3, "column": 19}, diag["location"])


if __name__ == "__main__":
    unittest.main()
