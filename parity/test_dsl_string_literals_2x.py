#!/usr/bin/env python3
"""String-literal parity for the ported DSM lexer (Blender 2.x).

Reference semantics (reference/01-dsl-frontend.md rules 15/16, noisemaker 2.x
lexer.js): a backslash escapes exactly one following code unit, so ``\\"`` and
``\\'`` never close a single-line literal and ``\\\\`` does not escape the
closer. Escapes are NOT decoded -- the raw text is kept. A bare LF or EOF
before the closing quote raises L002 ("Unterminated string literal") located at
the opening quote. Triple-quoted literals accept newlines, do not process
escapes, and raise L002 ("Unterminated triple-quoted string") at EOF.

Stdlib only; no pytest and no Blender imports.
"""

import sys
import unittest
from pathlib import Path


sys.path.insert(0, str(Path(__file__).resolve().parents[1] / "blender"))

from noisemaker_blender.compiler import compile  # noqa: E402
from noisemaker_blender.compiler.lexer import SyntaxError_, lex  # noqa: E402

BS = "\\"
LF = "\n"
CR = "\r"
DQ = '"'
SQ = "'"
TRIPLE = DQ * 3


def strings(src):
    return [t for t in lex(src) if t["type"] == "STRING"]


class EscapedQuoteTests(unittest.TestCase):
    def test_escaped_double_quote_keeps_literal_open(self):
        toks = strings("t = " + DQ + "a" + BS + DQ + "b" + DQ)
        self.assertEqual(1, len(toks))
        self.assertEqual("a" + BS + DQ + "b", toks[0]["lexeme"])
        self.assertEqual((1, 5), (toks[0]["line"], toks[0]["col"]))

    def test_escaped_single_quote_keeps_literal_open(self):
        toks = strings("t = " + SQ + "a" + BS + SQ + "b" + SQ)
        self.assertEqual("a" + BS + SQ + "b", toks[0]["lexeme"])

    def test_escaped_backslashes_do_not_escape_the_closer(self):
        for quote in (DQ, SQ):
            with self.subTest(quote=quote):
                toks = strings("t = " + quote + "a" + BS + BS + quote)
                self.assertEqual(1, len(toks))
                self.assertEqual("a" + BS + BS, toks[0]["lexeme"])

    def test_other_quote_inside_literal_is_plain_content(self):
        self.assertEqual("a" + DQ + "b", strings(SQ + "a" + DQ + "b" + SQ)[0]["lexeme"])
        self.assertEqual("a" + SQ + "b", strings(DQ + "a" + SQ + "b" + DQ)[0]["lexeme"])

    def test_escapes_are_not_decoded(self):
        raw = "a" + BS + "n" + BS + "x41" + BS + "t"
        self.assertEqual(raw, strings(DQ + raw + DQ)[0]["lexeme"])


class LineContinuationTests(unittest.TestCase):
    def test_escaped_lf_continues_the_literal(self):
        src = "t = " + DQ + "a" + BS + LF + "b" + DQ + LF + "x"
        toks = strings(src)
        self.assertEqual("a" + BS + LF + "b", toks[0]["lexeme"])
        # The literal is closed, so scanning resumes on the real next line.
        nxt = lex(src)[-2]
        self.assertEqual(("IDENT", "x"), (nxt["type"], nxt["lexeme"]))
        self.assertEqual((3, 1), (nxt.position["line"], nxt.position["column"]))

    def test_escaped_crlf_still_terminates_single_line_literal(self):
        # Only the CR is escaped; the LF is an unescaped newline -> L002.
        with self.assertRaises(SyntaxError_) as ctx:
            lex("t = " + DQ + "a" + BS + CR + LF + "b" + DQ)
        diag = ctx.exception.diagnostic
        self.assertEqual("L002", diag["code"])
        self.assertEqual({"line": 1, "column": 5}, diag["location"])

    def test_escaped_bare_cr_is_content_not_a_break(self):
        toks = strings(DQ + "a" + BS + CR + "b" + DQ)
        self.assertEqual("a" + BS + CR + "b", toks[0]["lexeme"])
        self.assertEqual(1, lex(DQ + "a" + BS + CR + "b" + DQ)[-1]["line"])


class UnterminatedStringTests(unittest.TestCase):
    def assertL002(self, src, line, column, message):
        with self.assertRaises(SyntaxError_) as ctx:
            lex(src)
        diag = ctx.exception.diagnostic
        self.assertEqual("L002", diag["code"])
        self.assertEqual(("lexer", "error"), (diag["stage"], diag["severity"]))
        self.assertEqual({"line": line, "column": column}, diag["location"])
        self.assertEqual(message, diag["message"])
        return diag

    def test_eof_at_end_of_file(self):
        for quote in (DQ, SQ):
            with self.subTest(quote=quote):
                diag = self.assertL002(
                    "t = " + quote + "ab", 1, 5,
                    "Unterminated string literal at line 1 col 5")
                self.assertEqual(4, diag["span"]["start"])

    def test_unescaped_newline_terminates_literal(self):
        self.assertL002("t = " + DQ + "ab" + LF + "c" + DQ, 1, 5,
                        "Unterminated string literal at line 1 col 5")
        self.assertL002("x" + LF + "  " + SQ + "ab" + LF, 2, 3,
                        "Unterminated string literal at line 2 col 3")

    def test_trailing_backslash_at_eof_is_unterminated_not_a_crash(self):
        self.assertL002("t = " + DQ + "ab" + BS, 1, 5,
                        "Unterminated string literal at line 1 col 5")

    def test_location_counts_utf16_units(self):
        self.assertL002("// \U0001f600" + LF + "  " + DQ + "ab" + LF, 2, 3,
                        "Unterminated string literal at line 2 col 3")

    def test_compile_surfaces_l002(self):
        with self.assertRaises(SyntaxError_) as ctx:
            compile("t = " + DQ + "ab" + LF + "c" + DQ)
        self.assertEqual("L002", ctx.exception.diagnostic["code"])


class TripleQuotedTests(unittest.TestCase):
    def test_multiline_content_is_allowed(self):
        src = "t = " + TRIPLE + "a" + LF + "b" + TRIPLE + LF + "x"
        toks = [t for t in lex(src) if t["type"] not in ("EOF", "EQUAL")]
        self.assertEqual(["IDENT", "STRING", "IDENT"], [t["type"] for t in toks])
        self.assertEqual("a" + LF + "b", toks[1]["lexeme"])
        self.assertEqual(("x", 3, 1), (toks[2]["lexeme"], toks[2]["line"], toks[2]["col"]))

    def test_crlf_content_is_allowed_and_positions_follow(self):
        src = TRIPLE + "a" + CR + LF + "b" + TRIPLE + CR + LF + "x"
        self.assertEqual("a" + CR + LF + "b", strings(src)[0]["lexeme"])
        nxt = lex(src)[-2]
        self.assertEqual((3, 1), (nxt.position["line"], nxt.position["column"]))

    def test_escapes_are_not_processed(self):
        # ``\"""`` closes the literal; the backslash stays in the content.
        self.assertEqual("a" + BS, strings(TRIPLE + "a" + BS + TRIPLE)[0]["lexeme"])
        self.assertEqual("a" + BS + DQ + "b", strings(TRIPLE + "a" + BS + DQ + "b" + TRIPLE)[0]["lexeme"])

    def test_unterminated_at_eof(self):
        for src, line, column in (
            (TRIPLE + "a", 1, 1),
            ("  " + TRIPLE + "a" + LF + "b", 1, 3),
            ("x" + LF + TRIPLE + "a" + LF + LF, 2, 1),
        ):
            with self.subTest(src=src):
                with self.assertRaises(SyntaxError_) as ctx:
                    lex(src)
                diag = ctx.exception.diagnostic
                self.assertEqual("L002", diag["code"])
                self.assertEqual({"line": line, "column": column}, diag["location"])
                self.assertEqual(
                    "Unterminated triple-quoted string at line %d col %d" % (line, column),
                    diag["message"])


    def test_unterminated_message_matches_location_after_legacy_drift(self):
        # A preceding literal whose backslash swallows an LF leaves the legacy
        # line counter one short. The triple-quote message must use recomputed
        # coordinates, exactly like the single-quote path.
        for src, line, column in (
            ("\"a" + BS + LF + "b\"\n  " + TRIPLE + "oops", 3, 3),
            (TRIPLE + "a" + LF + "b" + TRIPLE + "\n  " + TRIPLE + "oops", 3, 3),
        ):
            with self.subTest(src=src):
                with self.assertRaises(SyntaxError_) as ctx:
                    lex(src)
                diag = ctx.exception.diagnostic
                self.assertEqual("L002", diag["code"])
                self.assertEqual({"line": line, "column": column}, diag["location"])
                self.assertEqual(
                    "Unterminated triple-quoted string at line %d col %d" % (line, column),
                    diag["message"])
        # No drift: the pinned shape from parity/test_compiler.py still holds.
        with self.assertRaises(SyntaxError_) as ctx:
            lex("\n  " + TRIPLE + "a\nb")
        self.assertEqual("Unterminated triple-quoted string at line 2 col 3",
                         ctx.exception.diagnostic["message"])


if __name__ == "__main__":
    unittest.main()
