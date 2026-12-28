"""Comments inside argument lists, and trailing comments at end of file.

stdlib ``unittest`` only; no Blender/bpy imports and no pytest.

Contract under test (reference/01-dsl-frontend.md, 2.x semantics):

  * Lexer rules 2-3 (1.4): both ``//...`` and ``/*...*/`` are emitted as their
    own ``COMMENT`` token carrying the full lexeme. A line comment stops at
    ``\\n`` or at end of input, so without a trailing newline it simply runs to
    EOF; a block comment that never closes is a lexer error (``L003``).
  * ``parseCall`` skips ``COMMENT`` tokens around arguments, separators and the
    closing ``)``, so comments may sit anywhere inside a multi-line argument
    list without changing the parsed call.
  * ``render(...)`` terminates the program; comments after it (up to EOF) are
    kept in ``program['trailingComments']`` and nothing else is parsed.
"""

import sys
import unittest
from pathlib import Path

_ROOT = Path(__file__).resolve().parents[1]
sys.path.insert(0, str(_ROOT / "blender"))

from noisemaker_blender.compiler.lexer import lex  # noqa: E402
from noisemaker_blender.compiler.parser import parse  # noqa: E402

PREFIX = "search synth\n"


def _tokens(src):
    return [(t["type"], t["lexeme"], t["line"], t["col"]) for t in lex(src)]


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


class LineCommentInsideArgumentList(unittest.TestCase):
    def test_positional_args_parse_as_if_uncommented(self):
        self.assertEqual(_shape(_call("noise(1, 2)")), _shape(_call("noise(1, // note\n 2)")))

    def test_comment_before_the_separating_comma(self):
        self.assertEqual(_shape(_call("noise(1, 2)")), _shape(_call("noise(1 // note\n, 2)")))

    def test_comment_before_the_first_argument(self):
        self.assertEqual(_shape(_call("noise(1, 2)")), _shape(_call("noise(// note\n1, 2)")))

    def test_comment_before_the_closing_paren(self):
        self.assertEqual(_shape(_call("noise(1, 2)")), _shape(_call("noise(1, 2 // note\n)")))

    def test_comment_after_a_trailing_comma(self):
        self.assertEqual(_shape(_call("noise(1, 2)")), _shape(_call("noise(1, 2, // note\n)")))

    def test_kwargs_across_a_commented_line_break(self):
        plain = _call("noise(scale: 2, type: 'perlin')")
        commented = _call("noise(scale: 2 // note\n, type: 'perlin')")
        self.assertEqual(_shape(plain), _shape(commented))
        self.assertEqual(2, len(commented["kwargs"]))

    def test_comment_does_not_become_an_argument(self):
        call = _call("noise(1, // note\n 2)")
        self.assertEqual([1, 2], [arg["value"] for arg in call["args"]])
        self.assertEqual(2, len(call["args"]))

    def test_argument_after_comment_keeps_its_own_line_and_column(self):
        call = _call("noise(1, // note\n     2)")
        self.assertEqual({"line": 2, "col": 7}, call["args"][0]["loc"])
        self.assertEqual({"line": 3, "col": 6}, call["args"][1]["loc"])

    def test_comment_only_argument_list_is_an_empty_call(self):
        self.assertEqual(_shape(_call("noise()")), _shape(_call("noise(// note\n)")))

    def test_comment_inside_nested_call_arguments(self):
        plain = _call("noise(1, vec3(2, 3))")
        commented = _call("noise(1, vec3(2, // note\n 3))")
        self.assertEqual(_shape(plain), _shape(commented))

    def test_comment_inside_a_bracketed_array_argument(self):
        plain = _call("noise([1, 2])")
        commented = _call("noise([1, // note\n 2])")
        self.assertEqual(_shape(plain), _shape(commented))

    def test_string_contents_are_never_treated_as_a_comment(self):
        call = _call("noise(type: 'a//b')")
        self.assertEqual("a//b", call["kwargs"]["type"]["value"])

    def test_unterminated_argument_list_after_a_line_comment_reports_the_paren(self):
        # The comment ends at EOF, so the call never sees its ')'.
        with self.assertRaises(Exception) as ctx:
            _ast(PREFIX + "noise(1 // note")
        diagnostic = getattr(ctx.exception, "diagnostic", {})
        self.assertEqual("P002", diagnostic.get("code"))
        self.assertEqual({"line": 2, "column": 16}, diagnostic.get("location"))
        self.assertIn("Expect ')'", str(ctx.exception))

    def test_incomplete_argument_after_a_line_comment_hits_eof(self):
        with self.assertRaises(Exception) as ctx:
            _ast(PREFIX + "noise(1, // note")
        diagnostic = getattr(ctx.exception, "diagnostic", {})
        self.assertEqual("P001", diagnostic.get("code"))
        self.assertEqual({"line": 2, "column": 17}, diagnostic.get("location"))
        self.assertIn("Unexpected token EOF", str(ctx.exception))


class BlockCommentInsideArgumentList(unittest.TestCase):
    def test_single_line_block_comment_between_arguments(self):
        self.assertEqual(_shape(_call("noise(1, 2)")), _shape(_call("noise(1, /* note */ 2)")))

    def test_multi_line_block_comment_between_arguments(self):
        plain = _call("noise(1, 2)")
        commented = _call("noise(1, /* a\n    b\n*/ 2)")
        self.assertEqual(_shape(plain), _shape(commented))
        self.assertEqual({"line": 4, "col": 4}, commented["args"][1]["loc"])

    def test_block_comment_before_the_closing_paren(self):
        self.assertEqual(_shape(_call("noise(1, 2)")), _shape(_call("noise(1, 2 /* note */)")))

    def test_block_comment_after_a_kwarg_colon(self):
        self.assertEqual(_shape(_call("noise(scale: 2)")), _shape(_call("noise(scale: /* note */ 2)")))

    def test_block_comment_between_kwarg_entries(self):
        self.assertEqual(
            _shape(_call("noise(scale: 2, type: 'perlin')")),
            _shape(_call("noise(scale: 2, /* note */ type: 'perlin')")),
        )

    def test_empty_block_comment_separates_arguments(self):
        self.assertEqual(_shape(_call("noise(1, 2)")), _shape(_call("noise(1, /**/2)")))

    def test_block_comment_inside_an_array_argument(self):
        self.assertEqual(_shape(_call("noise([1, 2])")), _shape(_call("noise([1, /* n */ 2])")))

    def test_unterminated_block_comment_inside_arguments_is_a_lexer_error(self):
        with self.assertRaises(Exception) as ctx:
            _ast(PREFIX + "noise(1, /* note")
        diagnostic = getattr(ctx.exception, "diagnostic", {})
        self.assertEqual("L003", diagnostic.get("code"))
        self.assertIn("Unterminated comment", str(ctx.exception))


class TrailingCommentAtEndOfFile(unittest.TestCase):
    def test_line_comment_without_newline_runs_to_eof(self):
        self.assertEqual(
            [("IDENT", "x", 1, 1), ("COMMENT", "//c", 1, 3), ("EOF", "", 1, 6)],
            _tokens("x //c"),
        )

    def test_line_comment_stops_before_the_newline_when_one_exists(self):
        self.assertEqual(
            [("COMMENT", "//c", 1, 3), ("EOF", "", 2, 1)],
            _tokens("x //c\n")[1:],
        )

    def test_comment_after_render_without_newline_is_kept(self):
        program = _ast(PREFIX + "noise().write(o0)\nrender(o0) // done")
        self.assertEqual(["// done"], program.get("trailingComments"))
        self.assertEqual({"type": "OutputRef", "name": "o0"}, program["render"])
        self.assertNotIn("leadingComments", program["render"])

    def test_trailing_newline_does_not_change_the_result(self):
        with_newline = _ast(PREFIX + "noise().write(o0)\nrender(o0) // done\n")
        without = _ast(PREFIX + "noise().write(o0)\nrender(o0) // done")
        self.assertEqual(["// done"], with_newline.get("trailingComments"))
        self.assertEqual(_shape(with_newline), _shape(without))

    def test_trailing_block_comment_at_eof(self):
        program = _ast(PREFIX + "noise().write(o0)\nrender(o0)/* done */")
        self.assertEqual(["/* done */"], program.get("trailingComments"))

    def test_several_consecutive_trailing_comments(self):
        program = _ast(PREFIX + "render(o0) // one\n/* two */ // three")
        self.assertEqual(["// one", "/* two */", "// three"], program.get("trailingComments"))

    def test_trailing_comments_after_the_last_statement_when_no_render(self):
        program = _ast(PREFIX + "noise().write(o0)// end")
        self.assertEqual(["// end"], program.get("trailingComments"))
        self.assertEqual(1, len(program["plans"]))

    def test_empty_comment_lexemes_at_eof(self):
        self.assertEqual(["//"], _ast(PREFIX + "render(o0) //").get("trailingComments"))
        self.assertEqual(["/**/"], _ast(PREFIX + "render(o0) /**/").get("trailingComments"))

    def test_no_trailing_comments_key_when_there_is_no_comment(self):
        self.assertNotIn("trailingComments", _ast(PREFIX + "render(o0)\n"))
        self.assertNotIn("trailingComments", _ast(PREFIX + "render(o0)"))

    def test_comment_after_render_is_not_parsed_as_a_statement(self):
        program = _ast(PREFIX + "render(o0) // noise(1)")
        self.assertEqual(["// noise(1)"], program.get("trailingComments"))
        self.assertEqual(0, len(program["plans"]))

    def test_statement_after_render_is_still_rejected(self):
        with self.assertRaises(Exception) as ctx:
            _ast(PREFIX + "render(o0)\nnoise(1)")
        self.assertEqual("P001", getattr(ctx.exception, "diagnostic", {}).get("code"))

    def test_unterminated_block_comment_at_eof_is_a_lexer_error(self):
        with self.assertRaises(Exception) as ctx:
            _ast(PREFIX + "render(o0) /* open")
        diagnostic = getattr(ctx.exception, "diagnostic", {})
        self.assertEqual("L003", diagnostic.get("code"))
        self.assertEqual("lexer", diagnostic.get("stage"))


if __name__ == "__main__":
    unittest.main()
