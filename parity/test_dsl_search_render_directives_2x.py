#!/usr/bin/env python3
"""``search`` / ``render`` directive parity for the ported 2.x DSL parser.

Canonical contract (noisemaker 2.x ``shaders/src/lang/parser.js``
``parseSearchDirective`` / ``parseRenderDirective`` / ``parseProgram``, mirrored
by ``reference/01-dsl-frontend.md`` sec. 3.1/3.2 and
``blender/noisemaker_blender/compiler/parser.py``):

* ``search a, b, c`` keeps the namespaces in source order in
  ``namespace.searchOrder`` (and in ``imports``), with the first namespace as
  the default.  Trailing semicolons are consumed.
* A second ``search`` directive raises P004 "Only one search directive is
  allowed per program"; a ``search`` after any statement raises P004 "'search'
  directive must appear before other statements".
* ``search`` with no namespace, a trailing comma, or an unknown namespace
  raises P004.  A trailing comma never lets the next *line* supply the
  namespace: ``search synth,\\nnoise().write(o0)`` fails on ``noise`` as an
  invalid namespace instead of silently binding it.
* ``render(o7)`` yields an ``OutputRef`` named ``o7``.  ``render(foo)`` and
  ``render()`` raise P005 "Expected output reference in render()";
  ``render(o0, o1)`` raises P002 "Expect ')'".

Stdlib ``unittest`` only -- no Blender, no pytest, no reference checkout.
"""
import os
import sys
import unittest

ROOT = os.path.dirname(os.path.dirname(os.path.abspath(__file__)))
sys.path.insert(0, os.path.join(ROOT, "blender"))

from noisemaker_blender.compiler.parser import SyntaxError_ as ParseError  # noqa: E402
from noisemaker_blender.compiler.parser import parse_source               # noqa: E402


def diagnostic_for(source):
    """Return the parser diagnostic for ``source``; a crash propagates."""
    case = unittest.TestCase()
    with case.assertRaises(ParseError) as ctx:
        parse_source(source)
    diag = ctx.exception.diagnostic
    case.assertIsNotNone(diag, "diagnostic must be populated")
    case.assertEqual(("parser", "error"), (diag["stage"], diag["severity"]))
    return diag


class SearchOrderTests(unittest.TestCase):
    """Namespace order is data, not just an accepted spelling."""

    def test_multi_namespace_order_preserved(self):
        program = parse_source(
            "search synth, filter, mixer\nnoise().write(o0)\n")
        namespace = program["namespace"]
        self.assertEqual(["synth", "filter", "mixer"], namespace["searchOrder"])
        self.assertEqual(
            ["synth", "filter", "mixer"],
            [entry["name"] for entry in namespace["imports"]])
        self.assertEqual("synth", namespace["default"]["name"])
        self.assertEqual(1, len(program["plans"]))

    def test_order_follows_spelling_not_sorted(self):
        program = parse_source("search mixer, synth\nnoise().write(o0)\n")
        self.assertEqual(["mixer", "synth"], program["namespace"]["searchOrder"])
        self.assertEqual("mixer", program["namespace"]["default"]["name"])

    def test_spaces_optional_between_namespaces(self):
        program = parse_source("search synth,filter,mixer\nnoise().write(o0)\n")
        self.assertEqual(["synth", "filter", "mixer"], program["namespace"]["searchOrder"])

    def test_trailing_semicolons_consumed(self):
        program = parse_source("search synth;;;\nnoise().write(o0)\n")
        self.assertEqual(["synth"], program["namespace"]["searchOrder"])
        self.assertEqual(1, len(program["plans"]))

    def test_search_alone_is_complete_program(self):
        program = parse_source("search synth\n")
        self.assertEqual(["synth"], program["namespace"]["searchOrder"])
        self.assertIsNone(program["render"])


class DuplicateSearchTests(unittest.TestCase):
    """A program has exactly one search directive."""

    def assert_duplicate(self, source, line, column):
        diag = diagnostic_for(source)
        self.assertEqual("P004", diag["code"])
        self.assertEqual({"line": line, "column": column}, diag["location"])
        self.assertEqual(
            "Only one search directive is allowed per program at line %d col %d"
            % (line, column), diag["message"])

    def test_second_search_raises_p004(self):
        self.assert_duplicate(
            "search synth\nsearch filter\nnoise().write(o0)\n", 2, 1)

    def test_second_search_same_namespace_raises_p004(self):
        self.assert_duplicate("search synth\nsearch synth\n", 2, 1)


class SearchOrderGuardTests(unittest.TestCase):
    """search must be the first statement of the program."""

    def assert_late_search(self, source, line, column):
        diag = diagnostic_for(source)
        self.assertEqual("P004", diag["code"])
        self.assertEqual({"line": line, "column": column}, diag["location"])
        self.assertEqual(
            "'search' directive must appear before other statements "
            "at line %d col %d" % (line, column), diag["message"])

    def test_search_after_chain_raises_p004(self):
        self.assert_late_search(
            "search synth\nnoise().write(o0)\nsearch filter\n", 3, 1)

    def test_search_after_let_raises_p004(self):
        self.assert_late_search("let x = 1\nsearch synth\n", 2, 1)

    def test_search_after_part_raises_p004(self):
        self.assert_late_search("part foo { }\nsearch synth\n", 2, 1)

    def test_search_inside_block_is_rejected(self):
        diag = diagnostic_for("search synth\nif (1) {\n search filter\n}\n")
        self.assertEqual("P004", diag["code"])
        self.assertEqual({"line": 3, "column": 2}, diag["location"])
        self.assertEqual(
            "'search' directive is only allowed at the start of the program "
            "at line 3 col 2", diag["message"])


class MalformedSearchTests(unittest.TestCase):
    """Empty, comma-only and unknown namespace lists are P004."""

    def test_bare_search_at_eof(self):
        diag = diagnostic_for("search")
        self.assertEqual("P004", diag["code"])
        self.assertEqual({"line": 1, "column": 7}, diag["location"])
        self.assertEqual(
            "Expected namespace identifier after search at line 1 col 7",
            diag["message"])

    def test_trailing_comma_at_eof(self):
        diag = diagnostic_for("search synth,")
        self.assertEqual("P004", diag["code"])
        self.assertEqual({"line": 1, "column": 14}, diag["location"])
        self.assertEqual(
            "Expected namespace identifier after comma at line 1 col 14",
            diag["message"])

    def test_trailing_comma_does_not_borrow_next_line(self):
        # `noise` is a chain call on the following line, never a namespace.
        diag = diagnostic_for("search synth,\nnoise().write(o0)\n")
        self.assertEqual("P004", diag["code"])
        self.assertEqual({"line": 2, "column": 1}, diag["location"])
        self.assertTrue(
            diag["message"].startswith("Invalid namespace 'noise' at line 2 col 1."),
            diag["message"])
        self.assertIn("Valid namespaces: ", diag["message"])

    def test_unknown_namespace(self):
        diag = diagnostic_for("search nope\n")
        self.assertEqual("P004", diag["code"])
        self.assertEqual({"line": 1, "column": 8}, diag["location"])
        self.assertTrue(
            diag["message"].startswith("Invalid namespace 'nope' at line 1 col 8."),
            diag["message"])

    def test_namespace_ids_are_case_sensitive(self):
        diag = diagnostic_for("search SYNTH\n")
        self.assertEqual("P004", diag["code"])
        self.assertEqual({"line": 1, "column": 8}, diag["location"])
        self.assertTrue(diag["message"].startswith("Invalid namespace 'SYNTH'"))

    def test_missing_search_reports_at_end_of_input(self):
        diag = diagnostic_for("noise().write(o0)\n")
        self.assertEqual("P004", diag["code"])
        self.assertEqual({"line": 2, "column": 1}, diag["location"])
        self.assertTrue(
            diag["message"].startswith("Missing required 'search' directive."),
            diag["message"])


class RenderDirectiveTests(unittest.TestCase):
    """render takes exactly one output reference."""

    def test_render_o7_is_accepted(self):
        program = parse_source("search synth\nrender(o7)\n")
        self.assertEqual({"type": "OutputRef", "name": "o7"}, program["render"])

    def test_render_o7_after_chain_is_accepted(self):
        program = parse_source(
            "search synth\nnoise().write(o7)\nrender(o7)\n")
        self.assertEqual({"type": "OutputRef", "name": "o7"}, program["render"])
        self.assertEqual(1, len(program["plans"]))

    def assert_expected_output_ref(self, source):
        diag = diagnostic_for(source)
        self.assertEqual("P005", diag["code"])
        self.assertEqual({"line": 2, "column": 8}, diag["location"])
        # This message carries no location suffix; the location rides the
        # diagnostic's own "location" field (as pinned in test_compiler.py).
        self.assertEqual("Expected output reference in render()", diag["message"])

    def test_render_of_identifier_is_rejected(self):
        self.assert_expected_output_ref("search synth\nrender(foo)\n")

    def test_render_with_no_argument_is_rejected(self):
        self.assert_expected_output_ref("search synth\nrender()\n")

    def test_render_with_two_arguments_is_rejected(self):
        diag = diagnostic_for("search synth\nrender(o0, o1)\n")
        self.assertEqual("P002", diag["code"])
        self.assertEqual({"line": 2, "column": 10}, diag["location"])
        self.assertEqual("Expect ')' at line 2 col 10", diag["message"])

    def test_second_render_is_not_silently_ignored(self):
        diag = diagnostic_for("search synth\nrender(o0)\nrender(o1)\n")
        self.assertEqual("P001", diag["code"])
        self.assertEqual({"line": 3, "column": 1}, diag["location"])
        self.assertEqual("Expected end of input at line 3 col 1", diag["message"])


if __name__ == "__main__":
    unittest.main()
