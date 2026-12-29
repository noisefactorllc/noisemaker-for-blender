"""``#hex`` colour literal lengths and L001 diagnostics in the 2.x DSL lexer.

Pinned to the canonical 2.x reference lexer (``shaders/src/lang/lexer.js``, rule 11):
``#`` starts a HEX colour token only when the hex run is exactly 3, 6 or 8 digits
(lexeme length 4/7/9 including ``#``) and is not followed by an identifier
character. Everything else -- a short/long hex run, a non-hex character, or a bare
``#`` -- fails as a whole with L001 ``Unexpected character '#'`` anchored at the
``#``.

Stdlib ``unittest`` only; no Blender, no reference harness.
"""
import os
import sys
import unittest

ROOT = os.path.dirname(os.path.dirname(os.path.abspath(__file__)))
sys.path.insert(0, os.path.join(ROOT, "blender"))

from noisemaker_blender.compiler.lexer import lex  # noqa: E402

VALID = ("#abc", "#000", "#fff", "#a1b2c3", "#11223344")
INVALID_LENGTHS = ("#12", "#1234", "#12345", "#1234567", "#123456789")
NON_HEX = ("#ggg", "#12g4", "#abcgz")
BARE = ("#",)


def hex_tokens(src):
    return [t for t in lex(src) if t["type"] == "HEX"]


def diagnostic(src):
    try:
        lex(src)
    except SyntaxError as exc:
        return getattr(exc, "diagnostic", None)
    return None


class ValidHexLengths(unittest.TestCase):
    def test_each_valid_literal_is_one_hex_token(self):
        for literal in VALID:
            with self.subTest(literal=literal):
                tokens = lex(literal)
                self.assertEqual([t["type"] for t in tokens], ["HEX", "EOF"])
                self.assertEqual(tokens[0]["lexeme"], literal)

    def test_valid_lengths_are_strictly_three_six_and_eight_digits(self):
        for literal in VALID:
            with self.subTest(literal=literal):
                self.assertIn(len(literal) - 1, (3, 6, 8))

    def test_uppercase_and_mixed_case_kept_verbatim(self):
        for literal in ("#ABC", "#FFF", "#A1b2C3", "#AbCdEf12", "#11223344"):
            with self.subTest(literal=literal):
                [token] = hex_tokens(literal)
                self.assertEqual(token["lexeme"], literal)

    def test_hex_token_carries_accurate_line_and_column(self):
        for literal, source, line, col in (
            ("#abc", "#abc", 1, 1),
            ("#a1b2c3", "  #a1b2c3", 1, 3),
            ("#11223344", "\n #11223344", 2, 2),
        ):
            with self.subTest(literal=literal):
                [token] = hex_tokens(source)
                self.assertEqual(token["lexeme"], literal)
                self.assertEqual((token["line"], token["col"]), (line, col))
                self.assertEqual(
                    token["col"] + len(literal), lex(source)[-1]["col"]
                )

    def test_hex_token_end_position_is_after_the_last_digit(self):
        source = "  #11223344 rest"
        [token] = hex_tokens(source)
        end = source.index("#") + len("#11223344")
        self.assertEqual(token.position["end"], end)
        self.assertEqual(token.position["start"], source.index("#"))


class InvalidHexDiagnostics(unittest.TestCase):
    def assert_l001_at_hash(self, source, offset):
        diag = diagnostic(source)
        self.assertIsNotNone(diag, "expected an L001 failure for %r" % source)
        self.assertEqual(diag["code"], "L001")
        self.assertEqual(diag["stage"], "lexer")
        self.assertEqual(diag["severity"], "error")
        self.assertEqual(diag["message"], "Unexpected character '#' at line %d col %d"
                         % (diag["location"]["line"], diag["location"]["column"]))
        self.assertEqual(diag["span"], {"start": offset, "end": offset + 1})
        return diag

    def test_short_and_long_hex_runs_fail(self):
        for literal in INVALID_LENGTHS:
            with self.subTest(literal=literal):
                self.assertEqual(hex_tokens_safe(literal), [])
                diag = self.assert_l001_at_hash(literal, 0)
                self.assertEqual(diag["location"], {"line": 1, "column": 1})

    def test_non_hex_characters_fail(self):
        for literal in NON_HEX:
            with self.subTest(literal=literal):
                self.assertEqual(hex_tokens_safe(literal), [])
                self.assert_l001_at_hash(literal, 0)

    def test_bare_hash_fails(self):
        for literal in BARE:
            with self.subTest(literal=literal):
                self.assertEqual(hex_tokens_safe(literal), [])
                self.assert_l001_at_hash(literal, 0)

    def test_failure_location_points_at_the_hash_not_the_run(self):
        source = "solid(color: #12345)"
        diag = self.assert_l001_at_hash(source, source.index("#"))
        self.assertEqual(diag["location"], {"line": 1, "column": 14})

    def test_multiline_program_reports_the_hash_line(self):
        source = "search synth\nsolid(color: #ggg)\nrender(o0)\n"
        diag = self.assert_l001_at_hash(source, source.index("#"))
        self.assertEqual(diag["location"], {"line": 2, "column": 14})

    def test_no_partial_hex_precedes_the_failure(self):
        # '#123g' must not yield HEX '#123' + IDENT 'g'.
        for literal in ("#123g", "#123_", "#12345678g"):
            with self.subTest(literal=literal):
                self.assertEqual(hex_tokens_safe(literal), [])

    def test_tab_before_hash_counts_one_column(self):
        [token] = hex_tokens("\t#abc")
        self.assertEqual((token["line"], token["col"]), (1, 2))


class HexInsideCallArguments(unittest.TestCase):
    def test_six_digit_hex_between_punctuation(self):
        source = "solid(color: #a1b2c3)"
        self.assertEqual(
            [(t["type"], t["lexeme"], t["col"]) for t in lex(source)[:-1]],
            [
                ("IDENT", "solid", 1),
                ("LPAREN", "(", 6),
                ("IDENT", "color", 7),
                ("COLON", ":", 12),
                ("HEX", "#a1b2c3", 14),
                ("RPAREN", ")", 21),
            ],
        )

    def test_eight_digit_hex_between_punctuation(self):
        source = "solid(color: #11223344)"
        self.assertEqual(
            [(t["type"], t["lexeme"], t["col"]) for t in lex(source)[:-1]],
            [
                ("IDENT", "solid", 1),
                ("LPAREN", "(", 6),
                ("IDENT", "color", 7),
                ("COLON", ":", 12),
                ("HEX", "#11223344", 14),
                ("RPAREN", ")", 23),
            ],
        )

    def test_hex_in_full_program_keeps_its_own_line_and_column(self):
        source = "search synth\nsolid(color: #a1b2c3).write(o0)\nrender(o0)\n"
        [token] = hex_tokens(source)
        self.assertEqual((token["lexeme"], token["line"], token["col"]),
                         ("#a1b2c3", 2, 14))
        self.assertEqual(
            source[token.position["start"]:token.position["end"]], token["lexeme"]
        )


def hex_tokens_safe(src):
    """HEX tokens for a source that may raise; [] when lexing fails."""
    try:
        return hex_tokens(src)
    except SyntaxError:
        return []


if __name__ == "__main__":
    unittest.main()
