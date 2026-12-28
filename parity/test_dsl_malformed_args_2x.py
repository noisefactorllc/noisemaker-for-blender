#!/usr/bin/env python3
"""Malformed argument lists in the ported DSM parser (Blender 2.x).

Reference semantics (reference/01-dsl-frontend.md sec. 4.2/4.4, noisemaker 2.x
parser.js parseCall/parseKwarg):

* A keyword with no value (``noise(scale:)``) fails in ``parseKwarg`` with
  P001 "Expected expression after '=' ..." -- the reference really does say
  ``'='`` when the token was ``':'``.
* A leading or doubled comma (``noise(,)``, ``noise(1,,2)``) reaches
  ``parseArg`` on a COMMA token, which is not an expression start -> P001
  "Unexpected token COMMA ...".
* A trailing comma before ``)`` is accepted: after consuming COMMA the parser
  breaks out when it sees RPAREN, so the call ends exactly as the
  comma-free spelling does.

Diagnostics must be raised as the parser's own SyntaxError and never as an
IndexError/AttributeError, so no assertion here catches a bare crash.

Stdlib only; no pytest and no Blender imports.
"""

import sys
import unittest
from pathlib import Path


sys.path.insert(0, str(Path(__file__).resolve().parents[1] / "blender"))

from noisemaker_blender.compiler import compile  # noqa: E402
from noisemaker_blender.compiler.parser import SyntaxError_, parse_source  # noqa: E402

PRELUDE = "search synth\n"


def first_call(body):
    """Parse ``body`` as a program statement and return its first Call node."""
    program = parse_source(PRELUDE + body)
    return program["plans"][0]["chain"][0]


def diagnostic_for(body, prelude=PRELUDE):
    """Return the parser diagnostic raised for ``body`` (fails on a crash)."""
    with unittest.TestCase().assertRaises(SyntaxError_) as ctx:
        parse_source(prelude + body)
    return ctx.exception.diagnostic


class MissingKeywordValueTests(unittest.TestCase):
    """``key:`` with no value is a parse error, not a silent default."""

    def assert_missing_value(self, body, line, column):
        diag = diagnostic_for(body)
        self.assertEqual("P001", diag["code"])
        self.assertEqual(("parser", "error"), (diag["stage"], diag["severity"]))
        self.assertEqual({"line": line, "column": column}, diag["location"])
        self.assertEqual(
            "Expected expression after '=' at line %d col %d" % (line, column),
            diag["message"])
        return diag

    def test_value_missing_before_closing_paren(self):
        diag = self.assert_missing_value("noise(scale:)", 2, 13)
        # The location points at the token that should have started the value.
        self.assertEqual({"start": 25, "end": 26}, diag["span"])

    def test_value_missing_before_comma(self):
        self.assert_missing_value("noise(scale:, octaves: 2)", 2, 13)

    def test_value_missing_on_last_keyword(self):
        self.assert_missing_value("noise(scale: 1, octaves:)", 2, 25)

    def test_value_missing_at_end_of_file(self):
        self.assert_missing_value("noise(scale:", 2, 13)

    def test_value_missing_inside_assignment(self):
        self.assert_missing_value("let x = noise(scale:)", 2, 21)

    def test_value_missing_inside_nested_call(self):
        # The inner ')' at column 28 is what should have started the value.
        self.assert_missing_value("noise(scale: noise(octaves:))", 2, 28)

    def test_diagnostic_is_stable_across_runs(self):
        for body in ("noise(scale:)", "noise(scale:, octaves: 2)", "noise(scale:"):
            with self.subTest(body=body):
                self.assertEqual(diagnostic_for(body), diagnostic_for(body))


class EmptyAndDoubleCommaTests(unittest.TestCase):
    """Leading, doubled and stray commas are parse errors."""

    def assert_unexpected_comma(self, body, column):
        diag = diagnostic_for(body)
        self.assertEqual("P001", diag["code"])
        self.assertEqual(("parser", "error"), (diag["stage"], diag["severity"]))
        self.assertEqual({"line": 2, "column": column}, diag["location"])
        self.assertEqual(
            "Unexpected token COMMA at line 2 col %d" % column, diag["message"])
        return diag

    def test_lone_comma_in_empty_call(self):
        self.assert_unexpected_comma("noise(,)", 7)

    def test_leading_comma_before_argument(self):
        self.assert_unexpected_comma("noise(,1)", 7)

    def test_leading_comma_before_keyword(self):
        self.assert_unexpected_comma("noise(,scale: 1)", 7)

    def test_doubled_comma_between_positionals(self):
        self.assert_unexpected_comma("noise(1,,2)", 9)

    def test_doubled_comma_between_keywords(self):
        self.assert_unexpected_comma("noise(scale: 1,, octaves: 2)", 16)

    def test_doubled_comma_before_close(self):
        self.assert_unexpected_comma("noise(1,,)", 9)

    def test_bare_colon_is_not_a_keyword(self):
        diag = diagnostic_for("noise(:)")
        self.assertEqual("P001", diag["code"])
        self.assertEqual("Unexpected token COLON at line 2 col 7", diag["message"])

    def test_trailing_comma_without_close_does_not_crash(self):
        # EOF instead of ')': still a parser diagnostic, never an exception leak.
        diag = diagnostic_for("noise(1,")
        self.assertEqual("P001", diag["code"])
        self.assertEqual("Unexpected token EOF at line 2 col 9", diag["message"])

    def test_unclosed_call_reports_p002(self):
        diag = diagnostic_for("noise(scale: 1")
        self.assertEqual("P002", diag["code"])
        self.assertEqual("Expect ')' at line 2 col 15", diag["message"])

    def test_diagnostic_is_stable_across_runs(self):
        for body in ("noise(,)", "noise(1,,2)", "noise(1,", "noise(scale: 1"):
            with self.subTest(body=body):
                self.assertEqual(diagnostic_for(body), diagnostic_for(body))


class TrailingCommaTests(unittest.TestCase):
    """A trailing comma before ')' parses exactly like the comma-free form."""

    def assert_same_call(self, with_comma, without_comma):
        self.assertEqual(first_call(without_comma), first_call(with_comma))
        return first_call(with_comma)

    def test_trailing_comma_after_positional(self):
        call = self.assert_same_call("noise(1,)", "noise(1)")
        self.assertEqual([1], [arg["value"] for arg in call["args"]])
        self.assertNotIn("kwargs", call)

    def test_trailing_comma_after_positionals(self):
        call = self.assert_same_call("noise(1, 2,)", "noise(1, 2)")
        self.assertEqual([1, 2], [arg["value"] for arg in call["args"]])

    def test_trailing_comma_after_keyword(self):
        call = self.assert_same_call("noise(scale: 1,)", "noise(scale: 1)")
        self.assertEqual(["scale"], sorted(call["kwargs"]))
        self.assertEqual([], call["args"])

    def test_trailing_comma_after_keywords(self):
        call = self.assert_same_call(
            "noise(scale: 1, octaves: 2,)", "noise(scale: 1, octaves: 2)")
        self.assertEqual(["octaves", "scale"], sorted(call["kwargs"]))

    def test_trailing_comma_with_spaces_before_close(self):
        self.assert_same_call("noise(scale: 1, )", "noise(scale: 1)")

    def test_trailing_comma_in_nested_call(self):
        self.assert_same_call(
            "noise(scale: noise(octaves: 2,),)", "noise(scale: noise(octaves: 2))")

    def test_trailing_comma_survives_compile(self):
        """The trailing-comma spelling lowers to the same plan as the comma-free one."""
        for body in ("noise(1,)", "noise(1, 2,)", "noise(scale: 1,)",
                     "noise(scale: 1, octaves: 2,)"):
            with self.subTest(body=body):
                source = PRELUDE + body + ".write(o0)\nrender(o0)"
                plain = compile(PRELUDE + body.replace(",)", ")")
                                  + ".write(o0)\nrender(o0)")
                result = compile(source)
                self.assertEqual(plain["plans"], result["plans"])
                self.assertEqual([d["code"] for d in plain.get("diagnostics", [])],
                                 [d["code"] for d in result.get("diagnostics", [])])


class MalformedArgumentsFailBeforeTypedExpansionTests(unittest.TestCase):
    """The same malformations are parse errors through the compile entry point."""

    def test_compile_reports_p001_for_each_malformed_form(self):
        for body in ("noise(scale:)", "noise(scale:, octaves: 2)", "noise(,)",
                     "noise(1,,2)"):
            with self.subTest(body=body):
                with self.assertRaises(SyntaxError_) as ctx:
                    compile(PRELUDE + body + ".write(o0)\nrender(o0)")
                self.assertEqual("P001", ctx.exception.diagnostic["code"])
                self.assertEqual("parser", ctx.exception.diagnostic["stage"])


if __name__ == "__main__":
    unittest.main()
