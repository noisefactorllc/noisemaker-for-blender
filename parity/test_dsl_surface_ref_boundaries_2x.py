"""Surface-ref boundaries, identifier/case/underscore runs, and L001 chars (2.x DSL).

Reference contract (``reference/01-dsl-frontend.md`` rules 4 and 18):

  * ``o0``..``o7`` lex as ``OUTPUT_REF``; any other numeric suffix (``o8``,
    ``o00``, ``o12``, ``o08``) raises ``L004``
    (``Output surface reference '<lexeme>' is out of range; expected o0-o7``);
  * ``s0``..``s7`` lex as ``SOURCE_REF``, and ``s`` refs are never range
    checked, so ``s8``/``s00``/``s12`` lex as ``SOURCE_REF`` too;
  * the ref rules win only when the digit run is not the head of a longer
    identifier (rule 18 guard): ``o0x``, ``s0_``, ``o0_``, ``s00_`` are one
    ``IDENT``; ``O0``/``S0`` are ``IDENT`` because the ref prefix is lowercase;
    ``_a``/``a_1``/``_0``/``a1`` are ``IDENT`` (underscore is an ident start
    char, digits may follow);
  * unexpected characters ``@``, ``$``, ``` ` ```, ``~`` raise ``L001``
    (``Unexpected character '<ch>' at line L col C``) with the location and
    span pointing at that character, including after a line comment, a
    multi-line block comment, a triple-quoted string, tab indentation, or a
    multi-line arrow-function body (where the scanner's legacy line/col
    bookkeeping drifts, so the message text must be recomputed from the
    source offset like the structured location), and with a surrogate-pair
    character counting two UTF-16 columns;
  * the member-segment exemption (``foo.o8``, ``foo . o8``, ``foo ./**/ o8``)
    makes rule 4 win without the range check, so an out-of-range ref after a
    ``DOT`` lexes as ``OUTPUT_REF`` and never raises ``L004``.

Stdlib ``unittest`` only; no Blender, no GL, no reference harness, no pytest.
"""
import os
import sys
import unittest

ROOT = os.path.dirname(os.path.dirname(os.path.abspath(__file__)))
sys.path.insert(0, os.path.join(ROOT, "blender"))

from noisemaker_blender.compiler.lexer import lex  # noqa: E402

L004_MSG = (
    "Output surface reference '%s' is out of range; "
    "expected o0-o7 at line %d col %d"
)
L001_MSG = "Unexpected character '%s' at line %d col %d"


def lexemes(src):
    """Token ``(type, lexeme)`` pairs without the trailing EOF."""
    return [(t["type"], t["lexeme"]) for t in lex(src) if t["type"] != "EOF"]


def placed(src):
    """Token ``(type, lexeme, line, col)`` rows without the trailing EOF."""
    return [(t["type"], t["lexeme"], t["line"], t["col"]) for t in lex(src) if t["type"] != "EOF"]


def diagnostic_of(src):
    """The structured diagnostic raised while lexing ``src``."""
    try:
        tokens = lex(src)
    except SyntaxError as exc:
        diag = getattr(exc, "diagnostic", None)
        if diag is None:
            raise AssertionError("error carried no diagnostic: %r" % (exc,))
        return diag
    raise AssertionError(
        "expected an error, got %d token(s): %r" % (len(tokens), lexemes(src))
    )


class OutputRefBoundaryTests(unittest.TestCase):
    """``o0``..``o7`` lex as ``OUTPUT_REF``; every other digit suffix is L004."""

    def test_in_range_refs_lex_cleanly(self):
        for n in range(8):
            with self.subTest(n):
                self.assertEqual(lexemes("o%d" % n), [("OUTPUT_REF", "o%d" % n)])
                self.assertEqual(placed("o%d" % n), [("OUTPUT_REF", "o%d" % n, 1, 1)])

    def test_numeric_suffixes_outside_the_range_raise_l004(self):
        for lexeme in ("o8", "o00", "o08", "o12", "o77"):
            with self.subTest(lexeme):
                diag = diagnostic_of(lexeme)
                self.assertEqual(diag["code"], "L004")
                self.assertEqual(diag["stage"], "lexer")
                self.assertEqual(diag["severity"], "error")
                self.assertEqual(diag["message"], L004_MSG % (lexeme, 1, 1))
                self.assertEqual(diag["location"], {"line": 1, "column": 1})
                self.assertEqual(diag["span"], {"start": 0, "end": len(lexeme)})

    def test_l004_location_follows_the_ref(self):
        # "let a = 1\n  " is 12 characters, so ``o12`` sits at line 2 col 3.
        diag = diagnostic_of("let a = 1\n  o12")
        self.assertEqual(diag["code"], "L004")
        self.assertEqual(diag["message"], L004_MSG % ("o12", 2, 3))
        self.assertEqual(diag["location"], {"line": 2, "column": 3})
        self.assertEqual(diag["span"], {"start": 12, "end": 15})

    def test_l004_after_a_multiline_arrow_body_agrees_with_location(self):
        # The scanner's legacy col would report line 2 col 1 for the same ref.
        source = "() => [1,\n 2]\no8"
        diag = diagnostic_of(source)
        self.assertEqual(diag["code"], "L004")
        self.assertEqual(diag["message"], L004_MSG % ("o8", 3, 1))
        self.assertEqual(diag["location"], {"line": 3, "column": 1})
        self.assertEqual(diag["span"], {"start": 14, "end": 16})

    def test_l004_message_and_location_both_point_at_first_out_of_range_ref(self):
        # Only the first out-of-range ref is reported, and both position
        # renderings agree on it.
        source = "let a = 1\n  o9 + o10"
        diag = diagnostic_of(source)
        self.assertEqual(diag["message"], L004_MSG % ("o9", 2, 3))
        self.assertEqual(diag["location"], {"line": 2, "column": 3})
        self.assertEqual(diag["span"], {"start": 12, "end": 14})


class MemberSegmentBoundaryTests(unittest.TestCase):
    """Rule 4: ``DOT`` then a ref lexes as a ref without the range check."""

    def test_out_of_range_ref_after_a_dot_is_output_ref_not_l004(self):
        # A previous token of DOT makes the ref a member segment; no L004.
        self.assertEqual(lexemes("foo.o8"), [("IDENT", "foo"), ("DOT", "."), ("OUTPUT_REF", "o8")])
        self.assertEqual(lexemes("foo . o8"), [("IDENT", "foo"), ("DOT", "."), ("OUTPUT_REF", "o8")])
        self.assertEqual(lexemes("a.o8.b"), [
            ("IDENT", "a"),
            ("DOT", "."),
            ("OUTPUT_REF", "o8"),
            ("DOT", "."),
            ("IDENT", "b"),
        ])

    def test_member_segment_exemption_survives_a_glued_comment(self):
        # COMMENT tokens sit between the '.' and the ref and must be skipped
        # when finding the member-segment DOT.
        self.assertEqual(lexemes("foo ./**/ o8"), [
            ("IDENT", "foo"),
            ("DOT", "."),
            ("COMMENT", "/**/"),
            ("OUTPUT_REF", "o8"),
        ])
        self.assertEqual(lexemes("foo. // c\no8"), [
            ("IDENT", "foo"),
            ("DOT", "."),
            ("COMMENT", "// c"),
            ("OUTPUT_REF", "o8"),
        ])

    def test_leading_dot_before_ref_still_raises_l004(self):
        # The exemption needs a preceding DOT token; a leading '.' does not
        # make the ref a member of anything.
        self.assertEqual(lexemes(".o8"), [("DOT", "."), ("OUTPUT_REF", "o8")])
        diag = diagnostic_of("(1, o8)")
        self.assertEqual(diag["code"], "L004")
        self.assertEqual(diag["location"], {"line": 1, "column": 5})


class SourceRefBoundaryTests(unittest.TestCase):
    """``s`` + digits is always ``SOURCE_REF``: no range check at all."""

    def test_all_source_refs_lex_including_out_of_output_range(self):
        for n in list(range(8)) + [8, 12]:
            with self.subTest(n):
                self.assertEqual(lexemes("s%d" % n), [("SOURCE_REF", "s%d" % n)])

    def test_zero_padded_source_refs_lex(self):
        for lexeme in ("s00", "s08"):
            with self.subTest(lexeme):
                self.assertEqual(lexemes(lexeme), [("SOURCE_REF", lexeme)])
                self.assertEqual(placed(lexeme), [("SOURCE_REF", lexeme, 1, 1)])


class GluedAndCasedIdentifierTests(unittest.TestCase):
    """Rule 18 guard: glued / cased / underscored words are one ``IDENT``."""

    GLUED = ("o0x", "o7x1", "o0_", "o0_foo", "s0_", "s0_1", "s00_", "s1_copy")

    def test_digit_run_heading_a_longer_identifier_is_one_ident(self):
        for name in self.GLUED:
            with self.subTest(name):
                self.assertEqual(lexemes(name), [("IDENT", name)])
                self.assertEqual(placed(name), [("IDENT", name, 1, 1)])

    def test_uppercase_prefixes_are_idents(self):
        for name in ("O0", "S0", "O0x", "S7_"):
            with self.subTest(name):
                self.assertEqual(lexemes(name), [("IDENT", name)])

    def test_underscore_and_digit_identifiers(self):
        for name in ("_a", "a_1", "_0", "a1", "_"):
            with self.subTest(name):
                self.assertEqual(lexemes(name), [("IDENT", name)])

    def test_bare_and_embedded_prefix_letters_stay_idents(self):
        for name in ("o", "s", "so0", "xo0", "o1o"):
            with self.subTest(name):
                self.assertEqual(lexemes(name), [("IDENT", name)])

    def test_glued_ref_then_member_access_still_splits_on_the_dot(self):
        self.assertEqual(
            lexemes("o0x.foo"),
            [("IDENT", "o0x"), ("DOT", "."), ("IDENT", "foo")],
        )


class UnexpectedCharacterTests(unittest.TestCase):
    """L001 for ``@``, ``$``, ``` ` ```, ``~`` with exact line/column/span."""

    # (name, source, character, line, column, start)
    CASES = (
        ("at sign", "@", "@", 1, 1, 0),
        ("dollar", "$", "$", 1, 1, 0),
        ("backtick", "`", "`", 1, 1, 0),
        ("tilde", "~", "~", 1, 1, 0),
        ("after a statement", "let a = 1\n  @", "@", 2, 3, 12),
        ("after an output ref", "o0 @", "@", 1, 4, 3),
        ("after tab indentation", "\t@", "@", 1, 2, 1),
        ("after a line comment", "// @\n@", "@", 2, 1, 5),
        ("after a block comment", "/*a\nb*/ @", "@", 2, 5, 8),
        ("after a triple-quoted string", '"""a\nb""" @', "@", 2, 6, 10),
        ("after an arrow function", "() => 1\n$", "$", 2, 1, 8),
        # A multi-line arrow-function body desyncs the scanner's legacy
        # line/col bookkeeping; the message text must agree with the location.
        ("after a multi-line arrow body", "() => [1,\n 2]\n@", "@", 3, 1, 14),
        ("second char past a multi-line arrow body", "() => [1,\n 2]\n$", "$", 3, 1, 14),
        ("indented after a multi-line arrow body", "() => [1,\n 2]\n  ~", "~", 3, 3, 16),
        ("after a hex color", "#fff ~", "~", 1, 6, 5),
        ("after a number", "1.5 `", "`", 1, 5, 4),
        ("trailing tilde", "o0 //q\n~", "~", 2, 1, 7),
    )

    def test_message_location_and_span_point_at_the_character(self):
        for name, source, character, line, column, start in self.CASES:
            with self.subTest(name):
                diag = diagnostic_of(source)
                self.assertEqual(diag["code"], "L001")
                self.assertEqual(diag["stage"], "lexer")
                self.assertEqual(diag["severity"], "error")
                self.assertEqual(diag["message"], L001_MSG % (character, line, column))
                self.assertEqual(diag["location"], {"line": line, "column": column})
                self.assertEqual(diag["span"], {"start": start, "end": start + 1})

    def test_unexpected_characters_inside_strings_are_not_errors(self):
        for source, content in (("'@'", "@"), ('"~"', "~"), ("'`$'", "`$")):
            with self.subTest(source):
                self.assertEqual(lexemes(source), [("STRING", content)])

    def test_surrogate_pair_characters_count_two_utf16_columns(self):
        # U+1D54F is one code point but two UTF-16 code units, so the reported
        # span is 0..2 while the location stays at column 1.
        diag = diagnostic_of("\U0001d54f@")
        self.assertEqual(diag["code"], "L001")
        self.assertEqual(diag["location"], {"line": 1, "column": 1})
        self.assertEqual(diag["span"], {"start": 0, "end": 2})


if __name__ == "__main__":
    unittest.main()
