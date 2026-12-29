#!/usr/bin/env python3
"""Effect-call argument contract in the ported 2.x DSL parser.

Reference: noisemaker 2.x ``shaders/src/lang/parser.js`` (rev ebb7d1013c2b),
``parseCall``/``parseKwarg`` -- see reference/01-dsl-frontend.md sec. 4.2.

Contract exercised here:

* Trailing comma in a keyword list (``noise(seed: 1, octaves: 2,)``) parses to
  ``kwargs: {seed: 1, octaves: 2}`` with no positional args.
* Trailing comma in a positional list (``noise(1, 2,)``) parses to ``args: [1, 2]``.
* Duplicate keyword (``noise(seed: 1, seed: 2)``) is not an error: ``kwargs`` is
  a plain object in the reference, so the last write wins (``seed: 2``).
* Block comments are trivia around ``:``, ``,``, values and ``)`` inside a call.
* An unclosed argument list is rejected with P002 ``Expect ')'`` pointing at the
  token that follows (``render`` at line 3 col 1), never a bare crash.

Complements parity/test_dsl_malformed_args_2x.py (leading/doubled commas,
missing keyword values) and parity/test_dsl_inline_block_comments_2x.py
(comments as token separators) without repeating their cases.

Stdlib only; no pytest, no Blender imports, no NM_REFERENCE_ROOT.
"""

import sys
import unittest
from pathlib import Path


sys.path.insert(0, str(Path(__file__).resolve().parents[1] / "blender"))

from noisemaker_blender.compiler import compile  # noqa: E402
from noisemaker_blender.compiler.parser import SyntaxError_, parse_source  # noqa: E402

PRELUDE = "search synth\n"


def first_call(body):
    program = parse_source(PRELUDE + body)
    return program["plans"][0]["chain"][0]


def without_locs(node):
    """Strip ``loc`` so spellings that differ only in comments compare equal."""
    if isinstance(node, dict):
        return {key: without_locs(value) for key, value in node.items()
                if key != "loc"}
    if isinstance(node, list):
        return [without_locs(item) for item in node]
    return node


def kwargs_of(call):
    return {name: node.get("value") for name, node in call.get("kwargs", {}).items()}


def args_of(call):
    return [node.get("value") for node in call.get("args", [])]


def diagnostic_for(body):
    with unittest.TestCase().assertRaises(SyntaxError_) as ctx:
        parse_source(PRELUDE + body)
    return ctx.exception.diagnostic


def plan_diagnostics(body):
    return compile(PRELUDE + body + ".write(o0)\nrender(o0)")


class KeywordTrailingCommaTests(unittest.TestCase):
    """``f(k: v,)`` closes the list exactly like ``f(k: v)``."""

    def test_canonical_keyword_trailing_comma(self):
        call = first_call("noise(seed: 1, octaves: 2,)")
        self.assertEqual({"seed": 1, "octaves": 2}, kwargs_of(call))
        self.assertEqual([], args_of(call))

    def test_trailing_comma_equals_comma_free_ast(self):
        self.assertEqual(first_call("noise(seed: 1, octaves: 2)"),
                         first_call("noise(seed: 1, octaves: 2,)"))

    def test_trailing_comma_after_comment_and_newline(self):
        for spelling in ("noise(seed: 1, /*c*/)",
                         "noise(seed: 1, /*c*/\n)",
                         "noise(seed: 1,\n)",
                         "noise(seed: 1 /*a*/ , /*b*/\n)"):
            with self.subTest(spelling=spelling):
                self.assertEqual({"seed": 1}, kwargs_of(first_call(spelling)))


class PositionalTrailingCommaTests(unittest.TestCase):
    """``f(1, 2,)`` keeps both positionals."""

    def test_canonical_positional_trailing_comma(self):
        call = first_call("noise(1, 2,)")
        self.assertEqual([1, 2], args_of(call))
        self.assertNotIn("kwargs", call)

    def test_trailing_comma_equals_comma_free_ast(self):
        self.assertEqual(first_call("noise(1, 2)"), first_call("noise(1, 2,)"))

    def test_single_positional_trailing_comma(self):
        self.assertEqual([1], args_of(first_call("noise(1,)")))

    def test_trailing_comma_inside_nested_arguments(self):
        call = first_call("noise(vec3(1, 2,),)")
        self.assertEqual("vec3", call["args"][0]["name"])
        self.assertEqual(2, len(call["args"][0]["args"]))

    def test_array_literal_argument_with_trailing_comma(self):
        call = first_call("noise([1, 2,],)")
        self.assertEqual(2, len(call["args"][0]["elements"]))


class DuplicateKeywordTests(unittest.TestCase):
    """kwargs is a plain object in the reference: last write wins, silently."""

    def test_canonical_duplicate_keyword_last_wins(self):
        call = first_call("noise(seed: 1, seed: 2)")
        self.assertEqual({"seed": 2}, kwargs_of(call))
        self.assertEqual([], args_of(call))

    def test_three_duplicates_keep_the_last(self):
        self.assertEqual({"seed": 3}, kwargs_of(
            first_call("noise(seed: 1, seed: 2, seed: 3)")))

    def test_duplicate_keeps_first_insertion_order(self):
        # Object overwrite keeps the original key position: a, then b.
        call = first_call("noise(a: 1, b: 2, a: 3)")
        self.assertEqual(["a", "b"], list(call["kwargs"]))
        self.assertEqual({"a": 3, "b": 2}, kwargs_of(call))

    def test_duplicate_with_comments_and_trailing_comma(self):
        for spelling in ("noise(seed: 1, seed: 2,)",
                         "noise(seed /*a*/: 1, seed/*b*/: 2)",
                         "noise(seed: 1, seed: /*c*/ 2 /*d*/,)"):
            with self.subTest(spelling=spelling):
                self.assertEqual({"seed": 2}, kwargs_of(first_call(spelling)))

    def test_surviving_value_carries_its_own_location(self):
        call = first_call("noise(seed: 1, seed: 2)")
        self.assertEqual({"line": 2, "col": 22}, call["kwargs"]["seed"]["loc"])

    def test_duplicate_lowers_to_last_value_without_diagnostics(self):
        result = plan_diagnostics("noise(seed: 1, seed: 2,)")
        self.assertEqual(2, result["plans"][0]["chain"][0]["args"]["seed"])
        self.assertEqual([], result.get("diagnostics", []))


class InlineCommentTests(unittest.TestCase):
    """Comments are trivia at every call-argument punctuation point."""

    CANONICAL = "noise(seed /*a*/ : /*b*/ 1 /*c*/, /*d*/ octaves: 2 /*e*/)"

    def test_canonical_inline_comments_parse(self):
        call = first_call(self.CANONICAL)
        self.assertEqual({"seed": 1, "octaves": 2}, kwargs_of(call))
        self.assertEqual([], args_of(call))

    def test_inline_comments_equal_comma_plain_ast(self):
        self.assertEqual(without_locs(first_call("noise(seed: 1, octaves: 2)")),
                         without_locs(first_call(self.CANONICAL)))

    def test_inline_comments_before_closing_paren(self):
        self.assertEqual({"seed": 2},
                         kwargs_of(first_call("noise(seed /*a*/: 1, seed: 2, /*x*/ )")))
        self.assertEqual({"seed": 1, "octaves": 2},
                         kwargs_of(first_call("noise(seed: 1 /*c*/, /*d*/ octaves: 2 /*e*/,)")))

    def test_inline_comments_in_positional_arguments(self):
        call = first_call("noise(/*a*/1/*b*/,/*c*/2/*d*/,/*e*/)")
        self.assertEqual([1, 2], args_of(call))

    def test_inline_comments_lower_to_the_plain_plan(self):
        plain = compile(PRELUDE + "noise(seed: 1, octaves: 2).write(o0)\nrender(o0)")
        spaced = compile(PRELUDE + self.CANONICAL + ".write(o0)\nrender(o0)")
        self.assertEqual([], spaced.get("diagnostics", []))
        self.assertEqual(without_locs(plain["plans"]), without_locs(spaced["plans"]))


class UnclosedArgumentListTests(unittest.TestCase):
    """An unclosed list is P002 at the offending token, not a crash."""

    def test_canonical_unclosed_call_blames_next_statement(self):
        diag = diagnostic_for("noise(seed: 1\nrender(o0)")
        self.assertEqual("P002", diag["code"])
        self.assertEqual(("parser", "error"), (diag["stage"], diag["severity"]))
        self.assertEqual({"line": 3, "column": 1}, diag["location"])
        self.assertEqual("Expect ')' at line 3 col 1", diag["message"])
        # Span covers the 'render' token: source offset 3 * 'render'.
        self.assertEqual({"start": 27, "end": 33}, diag["span"])

    def test_unclosed_positional_call(self):
        diag = diagnostic_for("noise(1, 2\nrender(o0)")
        self.assertEqual(("P002", {"line": 3, "column": 1}),
                         (diag["code"], diag["location"]))

    def test_unclosed_call_with_comment_and_blank_line(self):
        diag = diagnostic_for("noise(seed: 1 /*c*/\n\nrender(o0)")
        self.assertEqual("Expect ')' at line 4 col 1", diag["message"])

    def test_unclosed_call_at_end_of_file(self):
        diag = diagnostic_for("noise(seed: 1")
        self.assertEqual(("P002", "Expect ')' at line 2 col 14"),
                         (diag["code"], diag["message"]))

    def test_unclosed_nested_call(self):
        diag = diagnostic_for("noise(vec3(1, 2,)")
        self.assertEqual(("P002", {"line": 2, "column": 18}),
                         (diag["code"], diag["location"]))

    def test_compile_raises_the_same_p002(self):
        with self.assertRaises(SyntaxError_) as ctx:
            compile(PRELUDE + "noise(seed: 1\nrender(o0)")
        self.assertEqual(("P002", {"line": 3, "column": 1}),
                         (ctx.exception.diagnostic["code"],
                          ctx.exception.diagnostic["location"]))

    def test_diagnostic_is_stable_across_runs(self):
        self.assertEqual(diagnostic_for("noise(seed: 1\nrender(o0)"),
                         diagnostic_for("noise(seed: 1\nrender(o0)"))


if __name__ == "__main__":
    unittest.main()
