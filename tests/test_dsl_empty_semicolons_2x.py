"""Empty/whitespace-only programs and semicolon statement separators (2.x).

stdlib ``unittest`` only; no Blender/bpy imports and no pytest.

Contract under test (reference/01-dsl-frontend.md §3.1, 2.x semantics):

  * The lexer always appends exactly one trailing ``EOF`` token and emits no
    token for whitespace, so ``""`` / ``"   \\t\\n\\r\\n  "`` produce only ``EOF``.
  * Comments are their own ``COMMENT`` tokens; a comment-only program lexes to
    comments plus ``EOF`` and nothing else.
  * ``parseProgram`` skips stray ``SEMICOLON`` tokens at the top level
    (step 2a) and consumes trailing semicolons after the search directive, after
    every statement and after ``render(...)``. ``parseBlock`` consumes trailing
    semicolons only, so semicolons before a statement inside a block are not
    skipped (reference has the same asymmetry).
  * ``search`` is mandatory, so an empty program is a valid *parse attempt* that
    fails with ``P004`` (message + EOF location), never a crash.
  * A ``;`` inside a string literal is part of the STRING lexeme and never
    splits statements.
"""

import sys
import unittest
from pathlib import Path

_ROOT = Path(__file__).resolve().parents[1]
sys.path.insert(0, str(_ROOT / "blender"))

from noisemaker_blender.compiler.lexer import lex  # noqa: E402
from noisemaker_blender.compiler.parser import parse  # noqa: E402

PREFIX = "search synth\n"
MISSING_SEARCH = "Missing required 'search' directive"


def _ast_error_location(src):
    """Parse ``src`` expecting a SyntaxError_; return its diagnostic location."""
    with unittest.TestCase().assertRaises(SyntaxError) as ctx:
        parse(lex(src))
    return ctx.exception.diagnostic["location"]


def _tokens(src):
    return [(t["type"], t["lexeme"], t["line"], t["col"]) for t in lex(src)]


def _types(src):
    return [t["type"] for t in lex(src)]


def _ast(src):
    return parse(lex(src))


def _shape(node):
    """AST with source locations dropped, for structural comparison."""
    if isinstance(node, dict):
        return {k: _shape(v) for k, v in node.items() if k != "loc"}
    if isinstance(node, list):
        return [_shape(item) for item in node]
    return node


def _call(src):
    program = _ast(PREFIX + src + "\nrender(o0)")
    return program["plans"][0]["chain"][0]


class EmptyAndCommentOnlyPrograms(unittest.TestCase):
    def test_empty_source_lexes_to_a_single_eof(self):
        self.assertEqual([("EOF", "", 1, 1)], _tokens(""))

    def test_whitespace_only_source_emits_no_tokens(self):
        src = "   \t\n\r\n  "
        self.assertEqual(["EOF"], _types(src))
        self.assertEqual([("EOF", "", 3, 3)], _tokens(src))

    def test_comment_only_source_emits_only_comments_and_eof(self):
        self.assertEqual(
            [("COMMENT", "// only", 1, 1), ("COMMENT", "/* c */", 2, 1), ("EOF", "", 2, 8)],
            _tokens("// only\n/* c */"),
        )

    def test_empty_program_raises_missing_search_without_crashing(self):
        for src in ("", "   \t\n\r\n  ", "\n\n", "// only\n/* c */\n"):
            with self.subTest(src=src):
                with self.assertRaises(SyntaxError) as ctx:
                    _ast(src)
                diagnostic = ctx.exception.diagnostic
                self.assertEqual("P004", diagnostic["code"])
                self.assertEqual("parser", diagnostic["stage"])
                self.assertIn(MISSING_SEARCH, str(ctx.exception))

    def test_empty_program_error_points_at_eof(self):
        self.assertEqual(
            {"line": 1, "column": 1}, _ast_error_location("")
        )
        self.assertEqual(
            {"line": 3, "column": 3}, _ast_error_location("   \t\n\r\n  ")
        )

    def test_semicolon_only_program_is_skipped_then_reports_missing_search(self):
        self.assertEqual([("EOF", "", 1, 2)], _tokens(";")[1:])
        self.assertEqual({"line": 1, "column": 4}, _ast_error_location(";;;"))

    def test_minimal_search_only_program_parses_to_an_empty_program(self):
        program = _ast("search synth")
        self.assertEqual([], program["plans"])
        self.assertIsNone(program["render"])
        self.assertNotIn("vars", program)
        self.assertEqual(["synth"], program["namespace"]["searchOrder"])

    def test_search_only_program_ignores_trailing_semicolons_and_whitespace(self):
        self.assertEqual(_shape(_ast("search synth")), _shape(_ast("search synth;;;\n\n")))
        self.assertEqual(_shape(_ast("search synth")), _shape(_ast(";search synth;")))

    def test_trailing_newline_does_not_change_a_full_program(self):
        with_newline = _ast(PREFIX + "noise(1)\nrender(o0)\n")
        without = _ast(PREFIX + "noise(1)\nrender(o0)")
        self.assertEqual(_shape(with_newline), _shape(without))


class SemicolonStatementSeparators(unittest.TestCase):
    def test_semicolon_separated_statements_match_newline_separated(self):
        by_newline = _ast(PREFIX + "noise(1)\nnoise(2)\nrender(o0)")
        by_semicolon = _ast(PREFIX + "noise(1);noise(2);render(o0)")
        self.assertEqual(_shape(by_newline), _shape(by_semicolon))
        self.assertEqual(2, len(by_semicolon["plans"]))

    def test_consecutive_semicolons_do_not_add_statements(self):
        program = _ast(PREFIX + "noise(1);;noise(2);;;\nrender(o0)")
        self.assertEqual(2, len(program["plans"]))
        self.assertEqual(["noise", "noise"], [p["chain"][0]["name"] for p in program["plans"]])

    def test_leading_semicolons_before_the_search_directive(self):
        self.assertEqual(_shape(_ast("search synth\nnoise(1)")), _shape(_ast(";;;search synth;noise(1)")))

    def test_semicolons_and_blank_lines_interleaved(self):
        program = _ast("search synth\n;;\n\nnoise(1);;\n\nnoise(2)\n;;\nrender(o0);;;\n")
        self.assertEqual(2, len(program["plans"]))
        self.assertEqual({"type": "OutputRef", "name": "o0"}, program["render"])

    def test_semicolons_after_render_are_consumed(self):
        self.assertEqual(
            _shape(_ast(PREFIX + "render(o0)")),
            _shape(_ast(PREFIX + "render(o0);;;")),
        )

    def test_semicolons_separate_let_statements(self):
        program = _ast(PREFIX + "let x = 1;;let y = 2;")
        self.assertEqual([], program["plans"])
        self.assertEqual(["x", "y"], [v["name"] for v in program["vars"]])

    def test_trailing_semicolons_inside_a_block_are_consumed(self):
        program = _ast(PREFIX + "if(1){noise(1);;}")
        self.assertEqual("IfStmt", program["plans"][0]["type"])
        self.assertEqual(1, len(program["plans"][0]["then"]))

    def test_leading_semicolons_inside_a_block_are_not_skipped(self):
        # parseBlock only consumes trailing semicolons (reference: same code path),
        # so a semicolon where a statement is expected is a P001 identifier error.
        with self.assertRaises(SyntaxError) as ctx:
            _ast(PREFIX + "if(1){;;}")
        diagnostic = ctx.exception.diagnostic
        self.assertEqual("P001", diagnostic["code"])
        self.assertEqual({"line": 2, "column": 7}, diagnostic["location"])


class SemicolonsInsideStrings(unittest.TestCase):
    def test_semicolon_stays_inside_the_string_lexeme(self):
        self.assertEqual(
            [("STRING", "a;b", 2, 13), ("RPAREN", ")", 2, 18)],
            _tokens(PREFIX + "noise(type: 'a;b')")[6:8],
        )

    def test_semicolon_does_not_split_the_statement(self):
        program = _ast(PREFIX + "noise(type: 'a;b')")
        self.assertEqual(1, len(program["plans"]))
        self.assertEqual("a;b", program["plans"][0]["chain"][0]["kwargs"]["type"]["value"])

    def test_consecutive_semicolons_inside_a_string_are_literal(self):
        call = _call("noise(type: 'c;;d')")
        self.assertEqual("c;;d", call["kwargs"]["type"]["value"])

    def test_double_quoted_semicolon_is_literal(self):
        call = _call('noise(type: "a;")')
        self.assertEqual("a;", call["kwargs"]["type"]["value"])

    def test_statements_separated_after_a_string_containing_a_semicolon(self):
        program = _ast(PREFIX + "noise(type: 'a;b');noise(type: 'c')")
        self.assertEqual(2, len(program["plans"]))
        self.assertEqual(
            ["a;b", "c"],
            [p["chain"][0]["kwargs"]["type"]["value"] for p in program["plans"]],
        )

    def test_string_with_semicolon_before_a_render_directive(self):
        program = _ast(PREFIX + "noise(type: 'a;')\nrender(o0)")
        self.assertEqual(1, len(program["plans"]))
        self.assertEqual({"type": "OutputRef", "name": "o0"}, program["render"])


class SpansAfterBlankLinesCommentsAndSemicolons(unittest.TestCase):
    def test_tokens_after_blank_lines_comments_and_semicolons(self):
        src = "\n\n  ;\n// c\n;;\nnoise(1)"
        self.assertEqual(
            [
                ("SEMICOLON", ";", 3, 3),
                ("COMMENT", "// c", 4, 1),
                ("SEMICOLON", ";", 5, 1),
                ("SEMICOLON", ";", 5, 2),
                ("IDENT", "noise", 6, 1),
                ("LPAREN", "(", 6, 6),
                ("NUMBER", "1", 6, 7),
                ("RPAREN", ")", 6, 8),
                ("EOF", "", 6, 9),
            ],
            _tokens(src),
        )

    def test_token_position_offsets_survive_leading_semicolons(self):
        tokens = lex(";;\nnoise(1)")
        self.assertEqual({"line": 2, "column": 1, "start": 3, "end": 8}, tokens[2].position)
        self.assertEqual({"line": 2, "column": 9, "start": 11, "end": 11}, tokens[-1].position)

    def test_comment_only_lines_shift_the_search_directive(self):
        tokens = _tokens("\n\n   // lead\n\nsearch synth")
        self.assertEqual(("COMMENT", "// lead", 3, 4), tokens[0])
        self.assertEqual(("SEARCH", "search", 5, 1), tokens[1])

    def test_statement_loc_after_blank_lines_and_semicolons(self):
        program = _ast("search synth\n\n\n;;\nnoise(1);;")
        call = program["plans"][0]["chain"][0]
        self.assertEqual({"line": 5, "col": 1}, call["loc"])
        self.assertEqual({"line": 5, "col": 7}, call["args"][0]["loc"])

    def test_render_loc_after_trailing_semicolons_on_their_own_line(self):
        program = _ast("search synth\nnoise(1)\n;;\nrender(o0)")
        self.assertEqual(1, len(program["plans"]))
        self.assertEqual({"type": "OutputRef", "name": "o0"}, program["render"])

    def test_eof_after_own_line_semicolons_is_on_the_next_line(self):
        self.assertEqual([("SEMICOLON", 1, 1), ("SEMICOLON", 1, 2), ("EOF", 2, 1)],
                         [(t, ln, cl) for t, _, ln, cl in _tokens(";;\n")])

    def test_error_location_after_leading_semicolon_matches_eof(self):
        with self.assertRaises(SyntaxError) as ctx:
            _ast(";;;\n")
        self.assertEqual({"line": 2, "column": 1}, ctx.exception.diagnostic["location"])


if __name__ == "__main__":
    unittest.main()
