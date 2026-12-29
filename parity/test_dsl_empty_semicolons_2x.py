#!/usr/bin/env python3
"""Empty programs, semicolon separators and CRLF in the ported 2.x DSL parser.

Reference: noisemaker 2.x ``shaders/src/lang/parser.js`` ``parseProgram``
(see reference/01-dsl-frontend.md sec. 3.1).

Contract exercised here:

* Programs with no directive at all -- ``""``, whitespace only, comment only,
  ``";;;"`` -- are rejected with P004 "Missing required 'search' directive.",
  never accepted and never a bare crash. The guard runs at EOF, so the
  diagnostic sits at end of input.
* The loop skips a SEMICOLON at the top (§3.1 step a), then collects comments
  (step b), then dispatches. Semantics follow from that order: a semicolon-only
  or semicolon-then-comment run drains to EOF and hits the P004 guard, while a
  comment-then-semicolon run has already consumed its comments when it reaches
  the semicolon, falls through to ``parseStatement`` and fails there (P001).
* ``;`` is a statement separator on one line:
  ``search synth; noise().write(o0); render(o0)`` is one plan with
  ``render`` = ``o0``.
* Repeated and trailing semicolons (``;;``) are skipped, and ``search synth;;;``
  alone is a valid program with zero plans.
* CRLF (and bare CR) line endings parse to the same tree as LF.

Complements parity/test_dsl_search_render_directives_2x.py (which covers the
single ``search synth;;;`` line and the missing-search position for the
statement case) by pinning the empty/whitespace/comment-only inputs, mixed
separator spellings and line-ending equivalence.

Stdlib only; no pytest, no Blender imports.
"""

import sys
import unittest
from pathlib import Path


sys.path.insert(0, str(Path(__file__).resolve().parents[1] / "blender"))

from noisemaker_blender.compiler.parser import SyntaxError_, parse_source  # noqa: E402

MISSING_SEARCH = "Missing required 'search' directive."

LF_PROGRAM = "search synth\nnoise().write(o0)\nrender(o0)\n"
SEMI_PROGRAM = "search synth; noise().write(o0); render(o0)"


def without_locs(node):
    """Strip ``loc`` so spellings that differ only in separators compare equal."""
    if isinstance(node, dict):
        return {key: without_locs(value) for key, value in node.items()
                if key != "loc"}
    if isinstance(node, list):
        return [without_locs(item) for item in node]
    return node


def diagnostic_for(source):
    """The P004 diagnostic for a source the parser refuses; a crash propagates."""
    with unittest.TestCase().assertRaises(SyntaxError_) as ctx:
        parse_source(source)
    diagnostic = ctx.exception.diagnostic
    assert diagnostic is not None, "diagnostic must be populated"
    return diagnostic


class EmptyProgramTests(unittest.TestCase):
    """Nothing to parse is a missing search directive, not an empty program."""

    def assert_missing_search(self, source, line=None, column=None):
        diagnostic = diagnostic_for(source)
        self.assertEqual("P004", diagnostic["code"])
        self.assertTrue(
            diagnostic["message"].startswith(MISSING_SEARCH), diagnostic["message"])
        if line is not None:
            self.assertEqual({"line": line, "column": column},
                             diagnostic["location"])

    def assert_expected_identifier(self, source, line, column):
        """A statement-position semicolon is not a comment: parseStatement sees it."""
        diagnostic = diagnostic_for(source)
        self.assertEqual("P001", diagnostic["code"])
        self.assertTrue(
            diagnostic["message"].startswith("Expected identifier"),
            diagnostic["message"])
        self.assertEqual({"line": line, "column": column},
                         diagnostic["location"])

    def test_empty_string(self):
        self.assert_missing_search("", 1, 1)

    def test_whitespace_only(self):
        self.assert_missing_search("   \t\r\n  ", 2, 3)

    def test_line_comment_only(self):
        self.assert_missing_search("// comment only", 1, 16)

    def test_block_comment_only(self):
        self.assert_missing_search("/* block */\n", 2, 1)

    def test_semicolon_only(self):
        self.assert_missing_search(";;;", 1, 4)

    def test_comment_then_semicolon_is_a_statement(self):
        # §3.1: comments are collected before dispatch, so the semicolon that
        # follows them is reached in statement position and parseStatement fails
        # on it -- it is not silently skipped. Observed anchors on the live parser.
        self.assert_expected_identifier("/* block */\n;;\n  \t\n", 2, 1)
        self.assert_expected_identifier("// c\n;;\n", 2, 1)

    def test_semicolons_then_comment_is_missing_search(self):
        # Semicolons are drained first, then the comment, then EOF -> P004.
        self.assert_missing_search(";;\n// only\n", 3, 1)

    def test_semicolon_after_trailing_comment_is_not_skipped(self):
        source = "search synth\nnoise().write(o0) // x\n;\nrender(o0)"
        self.assert_expected_identifier(source, 3, 1)

    def test_semicolons_and_crlf_without_search(self):
        source = chr(9) + chr(10) + ";" + chr(13) + chr(10)  # tab, LF, ';', CRLF
        self.assert_missing_search(source, 3, 1)

    def test_render_before_search_is_missing_search(self):
        # ``render`` terminates the parse loop; the search guard still fires.
        self.assert_missing_search("render(o0);;;", 1, 14)

    def test_search_directive_alone_is_not_an_empty_program(self):
        program = parse_source("search synth")
        self.assertEqual(["synth"], program["namespace"]["searchOrder"])
        self.assertEqual([], program["plans"])
        self.assertIsNone(program["render"])


class SemicolonSeparatorTests(unittest.TestCase):
    """``;`` separates statements that share one source line."""

    def test_whole_program_on_one_line(self):
        program = parse_source(SEMI_PROGRAM)
        self.assertEqual(1, len(program["plans"]))
        self.assertEqual("o0", program["render"]["name"])
        self.assertEqual(
            ["Call", "Write"],
            [node["type"] for node in program["plans"][0]["chain"]])

    def test_one_line_equals_one_statement_per_line(self):
        self.assertEqual(
            without_locs(parse_source(LF_PROGRAM)),
            without_locs(parse_source(SEMI_PROGRAM)))

    def test_repeated_and_trailing_semicolons(self):
        source = "search synth;; noise().write(o0);; render(o0);"
        program = parse_source(source)
        self.assertEqual(1, len(program["plans"]))
        self.assertEqual("o0", program["render"]["name"])
        self.assertEqual(
            without_locs(parse_source(LF_PROGRAM)), without_locs(program))

    def test_header_statement_then_chain(self):
        program = parse_source(
            "search synth; seed 42; noise().write(o0); render(o0)")
        self.assertEqual(1, len(program["plans"]))
        self.assertEqual(42, program["seed"]["value"])
        self.assertEqual("o0", program["render"]["name"])
        self.assertEqual(
            ["namespace", "plans", "render", "seed", "type"],
            sorted(program))
        self.assertEqual(
            without_locs(parse_source(
                "search synth\nseed 42\nnoise().write(o0)\nrender(o0)\n")),
            without_locs(program))

    def test_semicolons_after_search_only(self):
        for source in ("search synth;;;", "search synth;\n;\n;\n", "search synth; ;"):
            program = parse_source(source)
            self.assertEqual([], program["plans"], source)
            self.assertIsNone(program["render"], source)

    def test_leading_semicolons_before_search(self):
        program = parse_source(" \t;;\nsearch synth; noise().write(o0); render(o0)\n")
        self.assertEqual(["synth"], program["namespace"]["searchOrder"])
        self.assertEqual(1, len(program["plans"]))


class LineEndingEquivalenceTests(unittest.TestCase):
    """CRLF is whitespace + LF, so the parsed tree is identical to LF."""

    def test_crlf_matches_lf(self):
        self.assertEqual(
            without_locs(parse_source(LF_PROGRAM)),
            without_locs(parse_source(
                "search synth\r\nnoise().write(o0)\r\nrender(o0)\r\n")))

    def test_crlf_with_semicolons_matches_lf(self):
        self.assertEqual(
            without_locs(parse_source("search synth; noise().write(o0); render(o0);")),
            without_locs(parse_source(
                "search synth\r\nnoise().write(o0);;\r\nrender(o0);\r\n")))

    def test_crlf_does_not_shift_statement_lines(self):
        program = parse_source("search synth\r\nnoise().write(o0)\r\nrender(o0)\r\n")
        self.assertEqual([2, 2], [node["loc"]["line"]
                                  for node in program["plans"][0]["chain"]])
        self.assertEqual({"line": 2, "col": 1},
                         program["plans"][0]["chain"][0]["loc"])


if __name__ == "__main__":
    unittest.main()
