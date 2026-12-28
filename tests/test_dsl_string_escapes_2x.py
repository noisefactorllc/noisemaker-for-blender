#!/usr/bin/env python3
"""String escape-sequence parity for the ported 2.x DSL front end.

Reference semantics (``reference/01-dsl-frontend.md`` rules 15/16, canonical
``shaders/src/lang/lexer.js``):

  * the lexer keeps string content RAW -- a backslash escapes exactly one
    following code unit and is never removed, so ``\\n`` stays backslash+n in
    the ``STRING`` lexeme;
  * decoding is the validator/parser-side opt-in, implemented by
    ``noisemaker_blender.compiler.string_literals.decode_json_string_literal_content``,
    which must turn ``\\n``/``\\t``/``\\r``/``\\\\``/``\\"``/``\\'``/``\\uXXXX``
    into their canonical characters;
  * ``"foo\\\\"`` closes on the second backslash (the closer is not swallowed);
  * non-ASCII content is carried through with UTF-16 code-unit positions;
  * a literal ending in a trailing backslash at EOF raises L002, never crashes.

Stdlib ``unittest`` only; no Blender, no bpy, no GL.
"""

import sys
import unittest
from pathlib import Path

ROOT = Path(__file__).resolve().parents[1]
sys.path.insert(0, str(ROOT / "blender"))

from noisemaker_blender.compiler.compile import compile as compile_  # noqa: E402
from noisemaker_blender.compiler.lexer import SyntaxError_, lex  # noqa: E402
from noisemaker_blender.compiler.parser import parse  # noqa: E402
from noisemaker_blender.compiler.string_literals import (  # noqa: E402
    decode_json_string_literal_content as decode,
)

BS = "\\"
LF = "\n"
CR = "\r"
TAB = "\t"
DQ = '"'
SQ = "'"
EMOJI = "\U0001f600"


def strings(src):
    return [t for t in lex(src) if t["type"] == "STRING"]


def lexemes(src):
    return [(t["type"], t["lexeme"]) for t in lex(src) if t["type"] != "EOF"]


class StandardEscapeTests(unittest.TestCase):
    """Rule 16: the lexeme is raw; the decoder yields canonical characters."""

    def test_lexer_keeps_the_raw_escape_sequence(self):
        raw = "a" + BS + "nb" + BS + "tc" + BS + "rd" + BS + BS + "e"
        raw += BS + DQ + "f" + BS + SQ + "g"
        toks = strings('write "' + raw + '" ;')
        self.assertEqual(1, len(toks))
        self.assertEqual(raw, toks[0]["lexeme"])

    def test_decoder_standard_escapes(self):
        raw = "a" + BS + "nb" + BS + "tc" + BS + "rd" + BS + BS + "e"
        raw += BS + DQ + "f" + BS + SQ + "g"
        self.assertEqual(
            "a" + LF + "b" + TAB + "c" + CR + "d" + BS + "e" + DQ + "f" + SQ + "g",
            decode(raw),
        )

    def test_decoder_leaves_plain_text_alone(self):
        self.assertEqual("plain text", decode("plain text"))
        self.assertEqual("", decode(""))

    def test_each_standard_escape_in_isolation(self):
        pairs = (
            ("n", LF),
            ("t", TAB),
            ("r", CR),
            (BS, BS),
            (DQ, DQ),
            (SQ, SQ),
        )
        for escaped, expected in pairs:
            with self.subTest(escape=escaped):
                raw = "x" + BS + escaped + "y"
                self.assertEqual("x" + expected + "y", decode(raw))

    def test_unicode_escapes_decode_to_exact_characters(self):
        self.assertEqual("\u00e9", decode(BS + "u00e9"))
        self.assertEqual("\u4e2d", decode(BS + "u4e2d"))
        self.assertEqual(EMOJI, decode(BS + "ud83d" + BS + "ude00"))
        self.assertEqual(
            "caf\u00e9 \u4e2d\u6587",
            decode("caf" + BS + "u00e9 " + BS + "u4e2d" + BS + "u6587"),
        )

    def test_decoder_round_trips_a_full_mixed_literal(self):
        raw = BS + "u00e9" + BS + "n" + BS + "u4e2d" + BS + "t" + BS + BS
        self.assertEqual("\u00e9" + LF + "\u4e2d" + TAB + BS, decode(raw))

    def test_unicode_escape_next_to_a_legacy_escape_still_decodes(self):
        # ``\'`` is not JSON, so the JSON fast path fails and the fallback loop
        # runs: it must decode ``\uXXXX`` too, not leave it raw.
        self.assertEqual("caf\u00e9 it" + SQ + "s",
                         decode("caf" + BS + "u00e9 it" + BS + SQ + "s"))
        self.assertEqual("a\0\u00e9", decode("a" + BS + "0" + BS + "u00e9"))
        self.assertEqual(EMOJI + SQ,
                         decode(BS + "ud83d" + BS + "ude00" + BS + SQ))

    def test_unknown_escape_keeps_the_backslash_but_unicode_still_decodes(self):
        self.assertEqual(BS + "q\u00e9", decode(BS + "q" + BS + "u00e9"))
        self.assertEqual(BS + "q" + LF + "\u00e9",
                         decode(BS + "q" + BS + "n" + BS + "u00e9"))

    def test_malformed_unicode_escape_is_preserved_verbatim(self):
        for raw in (BS + "uZZZZ", BS + "u12", BS + "u"):
            with self.subTest(raw=raw):
                self.assertEqual(raw, decode(raw))
        # ``int(text, 16)`` is too lax: it accepts signs, PEP-515 underscores
        # and non-ASCII decimal digits. None of those is a ``\uXXXX`` escape,
        # so every one of them must fall through as raw text.
        for tail in ("-123", "+123", " 123", "1_23",
                     "\u0661\u0662\u0663\u0664", "\u06600e9", "12 3"):
            with self.subTest(tail=tail):
                raw = BS + "u" + tail
                self.assertEqual(raw, decode(raw))
        # The lax forms must not leak a code point in front of a valid tail.
        self.assertEqual(BS + "u-123x", decode(BS + "u-123x"))
        # A lone high surrogate survives as one code unit, like ``json.loads``.
        self.assertEqual(chr(0xD83D), decode(BS + "ud83d"))
        self.assertEqual(chr(0xD83D) + "x", decode(BS + "ud83dx"))


class EscapedBackslashBeforeCloserTests(unittest.TestCase):
    """A doubled backslash must not escape the closing quote."""

    def test_double_backslash_terminates_the_literal(self):
        toks = strings('write "foo' + BS + BS + '" ;')
        self.assertEqual(1, len(toks))
        self.assertEqual("foo" + BS + BS, toks[0]["lexeme"])
        self.assertEqual({"line": 1, "column": 7, "start": 6, "end": 13},
                         dict(toks[0].position))

    def test_token_after_the_literal_starts_at_the_next_position(self):
        # "foo\\" spans columns 7..13: ';' lands on column 15, 'x' on 16.
        toks = lex('write "foo' + BS + BS + '" ;x')
        self.assertEqual("foo" + BS + BS, toks[1]["lexeme"])
        self.assertEqual([("SEMICOLON", 1, 15), ("IDENT", 1, 16)],
                         [(t["type"], t["line"], t["col"]) for t in toks[2:4]])

    def test_single_quoted_double_backslash_form(self):
        src = "write 'foo" + BS + BS + "' ;x"
        self.assertEqual("foo" + BS + BS, strings(src)[0]["lexeme"])
        self.assertEqual(("IDENT", "x"), (lex(src)[3]["type"], lex(src)[3]["lexeme"]))

    def test_single_trailing_backslash_keeps_literal_open(self):
        # "foo\" -- the backslash escapes the closer, so this is unterminated.
        with self.assertRaises(SyntaxError_) as ctx:
            lex('write "foo' + BS + '"')
        self.assertEqual("L002", ctx.exception.diagnostic["code"])


class NonAsciiLiteralTests(unittest.TestCase):
    """UTF-8 / Unicode content survives lexing and parsing with UTF-16 positions."""

    def test_bmp_and_astral_content_survive_lexing(self):
        src = 'write "\u00e9\u00fc\u4e2d' + EMOJI + '" ;'
        toks = strings(src)
        self.assertEqual(1, len(toks))
        self.assertEqual("\u00e9\u00fc\u4e2d" + EMOJI, toks[0]["lexeme"])
        self.assertEqual((1, 7), (toks[0]["line"], toks[0]["col"]))

    def test_positions_count_utf16_code_units(self):
        src = 'write "\u00e9' + EMOJI + '" ;x'
        toks = lex(src)
        string = toks[1]
        # 'é' is 1 unit and the emoji 2 units, so the 3-unit content sits in
        # cols 8..10 and the closing quote at col 11: the ';' follows at
        # column 13 and 'x' at column 14 (UTF-16 offsets 12 and 13).
        self.assertEqual({"line": 1, "column": 7, "start": 6, "end": 11},
                         dict(string.position))
        self.assertEqual({"line": 1, "column": 13, "start": 12, "end": 13},
                         dict(toks[2].position))
        self.assertEqual({"line": 1, "column": 14, "start": 13, "end": 14},
                         dict(toks[3].position))

    def test_mixed_non_ascii_and_raw_escapes(self):
        src = 'write "caf' + BS + 'u00e9 \u4e2d' + BS + 'n" ;'
        self.assertEqual("caf" + BS + "u00e9 \u4e2d" + BS + "n", strings(src)[0]["lexeme"])

    def test_parser_preserves_unicode_string_kwarg(self):
        src = ('search synth\n'
               'perlin(scale: 8, label: "caf' + BS + 'u00e9 ' + EMOJI + '")\n'
               '.write(o0)\nrender(o0)\n')
        kwargs = parse(lex(src))["plans"][0]["chain"][0]["kwargs"]
        self.assertEqual({"type": "String", "value": "caf" + BS + "u00e9 " + EMOJI,
                          "loc": {"line": 2, "col": 25}}, dict(kwargs["label"]))
        self.assertEqual("caf\u00e9 " + EMOJI, decode(kwargs["label"]["value"]))

    def test_line_comment_with_astral_char_does_not_shift_the_next_literal(self):
        src = "// " + EMOJI + "\n" + 'write "\u00e9" ;'
        toks = strings(src)
        self.assertEqual((2, "\u00e9"), (toks[0]["line"], toks[0]["lexeme"]))
        self.assertEqual({"line": 2, "column": 7}, {"line": toks[0].position["line"],
                                                    "column": toks[0].position["column"]})

    def test_lexeme_list_is_stable_for_unicode(self):
        self.assertEqual(
            [("WRITE", "write"), ("STRING", "\u4e2d"), ("SEMICOLON", ";")],
            lexemes('write "\u4e2d" ;'),
        )


class UnterminatedTrailingBackslashTests(unittest.TestCase):
    """`"abc\\` at EOF must produce a clean L002, not an exception trace."""

    def assert_l002(self, src, line, column, start, end):
        with self.assertRaises(SyntaxError_) as ctx:
            lex(src)
        diag = ctx.exception.diagnostic
        self.assertEqual("L002", diag["code"])
        self.assertEqual(("lexer", "error"), (diag["stage"], diag["severity"]))
        self.assertEqual({"line": line, "column": column}, diag["location"])
        self.assertEqual({"start": start, "end": end}, diag["span"])
        self.assertEqual(
            "Unterminated string literal at line %d col %d" % (line, column),
            diag["message"])
        return diag

    def test_trailing_backslash_double_quoted(self):
        self.assert_l002('write "abc' + BS, 1, 7, 6, 11)

    def test_trailing_backslash_single_quoted(self):
        self.assert_l002("write 'abc" + BS, 1, 7, 6, 11)

    def test_trailing_backslash_after_astral_char(self):
        diag = self.assert_l002('let a = "' + EMOJI + BS, 1, 9, 8, 12)
        self.assertEqual("L002", diag["code"])

    def test_trailing_backslash_is_a_syntax_error_subclass(self):
        # Callers catching the builtin SyntaxError must still see it.
        with self.assertRaises(SyntaxError):
            lex('write "abc' + BS)

    def test_unterminated_unicode_literal_reports_the_opening_quote(self):
        self.assert_l002('let t = "\u4e2d\u6587' + BS, 1, 9, 8, 12)


class MalformedUnicodeEscapeCompileTests(unittest.TestCase):
    """A malformed ``\\u`` escape must not raise out of ``compile()``."""

    SOURCE = ('search synth\n'
              'noise(_drawOp: "a' + BS + 'u-123")\n'
              '.write(o0)\n'
              'render(o0)\n')

    def test_compile_reports_s001_instead_of_raising(self):
        prog = compile_(self.SOURCE)
        self.assertEqual(1, len(prog["plans"]))
        codes = [(d["code"], d["severity"]) for d in prog["diagnostics"]]
        self.assertIn(("S001", "error"), codes)
        self.assertEqual(
            "_drawOp 'a" + BS + "u-123' is not a recorded migration origin "
            "for 'synth.noise'",
            [d["message"] for d in prog["diagnostics"] if d["code"] == "S001"][0])

    def test_compile_does_not_raise_for_any_lax_hex_form(self):
        for tail in ("-123", "+123", " 123", "1_23", "\u0661\u0662\u0663\u0664"):
            with self.subTest(tail=tail):
                src = ('search synth\n'
                       'noise(_drawOp: "a' + BS + 'u' + tail + '")\n'
                       '.write(o0)\n'
                       'render(o0)\n')
                prog = compile_(src)
                self.assertEqual(
                    ["S001"], [d["code"] for d in prog["diagnostics"]
                               if d["severity"] == "error"])


if __name__ == "__main__":
    unittest.main()
