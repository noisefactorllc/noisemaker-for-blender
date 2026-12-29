#!/usr/bin/env python3
"""Parity tests: the ``migration`` header directive (P013) in the 2.x DSL.

Canonical Noisemaker 2.x (``shaders/src/lang/parser.js``) contract:

* ``migration <revision>`` is a header directive only when ``migration`` is not
  followed -- comments skipped -- by ``(`` or ``.``; ``migration()`` and
  ``migration.foo`` stay ordinary chain expressions.
* Revisions are whole integers 1..4294967295, trailing semicolons allowed and
  comments allowed between the keyword and the revision.
* Guard order is duplicate -> after body statements -> before ``search`` ->
  invalid revision, each raising P013.

Stdlib ``unittest`` only -- no Blender, no pytest, no reference checkout.
"""
import sys
import unittest
from pathlib import Path

sys.path.insert(0, str(Path(__file__).resolve().parents[1] / "blender"))

from noisemaker_blender.compiler.parser import SyntaxError_ as ParseError  # noqa: E402
from noisemaker_blender.compiler.parser import parse_source  # noqa: E402

DUP = "Only one migration directive is allowed per program"
LATE = "'migration' directive must appear before other statements"
BEFORE = "'migration' directive must follow the search directive"
BAD = "The migration revision must be a whole number from 1 to 4294967295"


def diag(source):
    case = unittest.TestCase()
    with case.assertRaises(ParseError) as ctx:
        parse_source(source)
    out = ctx.exception.diagnostic
    case.assertIsNotNone(out, "diagnostic must be populated")
    return out


class MigrationDirectiveTest(unittest.TestCase):
    def assertDiag(self, source, text, line, col):
        out = diag(source)
        self.assertEqual(("P013", "parser", "error"),
                         (out["code"], out["stage"], out["severity"]))
        self.assertEqual("%s at line %d col %d" % (text, line, col), out["message"])
        self.assertEqual((line, col),
                         (out["location"]["line"], out["location"]["column"]))

    def revision(self, source):
        return parse_source(source)["migration"]["value"]

    def test_loc_and_shape(self):
        self.assertEqual(
            {"value": 42, "loc": {"line": 2, "col": 1}},
            parse_source("search synth\nmigration 42\n")["migration"])

    # ---- accepted revisions ----
    def test_bounds_and_interior_values(self):
        for text, expected in (("1", 1), ("42", 42), ("4294967295", 4294967295)):
            with self.subTest(text=text):
                self.assertEqual(expected,
                                 self.revision("search synth\nmigration %s\n" % text))

    def test_leading_zeros_normalized(self):
        self.assertEqual(7, self.revision("search synth\nmigration 007\n"))

    def test_trailing_semicolons_consumed(self):
        self.assertEqual(1, self.revision("search synth\nmigration 1;;;\n"))
        self.assertEqual(1, len(parse_source("search synth\nmigration 1;;\n"
                                             "noise().write(o0)\n")["plans"]))

    def test_comments_between_keyword_and_revision(self):
        self.assertEqual(42, self.revision("search synth\nmigration /*c*/ 42\n"))
        self.assertEqual(42, self.revision("search synth\nmigration //c\n42\n"))

    def test_absent_directive_leaves_no_key(self):
        self.assertNotIn("migration", parse_source("search synth\n"))

    # ---- strict guard order ----
    def test_duplicate_wins_over_invalid_revision(self):
        self.assertDiag("search synth\nmigration 1\nmigration 0\n", DUP, 3, 1)

    def test_body_statement_wins_over_before_search(self):
        self.assertDiag("search synth\nfill(1)\nmigration 1\n", LATE, 3, 1)

    def test_must_follow_search(self):
        self.assertDiag("migration 1\nsearch synth\n", BEFORE, 1, 1)

    def test_duplicate_wins_over_body_statement(self):
        self.assertDiag("search synth\nmigration 1\nfill(1)\nmigration 2\n",
                        DUP, 4, 1)

    # ---- invalid revisions ----
    def test_invalid_revisions(self):
        for text in ("0", "-1", "4294967296", "1.5", "foo"):
            with self.subTest(text=text):
                self.assertDiag("search synth\nmigration %s\n" % text, BAD, 2, 11)

    def test_missing_revision_points_past_end(self):
        self.assertDiag("search synth\nmigration\n", BAD, 3, 1)

    # ---- not a directive when called or dereferenced ----
    def test_call_form_is_a_chain_not_a_directive(self):
        program = parse_source("search synth\nmigration()\n")
        self.assertNotIn("migration", program)

    def test_dot_form_is_not_a_directive(self):
        out = diag("search synth\nmigration.foo\n")
        self.assertEqual("P001", out["code"])
        self.assertNotIn("migration", out["message"])

    def test_comment_before_call_or_dot_keeps_expression_form(self):
        for source in ("search synth\nmigration /*c*/ ()\n",
                       "search synth\nmigration /*c*/ .foo\n"):
            with self.subTest(source=source):
                self.assertEqual("P001", diag(source)["code"])


if __name__ == "__main__":
    unittest.main()
