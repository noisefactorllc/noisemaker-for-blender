"""L003 unterminated block comments and L004 out-of-range output refs (2.x DSL).

Reference contract (``reference/01-dsl-frontend.md`` tokens 3 and 4):

  * a block comment ``/* ... */`` is emitted as one ``COMMENT`` token and the
    scanner tracks ``endLine``/``endCol`` across newlines so the token after the
    comment lands on the right line/column;
  * an unclosed ``/*`` before EOF raises ``L003``
    (``Unterminated comment at line <startLine> col <startCol>``) located at the
    ``/*`` with the span running to EOF -- never a partial token list, hang or
    IndexError;
  * ``o0``..``o7`` lex as ``OUTPUT_REF``; an out-of-range ``o8``/``o9``/``o10``/
    ``o99`` that is not a member segment raises ``L004``
    (``Output surface reference '<lexeme>' is out of range; expected o0-o7 ...``);
  * a digit run that heads a longer identifier (``o8x``, ``o10_foo``) is one
    ``IDENT`` with no L004, and a member segment after ``DOT`` -- including one
    with comments between the ``.`` and the ref -- is not range-checked.

Stdlib ``unittest`` only; no Blender, no GL, no reference harness, no pytest.
"""
import os
import sys
import unittest

ROOT = os.path.dirname(os.path.dirname(os.path.abspath(__file__)))
sys.path.insert(0, os.path.join(ROOT, "blender"))

from noisemaker_blender.compiler.compile import compile as dsl_compile  # noqa: E402
from noisemaker_blender.compiler.lexer import lex                       # noqa: E402

L003_MSG = "Unterminated comment at line %d col %d"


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


class UnterminatedBlockCommentTests(unittest.TestCase):
    """L003: start location at ``/*``, span to EOF, message carries that location."""

    # (name, source, line, column)
    CASES = (
        ("only the opener", "/*", 1, 1),
        ("opener then text", "/* unclosed", 1, 1),
        ("EOF right after the star", "/* *", 1, 1),
        ("multi-line body", "/* multi\nline", 1, 1),
        ("inside a program", "search synth\nnoise() /* oops", 2, 9),
        ("after a newline", "let x = 1\n  /* y", 2, 3),
        ("after a triple-quoted string", '"""a\nb""" /* x', 2, 6),
        ("two comments, second open", "/*a*//*b", 1, 6),
        ("after a line comment", "// c\n/* y", 2, 1),
        ("no closing slash", "/*a\nb*", 1, 1),
    )

    def test_message_and_location_point_at_the_opener(self):
        for name, source, line, column in self.CASES:
            with self.subTest(name):
                diag = diagnostic_of(source)
                self.assertEqual(diag["code"], "L003")
                self.assertEqual(diag["stage"], "lexer")
                self.assertEqual(diag["severity"], "error")
                self.assertEqual(
                    diag["message"], L003_MSG % (line, column), name
                )
                self.assertEqual(diag["location"], {"line": line, "column": column}, name)

    def test_span_runs_from_the_opener_to_eof(self):
        for name, source, _, _ in self.CASES:
            with self.subTest(name):
                diag = diagnostic_of(source)
                start = source.index("/*", source.rfind("/*"))
                self.assertEqual(diag["span"], {"start": start, "end": len(source)}, name)

    def test_unterminated_comment_discloses_no_tokens(self):
        # The failure happens while scanning, so ``lex`` raises instead of
        # returning the tokens it had already produced.
        for name, source, _, _ in self.CASES:
            with self.subTest(name):
                with self.assertRaises(SyntaxError):
                    lex(source)
                self.assertEqual(diagnostic_of(source)["code"], "L003")

    def test_compile_surfaces_the_same_l003(self):
        try:
            dsl_compile("search synth\nnoise() /* oops")
        except SyntaxError as exc:
            diag = exc.diagnostic
        else:  # pragma: no cover - regression guard
            self.fail("compile() accepted an unterminated block comment")
        self.assertEqual(diag["code"], "L003")
        self.assertEqual(diag["location"], {"line": 2, "column": 9})

    def test_failure_is_deterministic(self):
        for name, source, _, _ in self.CASES:
            with self.subTest(name):
                self.assertEqual(diagnostic_of(source), diagnostic_of(source), name)


class BlockCommentPositionTests(unittest.TestCase):
    """A closed block comment advances line/col across its own newlines."""

    def test_single_line_comment_lexes_as_one_token(self):
        self.assertEqual(lexemes("/*c*/x"), [("COMMENT", "/*c*/"), ("IDENT", "x")])

    def test_multiline_comment_advances_the_line(self):
        self.assertEqual(
            placed("/*a\nb\nc*/ o0"),
            [("COMMENT", "/*a\nb\nc*/", 1, 1), ("OUTPUT_REF", "o0", 3, 5)],
        )

    def test_token_after_a_multiline_comment_on_the_same_line(self):
        self.assertEqual(
            placed("/* a\nb */ x"),
            [("COMMENT", "/* a\nb */", 1, 1), ("IDENT", "x", 2, 6)],
        )

    def test_comment_between_statements_keeps_the_next_line_number(self):
        self.assertEqual(
            placed("/*a\nb*/ x\ny"),
            [
                ("COMMENT", "/*a\nb*/", 1, 1),
                ("IDENT", "x", 2, 5),
                ("IDENT", "y", 3, 1),
            ],
        )

    def test_comment_does_not_glue_adjacent_tokens(self):
        self.assertEqual(
            lexemes("search/*c*/synth"),
            [("SEARCH", "search"), ("COMMENT", "/*c*/"), ("IDENT", "synth")],
        )


class InRangeOutputRefTests(unittest.TestCase):
    """``o0``..``o7`` lex as ``OUTPUT_REF`` with no diagnostic."""

    def test_all_eight_surfaces_lex(self):
        for n in range(8):
            with self.subTest(n):
                self.assertEqual(lexemes("o%d" % n), [("OUTPUT_REF", "o%d" % n)])

    def test_refs_inside_a_write_call(self):
        self.assertEqual(
            lexemes("noise().write(o7)"),
            [
                ("IDENT", "noise"), ("LPAREN", "("), ("RPAREN", ")"),
                ("DOT", "."), ("WRITE", "write"),
                ("LPAREN", "("), ("OUTPUT_REF", "o7"), ("RPAREN", ")"),
            ],
        )


class OutOfRangeOutputRefTests(unittest.TestCase):
    """L004 for a non-member ``o`` ref outside ``o0``-``o7``."""

    def assert_l004(self, source, lexeme, line=1, column=1, start=0):
        diag = diagnostic_of(source)
        self.assertEqual(diag["code"], "L004")
        self.assertEqual(diag["stage"], "lexer")
        self.assertEqual(diag["severity"], "error")
        self.assertEqual(
            diag["message"],
            "Output surface reference '%s' is out of range; "
            "expected o0-o7 at line %d col %d" % (lexeme, line, column),
        )
        self.assertEqual(diag["location"], {"line": line, "column": column})
        self.assertEqual(diag["span"], {"start": start, "end": start + len(lexeme)})

    def test_standalone_out_of_range_refs_raise(self):
        for lexeme in ("o8", "o9", "o10", "o99"):
            with self.subTest(lexeme):
                self.assert_l004(lexeme, lexeme)

    def test_location_and_span_track_the_source_offset(self):
        # ``o10`` starts at offset 12, i.e. column 3 of line 2 (one newline
        # precedes it); span offsets are absolute.
        self.assert_l004("let a = 1\n  o10", "o10", line=2, column=3, start=12)

    def test_write_target_and_read_source_are_checked(self):
        # "noise().write(" is 14 characters, so the ref is at column 15, offset 14.
        self.assert_l004("noise().write(o8)", "o8", column=15, start=14)
        self.assert_l004("noise().write(o99)", "o99", column=15, start=14)

    def test_compile_surfaces_the_same_l004(self):
        try:
            dsl_compile("search synth\nrender(o8)")
        except SyntaxError as exc:
            diag = exc.diagnostic
        else:  # pragma: no cover - regression guard
            self.fail("compile() accepted an out-of-range output reference")
        self.assertEqual(diag["code"], "L004")
        self.assertEqual(diag["location"], {"line": 2, "column": 8})

    def test_digit_run_heading_a_longer_identifier_is_an_ident(self):
        for name in ("o8x", "o10_foo", "o8_custom", "o99z", "o7x"):
            with self.subTest(name):
                self.assertEqual(lexemes(name), [("IDENT", name)], name)

    def test_source_refs_are_not_range_checked(self):
        self.assertEqual(lexemes("s8"), [("SOURCE_REF", "s8")])


class MemberSegmentOutputRefTests(unittest.TestCase):
    """A ref that is a member segment after ``DOT`` is never range-checked."""

    def test_direct_member_segment(self):
        self.assertEqual(lexemes("foo.o8"), [("IDENT", "foo"), ("DOT", "."), ("OUTPUT_REF", "o8")])

    def test_chained_member_segments(self):
        self.assertEqual(
            lexemes("foo.o8.bar.o99"),
            [
                ("IDENT", "foo"), ("DOT", "."), ("OUTPUT_REF", "o8"),
                ("DOT", "."), ("IDENT", "bar"),
                ("DOT", "."), ("OUTPUT_REF", "o99"),
            ],
        )

    def test_block_comment_between_dot_and_ref(self):
        # The ``DOT`` is still the last significant token, so the comment in
        # between must not turn ``o8`` back into a range-checked ref.
        self.assertEqual(
            lexemes("foo./*c*/o8"),
            [("IDENT", "foo"), ("DOT", "."), ("COMMENT", "/*c*/"), ("OUTPUT_REF", "o8")],
        )

    def test_block_comment_with_space_between_dot_and_ref(self):
        self.assertEqual(
            lexemes("foo. /*c*/ o8"),
            [("IDENT", "foo"), ("DOT", "."), ("COMMENT", "/*c*/"), ("OUTPUT_REF", "o8")],
        )

    def test_line_comment_between_dot_and_ref(self):
        self.assertEqual(
            lexemes("foo.//c\no8"),
            [("IDENT", "foo"), ("DOT", "."), ("COMMENT", "//c"), ("OUTPUT_REF", "o8")],
        )

    def test_comment_between_dot_and_ref_after_a_newline(self):
        self.assertEqual(
            lexemes("foo.\n/*c*/\no8"),
            [("IDENT", "foo"), ("DOT", "."), ("COMMENT", "/*c*/"), ("OUTPUT_REF", "o8")],
        )

    def test_real_position_of_the_member_ref_is_kept(self):
        self.assertEqual(placed("foo./*c*/o8")[-1], ("OUTPUT_REF", "o8", 1, 10))

    def test_out_of_range_ref_after_a_comment_on_a_plain_token_still_raises(self):
        # A comment before an ``o8`` that is *not* a member segment changes
        # nothing: L004 is still raised, located at the ref.
        diag = diagnostic_of("/*c*/o8")
        self.assertEqual(diag["code"], "L004")
        self.assertEqual(diag["location"], {"line": 1, "column": 6})
        diag = diagnostic_of("x /*c*/ o8")
        self.assertEqual(diag["code"], "L004")
        self.assertEqual(diag["location"], {"line": 1, "column": 9})

    def test_trailing_comma_before_member_ref_raises(self):
        # Only a ``DOT`` suppresses the check; a ``COMMA`` leaves ``o8`` a
        # top-level ref.
        diag = diagnostic_of("f(a, o8)")
        self.assertEqual(diag["code"], "L004")
        self.assertEqual(diag["location"], {"line": 1, "column": 6})


if __name__ == "__main__":
    unittest.main()
