"""Search-directive ordering and ``render(...)`` argument edge cases (Blender 2.x port).

Pins the stage-1 parser behavior for the two program-header productions:

    SearchDirective ::= 'search' Ident (',' Ident)*
    RenderDirective ::= 'render' '(' OutputRef ')'

Covered here:

* a multi-namespace ``search`` keeps every namespace, in source order, both in
  ``namespace.searchOrder`` and in ``namespace.imports`` (first one is default);
* a second ``search`` is rejected as ``P004`` "Only one search directive ...";
* a ``search`` that appears after a chain statement is rejected as ``P004``
  "must appear before other statements", pointing at the late ``search`` token;
* a trailing comma or an empty namespace list yields the ``P004``
  invalid-namespace diagnostic (the parser consumes the following token as the
  namespace candidate, so the diagnostic lands where the reference puts it);
* ``render(o7)`` is accepted and produces ``{"type": "OutputRef", "name": "o7"}``;
  a non-output argument or no argument is ``P005`` "Expected output reference in
  render()"; a second argument (or a missing ``)``) is ``P002`` "Expect ')'".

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


class ParserCase(unittest.TestCase):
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


class MultiNamespaceSearchTests(ParserCase):
    def test_all_namespaces_are_preserved_in_source_order(self):
        ast = parse_source("search synth, filter, mixer\n" + CHAIN)
        self.assertEqual(ast["namespace"]["searchOrder"], ["synth", "filter", "mixer"])
        self.assertEqual(
            [entry["name"] for entry in ast["namespace"]["imports"]],
            ["synth", "filter", "mixer"],
        )
        self.assertEqual(ast["namespace"]["default"]["name"], "synth")

    def test_order_is_not_sorted_and_survives_a_render_directive(self):
        ast = parse_source("search mixer, synth, filter\n" + CHAIN + "render(o0)\n")
        self.assertEqual(ast["namespace"]["searchOrder"], ["mixer", "synth", "filter"])
        self.assertEqual(
            [entry["name"] for entry in ast["namespace"]["imports"]],
            ["mixer", "synth", "filter"],
        )
        self.assertEqual(ast["namespace"]["default"]["name"], "mixer")
        self.assertEqual(ast["render"], {"type": "OutputRef", "name": "o0"})

    def test_two_namespaces_parse(self):
        ast = parse_source("search synth, filter\n" + CHAIN)
        self.assertEqual(ast["namespace"]["searchOrder"], ["synth", "filter"])
        self.assertEqual(len(ast["plans"]), 1)


class DuplicateSearchTests(ParserCase):
    def test_search_then_search_with_another_namespace_is_p004(self):
        diagnostic = self.diag("search synth\nsearch filter\n" + CHAIN)
        self.assertDiagnostic(
            diagnostic, "P004", "Only one search directive is allowed per program", 2, 1
        )

    def test_duplicate_is_reported_before_any_statement_check(self):
        # No chain statement intervenes, so the duplicate guard (not the
        # position guard) must own this diagnostic.
        diagnostic = self.diag("search synth, mixer\nsearch filter")
        self.assertDiagnostic(
            diagnostic, "P004", "Only one search directive is allowed per program", 2, 1
        )

    def test_compile_graph_surfaces_the_same_duplicate_diagnostic(self):
        source = "search synth\nsearch filter\n" + CHAIN
        self.assertEqual(self.diag(source, compile_graph), self.diag(source))


class MisorderedSearchTests(ParserCase):
    def test_search_after_a_chain_statement_is_rejected_at_the_search_token(self):
        diagnostic = self.diag("search synth\n" + CHAIN + "search filter\n")
        self.assertDiagnostic(
            diagnostic, "P004", "'search' directive must appear before other statements", 4, 1
        )

    def test_search_after_a_let_statement_is_rejected(self):
        diagnostic = self.diag("search synth\nlet a = 1\nsearch filter\n")
        self.assertDiagnostic(
            diagnostic, "P004", "'search' directive must appear before other statements", 3, 1
        )


class EmptyOrTrailingCommaSearchTests(ParserCase):
    def test_trailing_comma_takes_the_next_token_as_a_namespace_candidate(self):
        # After the comma the parser peeks the next token; the chain head
        # 'perlin' is therefore the reported candidate, not the comma itself.
        diagnostic = self.diag("search synth,\n" + CHAIN)
        self.assertDiagnostic(diagnostic, "P004", "Invalid namespace 'perlin'", 2, 1)

    def test_search_starting_with_a_comma_reports_the_missing_identifier(self):
        diagnostic = self.diag("search , synth\n" + CHAIN)
        self.assertDiagnostic(
            diagnostic, "P004", "Expected namespace identifier after search", 1, 8
        )

    def test_search_with_no_namespace_is_invalid(self):
        diagnostic = self.diag("search\n" + CHAIN)
        self.assertDiagnostic(diagnostic, "P004", "Invalid namespace 'perlin'", 2, 1)

    def test_unknown_namespace_is_invalid(self):
        diagnostic = self.diag("search bogus\n" + CHAIN)
        self.assertDiagnostic(diagnostic, "P004", "Invalid namespace 'bogus'", 1, 8)


class RenderArgumentTests(ParserCase):
    def test_high_output_index_is_accepted(self):
        ast = parse_source("search synth\n" + CHAIN + "render(o7)\n")
        self.assertEqual(ast["render"], {"type": "OutputRef", "name": "o7"})

    def test_plain_identifier_argument_is_p005(self):
        diagnostic = self.diag("search synth\nrender(foo)\n")
        self.assertDiagnostic(
            diagnostic, "P005", "Expected output reference in render()", 2, 8
        )

    def test_empty_argument_list_is_p005(self):
        diagnostic = self.diag("search synth\nrender()\n")
        self.assertDiagnostic(
            diagnostic, "P005", "Expected output reference in render()", 2, 8
        )

    def test_second_argument_is_a_closing_paren_diagnostic(self):
        diagnostic = self.diag("search synth\nrender(o0, o1)\n")
        self.assertDiagnostic(diagnostic, "P002", "Expect ')'", 2, 10)

    def test_missing_closing_paren_is_a_closing_paren_diagnostic(self):
        diagnostic = self.diag("search synth\nrender(o0\n")
        self.assertDiagnostic(diagnostic, "P002", "Expect ')'", 3, 1)

    def test_render_with_a_chain_before_it_still_parses(self):
        ast = parse_source("search synth, filter\n" + CHAIN + "render(o7);\n")
        self.assertEqual(ast["render"], {"type": "OutputRef", "name": "o7"})
        self.assertEqual(ast["namespace"]["searchOrder"], ["synth", "filter"])


if __name__ == "__main__":
    unittest.main()
