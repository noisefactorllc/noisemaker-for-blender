"""Duplicate / misordered top-level directive diagnostics (Blender 2.x port).

Covers the stage-1 parser's handling of repeated or late top-level directives:
duplicate ``search``, duplicate ``seed`` (and the other header directives,
``gamut``/``migration``/``shaders``), duplicate ``render(...)`` calls, and
directives that appear after chain statements.

Intent of this module is to pin DETERMINISTIC, attributed diagnostics: every
rejected program must raise a stage-1 parser error carrying a ``diagnostic``
dict whose code is one of the documented codes and whose location points at the
offending directive token, not at an arbitrary point in the source.

Stdlib unittest only; no bpy, no pytest, no Blender GUI.
"""

import sys
import unittest
from pathlib import Path

ROOT = Path(__file__).resolve().parents[1]
sys.path.insert(0, str(ROOT / "blender"))

from noisemaker_blender.compiler.compiler import compile_graph  # noqa: E402
from noisemaker_blender.compiler.parser import SyntaxError_, parse_source  # noqa: E402

CHAIN = "perlin(scale: 4)\n  .write(o0)\n"


class DirectiveDiagnosticTests(unittest.TestCase):
    """Shared helpers."""

    def diag(self, source, runner=parse_source):
        try:
            runner(source)
        except SyntaxError_ as exc:
            self.assertIsNotNone(exc.diagnostic, f"no diagnostic attached: {exc}")
            return exc.diagnostic
        self.fail(f"expected a parser diagnostic for: {source!r}")

    def assertDiagnostic(self, diagnostic, code, message_part, line, column):
        self.assertEqual(diagnostic["code"], code)
        self.assertEqual(diagnostic["stage"], "parser")
        self.assertEqual(diagnostic["severity"], "error")
        self.assertIn(message_part, diagnostic["message"])
        self.assertEqual(
            {"line": line, "column": column},
            {k: diagnostic["location"][k] for k in ("line", "column")},
        )


class DuplicateSearchTests(DirectiveDiagnosticTests):
    def test_second_search_is_rejected_with_a_clear_diagnostic(self):
        diagnostic = self.diag("search synth\nsearch synth\n" + CHAIN)
        self.assertDiagnostic(
            diagnostic, "P004", "Only one search directive is allowed per program", 2, 1
        )

    def test_second_search_with_a_different_namespace_is_also_rejected(self):
        diagnostic = self.diag("search synth, filter\nsearch mixer\n" + CHAIN)
        self.assertDiagnostic(
            diagnostic, "P004", "Only one search directive is allowed per program", 2, 1
        )

    def test_search_after_a_chain_statement_reports_position_not_duplication(self):
        # The position guard runs before the duplicate guard, so a late first
        # search is reported as misplaced rather than duplicated.
        diagnostic = self.diag("search synth\n" + CHAIN + "search synth")
        self.assertDiagnostic(
            diagnostic, "P004", "'search' directive must appear before other statements", 4, 1
        )


class DuplicateHeaderDirectiveTests(DirectiveDiagnosticTests):
    def test_second_seed_is_rejected(self):
        diagnostic = self.diag("search synth\nseed 1\nseed 2\n" + CHAIN)
        self.assertDiagnostic(
            diagnostic, "P011", "Only one seed directive is allowed per program", 3, 1
        )

    def test_repeated_identical_seed_is_still_rejected(self):
        diagnostic = self.diag("search synth\nseed 5\nseed 5\n" + CHAIN)
        self.assertDiagnostic(
            diagnostic, "P011", "Only one seed directive is allowed per program", 3, 1
        )

    def test_duplicate_seed_is_detected_across_other_directives(self):
        diagnostic = self.diag("search synth\nseed 1\nshaders 1.0\nseed 2\n" + CHAIN)
        self.assertDiagnostic(
            diagnostic, "P011", "Only one seed directive is allowed per program", 4, 1
        )

    def test_duplicate_seed_on_a_semicolon_separated_line_is_located(self):
        diagnostic = self.diag("search synth\nseed 1; seed 2;\n" + CHAIN)
        self.assertDiagnostic(
            diagnostic, "P011", "Only one seed directive is allowed per program", 2, 9
        )

    def test_duplicate_gamut_migration_and_shaders(self):
        cases = [
            ("gamut p3", "P012", "Only one gamut directive is allowed per program"),
            ("migration 2", "P013", "Only one migration directive is allowed per program"),
            ("shaders 1.0", "P014", "Only one shaders directive is allowed per program"),
        ]
        for directive, code, message in cases:
            with self.subTest(directive=directive):
                source = f"search synth\n{directive}\n{directive}\n{CHAIN}"
                self.assertDiagnostic(self.diag(source), code, message, 3, 1)


class MisorderedDirectiveTests(DirectiveDiagnosticTests):
    def test_header_directives_after_a_chain_statement_are_rejected(self):
        cases = [
            ("seed 1", "P011", "'seed' directive must appear before other statements"),
            ("gamut p3", "P012", "'gamut' directive must appear before other statements"),
            ("migration 2", "P013", "'migration' directive must appear before other statements"),
            ("shaders 1.0", "P014", "'shaders' directive must appear before other statements"),
        ]
        for directive, code, message in cases:
            with self.subTest(directive=directive):
                source = f"search synth\n{CHAIN}{directive}"
                self.assertDiagnostic(self.diag(source), code, message, 4, 1)

    def test_header_directive_before_search_says_it_must_follow_search(self):
        diagnostic = self.diag("seed 1\nsearch synth\n" + CHAIN)
        self.assertDiagnostic(
            diagnostic, "P011", "'seed' directive must follow the search directive", 1, 1
        )


class DuplicateRenderTests(DirectiveDiagnosticTests):
    """``render(...)`` terminates program parsing, so a second render is not
    reached by the duplicate-render guard; it surfaces as the program-loop
    terminator error instead. Pin that so the behavior stays deterministic and
    keeps pointing at the second ``render`` token."""

    def test_second_render_terminates_with_end_of_input_at_the_second_render(self):
        diagnostic = self.diag("search synth\n" + CHAIN + "render(o0)\nrender(o0)\n")
        self.assertDiagnostic(diagnostic, "P001", "Expected end of input", 5, 1)

    def test_second_render_on_the_same_line_is_located(self):
        diagnostic = self.diag("search synth\nrender(o0); render(o1)")
        self.assertDiagnostic(diagnostic, "P001", "Expected end of input", 2, 13)

    def test_statements_after_render_are_rejected_at_the_offending_token(self):
        diagnostic = self.diag("search synth\nrender(o0)\nseed 1")
        self.assertDiagnostic(diagnostic, "P001", "Expected end of input", 3, 1)


class AcceptedProgramTests(DirectiveDiagnosticTests):
    def test_one_of_each_directive_in_order_parses(self):
        ast = parse_source(
            "search synth\nseed 7\ngamut p3\nmigration 2\nshaders 1.0\n"
            + CHAIN
            + "render(o0)\n"
        )
        self.assertEqual(ast["seed"]["value"], 7)
        self.assertEqual(ast["render"], {"type": "OutputRef", "name": "o0"})

    def test_missing_search_is_reported(self):
        diagnostic = self.diag(CHAIN)
        self.assertIn("Missing required 'search' directive", diagnostic["message"])
        self.assertEqual(diagnostic["code"], "P004")

    def test_diagnostics_are_stable_across_repeated_parses(self):
        source = "search synth\nseed 1\nseed 2\n" + CHAIN
        first = self.diag(source)
        second = self.diag(source)
        self.assertEqual(first, second)

    def test_compile_graph_surfaces_the_same_duplicate_seed_diagnostic(self):
        source = "search synth\nseed 1\nseed 2\n" + CHAIN
        self.assertEqual(self.diag(source, compile_graph), self.diag(source))


if __name__ == "__main__":
    unittest.main()
