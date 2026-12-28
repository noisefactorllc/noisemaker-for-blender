#!/usr/bin/env python3
"""Line-ending and diagnostic-position parity for the ported DSM lexer.

Reference semantics (reference/01-dsl-frontend.md §1.2, noisemaker 2.x lexer.js):
space, tab and CR advance ``col`` by one and are skipped; only LF (\\n) starts a
new line. So CRLF (\\r\\n) is "column + 1, then new line", never a double break,
and a bare CR is whitespace rather than a line terminator. Line/column are
1-based and count UTF-16 code units.

Stdlib only; no pytest and no Blender imports.
"""

import sys
import unittest
from pathlib import Path


sys.path.insert(0, str(Path(__file__).resolve().parents[1] / "blender"))

from noisemaker_blender.compiler import compile  # noqa: E402
from noisemaker_blender.compiler.lexer import SyntaxError_, lex  # noqa: E402

PROGRAM = (
    "search synth\n"
    "noise().write(o0)\n"
    "render(o0)\n"
)


def tokens_by_lexeme(src):
    return {t["lexeme"]: t for t in lex(src) if t["type"] != "EOF"}


class LineBreakTests(unittest.TestCase):
    def test_lf_advances_line_and_resets_column(self):
        toks = tokens_by_lexeme("a\nb")
        self.assertEqual((1, 1), (toks["a"]["line"], toks["a"]["col"]))
        self.assertEqual((2, 1), (toks["b"]["line"], toks["b"]["col"]))

    def test_crlf_advances_line_once_and_resets_column(self):
        toks = tokens_by_lexeme("a\r\nb")
        self.assertEqual((2, 1), (toks["b"]["line"], toks["b"]["col"]))
        # Not line 1 (CR is not a line break) and not line 3 (one break, not two).
        self.assertNotIn(toks["b"]["line"], (1, 3))

    def test_eof_reports_accurate_final_line(self):
        for src, line, col in (("a\nb\n", 3, 1), ("a\nb", 2, 2), ("a\r\nb\r\n", 3, 1)):
            eof = lex(src)[-1]
            self.assertEqual("EOF", eof["type"])
            self.assertEqual((line, col), (eof["line"], eof["col"]), repr(src))

    def test_crlf_program_compiles_cleanly_with_same_plan_as_lf(self):
        lf = compile(PROGRAM)
        crlf = compile(PROGRAM.replace("\n", "\r\n"))
        self.assertEqual([], lf["diagnostics"])
        self.assertEqual([], crlf["diagnostics"])
        self.assertEqual(lf["plans"], crlf["plans"])


class CarriageReturnColumnTests(unittest.TestCase):
    def test_bare_cr_is_one_column_not_a_line_break(self):
        toks = tokens_by_lexeme("a\rb")
        self.assertEqual((1, 3), (toks["b"]["line"], toks["b"]["col"]))
        self.assertEqual(1, toks["b"]["line"])  # CR-only never opens line 2

    def test_cr_and_crlf_produce_different_columns(self):
        cr = tokens_by_lexeme("a\rb")["b"]
        crlf = tokens_by_lexeme("a\r\nb")["b"]
        self.assertEqual((1, 3), (cr["line"], cr["col"]))
        self.assertEqual((2, 1), (crlf["line"], crlf["col"]))
        self.assertNotEqual(cr["line"], crlf["line"])

    def test_line_comment_runs_to_lf_and_absorbs_bare_cr(self):
        # "//" consumes everything up to (not including) LF; CR is inside the comment.
        toks = lex("a //x\rb\rc")
        kinds = [(t["type"], t["lexeme"]) for t in toks]
        self.assertEqual(
            [("IDENT", "a"), ("COMMENT", "//x\rb\rc"), ("EOF", "")], kinds
        )
        self.assertEqual(1, toks[1]["line"])

    def test_line_comment_ends_before_crlf(self):
        toks = lex("a //x\r\nb")
        self.assertEqual(("COMMENT", "//x\r"), (toks[1]["type"], toks[1]["lexeme"]))
        self.assertEqual((2, 1), (toks[2]["line"], toks[2]["col"]))


class DiagnosticPositionTests(unittest.TestCase):
    def assertDiagnostic(self, source, code, line, column):
        with self.assertRaises(SyntaxError_) as ctx:
            compile(source)
        diag = ctx.exception.diagnostic
        self.assertEqual(code, diag["code"])
        self.assertEqual({"line": line, "column": column}, diag["location"])
        return diag

    def test_lex_error_line_matches_between_lf_and_crlf(self):
        bad = "search synth\nnoise()\n%\nrender(o0)\n"
        lf = self.assertDiagnostic(bad, "L001", 3, 1)
        crlf = self.assertDiagnostic(bad.replace("\n", "\r\n"), "L001", 3, 1)
        self.assertEqual(lf["location"], crlf["location"])

    def test_lex_error_column_matches_on_crlf_line(self):
        # Error after a CRLF-joined prefix: the CR must not shift the column.
        self.assertDiagnostic("noise()\r\n  %", "L001", 2, 3)

    def test_cr_only_is_not_treated_as_a_line_break(self):
        diag = self.assertDiagnostic("noise()\r\n%\r", "L001", 2, 1)
        self.assertEqual(2, diag["location"]["line"])  # trailing CR adds no line

    def test_compile_accepts_crlf_saved_program(self):
        result = compile(PROGRAM.replace("\n", "\r\n"))
        self.assertEqual([], [d for d in result["diagnostics"] if d["severity"] == "error"])


class EscapedLineEndingTests(unittest.TestCase):
    """The lexer does not decode escapes and does not continue lines (parity).

    A backslash escapes exactly one code unit. Before CRLF only the CR is
    escaped, so the LF still terminates a single-line literal; before a bare LF
    the LF is swallowed and the literal stays open. Structured positions (used
    by diagnostics) are recomputed from offsets, so they must stay accurate.
    """

    def test_escaped_lf_in_single_line_string_keeps_structured_positions(self):
        # Escape swallows the LF, so the literal stays open (reference rule:
        # a backslash escapes exactly one code unit) and closes at the next quote.
        toks = lex('x = "a\\\nb"\ny')
        self.assertEqual(("STRING", "a\\\nb"), (toks[2]["type"], toks[2]["lexeme"]))
        self.assertEqual((1, 5), (toks[2].position["line"], toks[2].position["column"]))
        # Structured positions (used by diagnostics) stay accurate: real line 3.
        self.assertEqual(("IDENT", "y"), (toks[3]["type"], toks[3]["lexeme"]))
        self.assertEqual((3, 1), (toks[3].position["line"], toks[3].position["column"]))
        # The legacy fields keep the reference's known drift (it loses one line
        # because the string rule only does col += len). Faithful to JS.
        self.assertEqual((2, 1), (toks[3]["line"], toks[3]["col"]))

    def test_escaped_crlf_in_single_line_string_terminates_it(self):
        # Before CRLF only the CR is escaped, so the LF still ends the literal.
        with self.assertRaises(SyntaxError_) as ctx:
            lex('x = "a\\\r\nb"\r\ny')
        diag = ctx.exception.diagnostic
        self.assertEqual("L002", diag["code"])
        # Error is reported on the string's own line, not a phantom line.
        self.assertEqual({"line": 1, "column": 5}, diag["location"])

    def test_raw_cr_inside_string_does_not_break_line(self):
        toks = lex('x = "a\rb"\ry')
        self.assertEqual(("STRING", "a\rb"), (toks[2]["type"], toks[2]["lexeme"]))
        self.assertEqual((1, 5), (toks[2]["line"], toks[2]["col"]))
        self.assertEqual(("IDENT", "y"), (toks[3]["type"], toks[3]["lexeme"]))
        self.assertEqual((1, 11), (toks[3]["line"], toks[3]["col"]))

    def test_escaped_crlf_in_arrow_body_keeps_following_locations(self):
        for src in ("()=> a\\\nb\nc", "()=> a\\\r\nb\r\nc"):
            toks = [t for t in lex(src) if t["type"] != "EOF"]
            self.assertEqual("FUNC", toks[0]["type"])
            self.assertEqual((1, 1), (toks[0]["line"], toks[0]["col"]))
            # The escape stops the body; the LF is still a real line break.
            self.assertEqual(("IDENT", "b", 2, 1), (toks[1]["type"], toks[1]["lexeme"], toks[1]["line"], toks[1]["col"]))
            self.assertEqual(("IDENT", "c", 3, 1), (toks[2]["type"], toks[2]["lexeme"], toks[2]["line"], toks[2]["col"]))

    def test_crlf_in_triple_quoted_string_keeps_following_locations(self):
        toks = lex('"""x\r\ny"""\r\nb')
        self.assertEqual(("STRING", "x\r\ny"), (toks[0]["type"], toks[0]["lexeme"]))
        self.assertEqual(("IDENT", "b", 3, 1), (toks[1]["type"], toks[1]["lexeme"], toks[1]["line"], toks[1]["col"]))
        self.assertEqual((3, 2), (toks[2]["line"], toks[2]["col"]))


if __name__ == "__main__":
    unittest.main()
