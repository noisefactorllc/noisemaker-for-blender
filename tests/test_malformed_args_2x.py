"""Malformed argument lists in the 2.x DSL parser: dangling values and commas.

The reference grammar (``reference/01-dsl-frontend.md`` §4.2 / rule 13) builds a
call's argument list with:

  * ``parseKwarg``: after ``expect COLON``, if the next token is not in
    ``exprStartTokens`` it throws ``"Expected expression after '='"``;
  * a ``while COMMA`` loop that ``advance()``s one comma and then either breaks
    on ``RPAREN`` (trailing comma is legal) or parses the next argument.

So the guarantees pinned here are the ones a caller can rely on:

  * a keyword with no value (``noise(scale:)``, ``noise(scale:, octaves: 2)``)
    fails loudly at the offending token, never as ``scale=undefined``;
  * a leading, empty (``noise(,1)`` / ``noise(,)``) or doubled
    (``noise(1,,2)``) comma fails on the *second* comma, never by silently
    collapsing to a shorter argument list;
  * a trailing comma before ``)`` is accepted, including after a comment, and
    drops nothing from the argument list;
  * every rejection is a deterministic raw ``SyntaxError`` subclass carrying a
    ``P001`` diagnostic with a 1-based line/column -- no hang, no leaked
    ``IndexError`` / ``AttributeError``, and a second parse of the same source
    reports the identical error.

Stdlib ``unittest`` only; no Blender, no GL, no reference harness.
"""
import os
import sys
import unittest

ROOT = os.path.dirname(os.path.dirname(os.path.abspath(__file__)))
sys.path.insert(0, os.path.join(ROOT, "blender"))

from noisemaker_blender.compiler.lexer import lex              # noqa: E402
from noisemaker_blender.compiler.parser import parse          # noqa: E402

SyntaxError_ = SyntaxError


def prog(call):
    """A minimal well-formed program whose first chain element is ``call``."""
    return "search synth\n%s.write(o0)\nrender(o0)\n" % call


def parse_call(call):
    ast = parse(lex(prog(call)))
    return ast["plans"][0]["chain"][0]


class MalformedArgMixin(unittest.TestCase):
    def assert_rejected(self, call, column, line=2):
        """Parse ``call`` twice: identical P001 diagnostic, offending column."""
        seen = []
        for _ in range(2):
            with self.assertRaises(SyntaxError_) as ctx:
                parse(lex(prog(call)))
            diag = ctx.exception.diagnostic
            self.assertEqual(diag["code"], "P001", call)
            self.assertEqual(diag["location"], {"line": line, "column": column}, call)
            seen.append((diag["message"], diag["location"]))
        self.assertEqual(seen[0], seen[1], "%s must fail the same way twice" % call)


class MissingArgValueTests(MalformedArgMixin):
    """``noise(scale:)`` -- colon with no expression after it."""

    def test_value_missing_before_closing_paren(self):
        self.assert_rejected("noise(scale:)", 13)

    def test_value_missing_before_next_kwarg(self):
        self.assert_rejected("noise(scale:, octaves: 2)", 13)

    def test_value_missing_before_trailing_comma(self):
        self.assert_rejected("noise(scale: 1, octaves:,)", 25)

    def test_message_points_at_the_missing_expression(self):
        with self.assertRaises(SyntaxError_) as ctx:
            parse(lex(prog("noise(scale:)")))
        self.assertIn("Expected expression after '='", str(ctx.exception))

    def test_no_undefined_value_is_ever_built(self):
        # The failure must happen while parsing, not survive as ``scale=None``.
        ast_holder = []
        with self.assertRaises(SyntaxError_):
            ast_holder.append(parse(lex(prog("noise(scale:)"))))
        self.assertEqual(ast_holder, [])

    def test_other_special_forms_fail_the_same_way(self):
        for call, column in (("read(tex:)", 10), ("from(a:)", 8), ("blur(radius:)", 13)):
            self.assert_rejected(call, column)


class EmptyAndDoubleCommaTests(MalformedArgMixin):
    """``,`` at the start of a list or doubled between arguments."""

    def test_leading_comma_then_value(self):
        self.assert_rejected("noise(,1)", 7)

    def test_lone_comma_in_empty_list(self):
        self.assert_rejected("noise(,)", 7)

    def test_double_comma_between_positionals(self):
        self.assert_rejected("noise(1,,2)", 9)

    def test_double_comma_with_whitespace_between(self):
        self.assert_rejected("noise(1, ,2)", 10)

    def test_double_comma_between_kwargs(self):
        self.assert_rejected("blur(radius: 1,, scale: 2)", 16)

    def test_double_comma_between_kwargs_after_colon_form(self):
        self.assert_rejected("noise(scale: 1,,octaves: 2)", 16)

    def test_double_comma_is_never_collapsed_into_a_shorter_list(self):
        # ``noise(1,,2)`` must not parse as ``noise(1, 2)``.
        with self.assertRaises(SyntaxError_):
            parse(lex(prog("noise(1,,2)")))


class TrailingCommaTests(unittest.TestCase):
    """Rule 13: a trailing comma before ``)`` is allowed and drops nothing."""

    def test_trailing_comma_after_kwarg(self):
        call = parse_call("noise(scale: 1,)")
        self.assertEqual(sorted(call["kwargs"]), ["scale"])
        self.assertEqual(call["args"], [])

    def test_trailing_comma_after_two_kwargs(self):
        call = parse_call("noise(scale: 1, octaves: 2,)")
        self.assertEqual(sorted(call["kwargs"]), ["octaves", "scale"])

    def test_trailing_comma_after_positionals(self):
        call = parse_call("noise(1,2,)")
        self.assertEqual([a["value"] for a in call["args"]], [1, 2])

    def test_trailing_comma_after_comment_newline(self):
        call = parse_call("noise(scale: 1, // note\n)")
        self.assertEqual(sorted(call["kwargs"]), ["scale"])

    def test_trailing_comma_multiline(self):
        call = parse_call("noise(\n  scale: 1,\n  octaves: 2,\n)")
        self.assertEqual(sorted(call["kwargs"]), ["octaves", "scale"])

    def test_empty_multi_space_list_still_accepted(self):
        call = parse_call("noise( )")
        self.assertEqual((call["args"], call.get("kwargs", {})), ([], {}))


class NoLeakTests(unittest.TestCase):
    """Rejections must be parser diagnostics, never interpreter exceptions."""

    SUBJECTS = (
        "noise(scale:)",
        "noise(scale:, octaves: 2)",
        "noise(,)",
        "noise(,1)",
        "noise(1,,2)",
        "noise(1, ,2)",
        "noise(scale: 1,,)",
    )

    def test_only_syntax_error_escapes(self):
        for call in self.SUBJECTS:
            try:
                parse(lex(prog(call)))
            except SyntaxError_:
                continue
            except Exception as exc:  # pragma: no cover - regression guard
                self.fail("%s raised %s, not SyntaxError" % (call, type(exc).__name__))
            else:
                self.fail("%s parsed without an error" % call)

    def test_unterminated_list_reports_closing_paren(self):
        with self.assertRaises(SyntaxError_) as ctx:
            parse(lex(prog("noise(1,2")))
        self.assertEqual(ctx.exception.diagnostic["code"], "P002")


if __name__ == "__main__":
    unittest.main()
