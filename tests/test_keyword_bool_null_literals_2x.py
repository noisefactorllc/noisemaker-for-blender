"""Boolean/``null``/``none`` literals and case-sensitive keyword lexing in the 2.x DSL.

Parity source: ``reference/01-dsl-frontend.md`` §1.3 (``RESERVED_KEYWORDS``), rule 18
(identifier/keyword: exact lowercase lexeme lookup, else ``IDENT``) and §2 ``parsePrimary``
(``TRUE``/``FALSE`` -> ``Boolean`` node), plus the ``write(none)`` target rule (``OutputRef``
named ``none``).

What these tests pin down, for a caller of ``lex()``/``parse()``:

  * lowercase ``true``/``false`` are keyword tokens (``TRUE``/``FALSE``) and parse to
    ``{"type": "Boolean", "value": bool}``, while ``True``/``FALSE``/``true_flag`` are plain
    ``IDENT`` (and an ``Ident`` node);
  * ``null``/``none`` are *not* keywords: they stay ``IDENT``, reach the AST as ``Ident`` nodes
    in argument position, and are only special-cased as the literal target of ``write(none)``;
    ``Null``/``NONE``/``none_x`` are ``IDENT`` everywhere and are rejected as a write target;
  * reserved words are matched case-sensitively on the exact lowercase lexeme only, so
    ``let_x``/``search2``/``render_out``/``maybe2``/``part_x`` lex as ``IDENT``;
  * ``maybe`` and ``part`` are not in ``RESERVED_KEYWORDS`` at all -- they are recognised by the
    parser as lowercase ``IDENT`` lexemes, so ``maybe2``/``part_x`` must not be treated as them.

Stdlib ``unittest`` only; no Blender, no GL, no reference harness.
"""
import os
import sys
import unittest

ROOT = os.path.dirname(os.path.dirname(os.path.abspath(__file__)))
sys.path.insert(0, os.path.join(ROOT, "blender"))

from noisemaker_blender.compiler.lexer import lex          # noqa: E402
from noisemaker_blender.compiler.parser import parse      # noqa: E402

RESERVED = [
    "let", "render", "write", "write3d", "true", "false", "if",
    "elif", "else", "break", "continue", "return", "search", "subchain",
]

NON_RESERVED_LEXEMES = ["maybe", "part", "null", "none"]


def kinds(src):
    """Token (type, lexeme) pairs, EOF dropped."""
    return [(t["type"], t["lexeme"]) for t in lex(src)[:-1]]


def first(src):
    return kinds(src)[0]


def argument_node(literal):
    """AST node the parser builds for ``literal`` in a kwarg position."""
    ast = parse(lex("search synth\nnoise(k: %s).write(o0)\nrender(o0)\n" % literal))
    return ast["plans"][0]["chain"][0]["kwargs"]["k"]


class BooleanLiteralLexingTests(unittest.TestCase):
    def test_lowercase_true_false_are_keyword_tokens(self):
        self.assertEqual(first("true"), ("TRUE", "true"))
        self.assertEqual(first("false"), ("FALSE", "false"))

    def test_mixed_and_upper_case_are_plain_idents(self):
        for src in ("True", "FALSE", "FaLsE", "TRUE"):
            self.assertEqual(first(src), ("IDENT", src), src)

    def test_prefixed_and_suffixed_forms_are_idents(self):
        for src in ("true_flag", "falsey", "_true", "true2", "false1"):
            self.assertEqual(first(src), ("IDENT", src), src)

    def test_boolean_tokens_keep_following_tokens_aligned(self):
        self.assertEqual(
            kinds("true.false"),
            [("TRUE", "true"), ("DOT", "."), ("FALSE", "false")],
        )


class BooleanLiteralParsingTests(unittest.TestCase):
    def test_true_false_parse_to_boolean_nodes(self):
        self.assertEqual(argument_node("true"), {"type": "Boolean", "value": True,
                                                 "loc": {"line": 2, "col": 10}})
        self.assertEqual(argument_node("false"), {"type": "Boolean", "value": False,
                                                  "loc": {"line": 2, "col": 10}})

    def test_case_and_prefixed_forms_parse_to_ident_nodes(self):
        for src in ("True", "FALSE", "true_flag"):
            self.assertEqual(argument_node(src), {"type": "Ident", "name": src}, src)

    def test_boolean_condition_in_if(self):
        ast = parse(lex("search synth\nif (true) { noise().write(o0) }\nrender(o0)\n"))
        self.assertEqual(ast["plans"][0]["condition"]["type"], "Boolean")

    def test_upper_true_condition_is_ident_not_boolean(self):
        ast = parse(lex("search synth\nif (True) { noise().write(o0) }\nrender(o0)\n"))
        self.assertEqual(ast["plans"][0]["condition"], {"type": "Ident", "name": "True"})


class NullNoneLiteralTests(unittest.TestCase):
    def test_null_and_none_are_idents_not_keywords(self):
        self.assertEqual(first("null"), ("IDENT", "null"))
        self.assertEqual(first("none"), ("IDENT", "none"))

    def test_case_and_suffixed_forms_are_idents(self):
        for src in ("Null", "NONE", "NULL", "None", "none_x", "null2"):
            self.assertEqual(first(src), ("IDENT", src), src)

    def test_null_and_none_parse_to_ident_nodes_in_arguments(self):
        for src in ("null", "none", "None", "NONE"):
            self.assertEqual(argument_node(src), {"type": "Ident", "name": src}, src)

    def test_write_none_is_the_literal_none_output_target(self):
        ast = parse(lex("search synth\nnoise().write(none)\nrender(o0)\n"))
        self.assertEqual(ast["plans"][0]["write"], {"type": "OutputRef", "name": "none"})
        self.assertEqual(ast["plans"][0]["chain"][1]["type"], "Write")

    def test_write_accepts_no_other_none_spelling(self):
        for src in ("Null", "NONE", "None", "none_x"):
            with self.assertRaises(SyntaxError, msg=src):
                parse(lex("search synth\nnoise().write(%s)\nrender(o0)\n" % src))

    def test_write_uppercase_none_diagnostic_points_at_lexeme(self):
        with self.assertRaises(SyntaxError) as ctx:
            parse(lex("search synth\nnoise().write(None)\nrender(o0)\n"))
        self.assertIn("explicit surface reference", str(ctx.exception))
        self.assertIn("line 2 col 15", str(ctx.exception))


class ReservedKeywordCaseSensitivityTests(unittest.TestCase):
    def test_every_reserved_word_lexes_lowercase_only(self):
        for word in RESERVED:
            expected = word.upper() if word != "write3d" else "WRITE3D"
            self.assertEqual(first(word), (expected, word), word)
            self.assertEqual(first(word.upper()), ("IDENT", word.upper()), word)
            self.assertEqual(first(word.capitalize()), ("IDENT", word.capitalize()), word)

    def test_prefixed_and_suffixed_reserved_words_are_idents(self):
        for src in ("let_x", "search2", "render_out", "subchain_x", "returned",
                    "iffy", "elsewhere", "write3d_x"):
            self.assertEqual(first(src), ("IDENT", src), src)

    def test_maybe_and_part_are_not_reserved_words(self):
        for src in NON_RESERVED_LEXEMES:
            self.assertEqual(first(src), ("IDENT", src), src)
            self.assertEqual(first(src + "2"), ("IDENT", src + "2"), src + "2")
            self.assertEqual(first(src + "_x"), ("IDENT", src + "_x"), src + "_x")

    def test_let_requires_lowercase_keyword(self):
        ast = parse(lex("search synth\nlet x = 1\nnoise(k: x).write(o0)\nrender(o0)\n"))
        self.assertEqual(ast["vars"][0]["name"], "x")
        with self.assertRaises(SyntaxError):
            parse(lex("search synth\nLet x = 1\n"))

    def test_search_requires_lowercase_keyword(self):
        ast = parse(lex("search synth\nnoise().write(o0)\nrender(o0)\n"))
        self.assertEqual(ast["namespace"]["default"]["name"], "synth")
        with self.assertRaises(SyntaxError):
            parse(lex("Search synth\nnoise().write(o0)\nrender(o0)\n"))

    def test_render_requires_lowercase_keyword(self):
        ast = parse(lex("search synth\nnoise().write(o0)\nrender(o0)\n"))
        self.assertEqual(ast["render"], {"type": "OutputRef", "name": "o0"})
        # ``Render(o0)`` is not the directive: it lexes as a plain IDENT call, so the
        # program has no render target and the call opens its own plan.
        upper = parse(lex("search synth\nnoise().write(o0)\nRender(o0)\n"))
        self.assertIsNone(upper["render"])
        self.assertEqual(upper["plans"][1]["chain"][0]["name"], "Render")
        self.assertEqual(upper["plans"][1]["chain"][0]["type"], "Call")


if __name__ == "__main__":
    unittest.main()
