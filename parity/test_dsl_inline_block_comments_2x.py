#!/usr/bin/env python3
"""Parity tests: inline ``/* ... */`` block comments in the 2.x DSL front end.

Canonical Noisemaker 2.x emits a block comment as its own token, so it separates
surrounding tokens exactly like whitespace does. These tests pin that for the
Python port: comments between adjacent identifiers/keywords/numbers/operators,
between a keyword-argument name and its ``:``, and between ``.`` chain segments
must all compile to the same plan as the whitespace-separated spelling.

stdlib unittest only; no Blender/bpy imports and no pytest.
"""

import copy
import json
import sys
import unittest
from pathlib import Path

sys.path.insert(0, str(Path(__file__).resolve().parents[1] / "blender"))

from noisemaker_blender.compiler import compile as compile_source  # noqa: E402
from noisemaker_blender.compiler import lex  # noqa: E402
from noisemaker_blender.compiler.parser import parse_source  # noqa: E402

PREAMBLE = "search synth\n"

# Keys that describe *where* something appears in the source, not *what* it is,
# plus the trivia the front end attaches to a chain element it saw a comment
# before. Comment placement is not part of the compiled plan.
LOCATION_KEYS = frozenset(
    {"loc", "position", "span", "leadingComments", "trailingComments"}
)


def _strip_locations(value):
    """Deep-copy ``value`` without source-location bookkeeping."""
    if isinstance(value, dict):
        return {
            key: _strip_locations(item)
            for key, item in value.items()
            if key not in LOCATION_KEYS
        }
    if isinstance(value, list):
        return [_strip_locations(item) for item in value]
    return copy.deepcopy(value)


def _plan(source):
    """Normalized plans for ``source``: locations dropped, everything else kept."""
    return _strip_locations(compile_source(PREAMBLE + source + "\n")["plans"])


def _diagnostics(source):
    """(code, message, identifier) per diagnostic; no line/column noise."""
    result = compile_source(PREAMBLE + source + "\n")["diagnostics"]
    return [(d["code"], d["message"], d.get("identifier")) for d in result]


def _parse_error(source):
    """(code, message) for a source the front end refuses to parse, else None.

    Syntax errors are raised, not returned as diagnostics, so every rejection
    assertion goes through this helper instead of ``_diagnostics``.
    """
    try:
        compile_source(source)
    except SyntaxError as exc:  # parser/lexer raise SyntaxError_ (a SyntaxError)
        diagnostic = getattr(exc, "diagnostic", {}) or {}
        return diagnostic.get("code"), str(exc).split(" at line")[0], diagnostic.get("location")
    return None


def _token_rows(source):
    """(type, lexeme) per token, excluding the stream-terminating EOF token."""
    return [
        (tok["type"], tok["lexeme"])
        for tok in lex(source)
        if tok["type"] != "EOF"
    ]


class CommentSeparatesAdjacentTokens(unittest.TestCase):
    """A comment must never glue two neighbouring tokens into one."""

    def test_keyword_and_namespace_stay_separate(self):
        self.assertEqual(
            [("SEARCH", "search"), ("COMMENT", "/*c*/"), ("IDENT", "synth")],
            _token_rows("search/*c*/synth"),
        )

    def test_let_name_equals_and_value_stay_separate(self):
        self.assertEqual(
            [
                ("LET", "let"),
                ("COMMENT", "/*c*/"),
                ("IDENT", "a"),
                ("COMMENT", "/*c*/"),
                ("EQUAL", "="),
                ("COMMENT", "/*c*/"),
                ("NUMBER", "1"),
            ],
            _token_rows("let/*c*/a/*c*/=/*c*/1"),
        )

    def test_two_identifiers_do_not_merge(self):
        self.assertEqual(
            [("IDENT", "x"), ("COMMENT", "/*c*/"), ("IDENT", "y")],
            _token_rows("x/*c*/y"),
        )

    def test_two_numbers_do_not_merge(self):
        self.assertEqual(
            [("NUMBER", "1"), ("COMMENT", "/*c*/"), ("NUMBER", "2")],
            _token_rows("1/*c*/2"),
        )

    def test_operator_after_number_is_still_an_operator(self):
        self.assertEqual(
            [("NUMBER", "1"), ("COMMENT", "/*c*/"), ("PLUS", "+"), ("NUMBER", "2")],
            _token_rows("1/*c*/+2"),
        )


class CommentInsideCallSyntaxCompiles(unittest.TestCase):
    """Comments in call syntax must compile exactly like whitespace."""

    def test_comments_everywhere_inside_a_keyword_call(self):
        for spelling in (
            "noise(octaves : 2).write(o0)",
            "noise(octaves/*c*/: 2).write(o0)",
            "noise(/*c*/octaves: 2).write(o0)",
            "noise(/*c*/octaves/*c*/:/*c*/2/*c*/).write(o0)",
        ):
            with self.subTest(spelling=spelling):
                self.assertEqual([], _diagnostics(spelling))
                self.assertEqual(_plan("noise(octaves : 2).write(o0)"), _plan(spelling))

    def test_comment_between_kwarg_name_and_colon_is_a_keyword_argument(self):
        # Recognised as the kwarg 'octaves' (not a positional float argument).
        effect = _plan("noise(octaves/*c*/: 2).write(o0)")[0]["chain"][0]
        self.assertEqual("synth.noise", effect["op"])
        self.assertEqual(2, effect["args"]["octaves"])

    def test_comments_between_chain_dot_segments(self):
        reference = "noise() . write(o0)"
        for spelling in (
            "noise()/*c*/./*c*/write(o0)",
            "noise()/**/.write(o0)",
            "noise()./*x*/write(o0)",
        ):
            with self.subTest(spelling=spelling):
                self.assertEqual([], _diagnostics(spelling))
                self.assertEqual(_plan(reference), _plan(spelling))


class CommentIsNotNested(unittest.TestCase):
    """``/* a /* b */`` ends at the first ``*/``; a stray ``*/`` is a hard error."""

    def test_comment_closes_at_first_terminator(self):
        self.assertEqual(
            [
                ("COMMENT", "/* a /* b */"),
                ("IDENT", "y"),
                ("STAR", "*"),
                ("SLASH", "/"),
            ],
            _token_rows("/* a /* b */y*/"),
        )

    def test_stray_terminator_is_a_deterministic_error(self):
        for source in ("*/", PREAMBLE + "noise().write(o0)\n*/"):
            with self.subTest(source=source):
                outcomes = []
                for _ in range(3):
                    try:
                        compile_source(source)
                    except SyntaxError as exc:
                        diagnostic = getattr(exc, "diagnostic", {})
                        location = diagnostic.get("location") or {}
                        span = diagnostic.get("span") or {}
                        outcomes.append(
                            (diagnostic.get("code"),
                             str(exc).split(" at line")[0],
                             location.get("line"),
                             location.get("column"),
                             span.get("start"),
                             span.get("end"))
                        )
                self.assertEqual(1, len(set(outcomes)), outcomes)
                self.assertEqual("P001", outcomes[0][0])
                self.assertIsNotNone(outcomes[0][2], outcomes)
                self.assertIsNotNone(outcomes[0][3], outcomes)

    def test_unclosed_block_comment_keeps_its_lexer_diagnostic(self):
        with self.assertRaises(SyntaxError) as ctx:
            compile_source(PREAMBLE + "noise() /*c\n")
        diagnostic = getattr(ctx.exception, "diagnostic", {})
        self.assertEqual("L003", diagnostic.get("code"))
        self.assertIn("Unterminated comment", diagnostic.get("message", ""))


class CommentAtSearchDirectiveCompiles(unittest.TestCase):
    """The search directive collects comments, so they are pure trivia there."""

    def _plans(self, source):
        return _strip_locations(compile_source(source)["plans"])

    def test_comment_between_search_and_namespace(self):
        self.assertIsNone(_parse_error("search/*c*/synth\nnoise().write(o0)\n"))
        self.assertEqual(
            self._plans("search synth\nnoise().write(o0)\n"),
            self._plans("search/*c*/synth\nnoise().write(o0)\n"),
        )
        self.assertEqual(
            ["synth"],
            compile_source("search/*c*/synth\nnoise().write(o0)\n")["searchNamespaces"],
        )

    def test_comments_around_search_commas(self):
        reference = "search synth , filter\nnoise().write(o0)\n"
        for spelling in (
            "search synth/*c*/,/*c*/filter\nnoise().write(o0)\n",
            "search/*c*/synth/*c*/,/*c*/filter\nnoise().write(o0)\n",
            "search synth,/*c*/filter/*c*/\nnoise().write(o0)\n",
        ):
            with self.subTest(spelling=spelling):
                self.assertIsNone(_parse_error(spelling))
                self.assertEqual(self._plans(reference), self._plans(spelling))
                self.assertEqual(
                    ["synth", "filter"], compile_source(spelling)["searchNamespaces"]
                )

    def test_search_comment_does_not_swallow_the_next_statement(self):
        # Comments after the directive still belong to the following statement.
        plans = compile_source("search synth/*c*/\nnoise().write(o0)\n")["plans"]
        self.assertEqual(["/*c*/"], plans[0]["leadingComments"])
        self.assertEqual(
            self._plans("search synth\nnoise().write(o0)\n"),
            _strip_locations(plans),
        )


class CommentBeforeSubchainValueCompiles(unittest.TestCase):
    """A comment after ``:`` must behave like the space in ``name: "a"``."""

    def test_comment_between_colon_and_name_value(self):
        reference = 'noise().subchain(name: "a") {.noise()}.write(o0)'
        for spelling in (
            'noise().subchain(name:/*c*/"a") {.noise()}.write(o0)',
            'noise().subchain(name/*c*/:/*c*/"a"/*c*/) {.noise()}.write(o0)',
        ):
            with self.subTest(spelling=spelling):
                self.assertIsNone(_parse_error(PREAMBLE + spelling + "\n"))
                self.assertEqual(_plan(reference), _plan(spelling))

    def test_comment_after_colon_in_every_subchain_argument(self):
        reference = 'noise().subchain(name: "a", id: "b") {.noise()}.write(o0)'
        spelling = 'noise().subchain(name:/*c*/"a", id:/*c*/"b") {.noise()}.write(o0)'
        self.assertIsNone(_parse_error(PREAMBLE + spelling + "\n"))
        self.assertEqual(_plan(reference), _plan(spelling))

    def test_non_string_after_comment_is_still_rejected(self):
        # Skipping the comment must not turn a missing value into a silent one.
        error = _parse_error(
            PREAMBLE + "noise().subchain(name:/*c*/id: \"b\") {.noise()}.write(o0)\n"
        )
        self.assertIsNotNone(error)
        self.assertEqual("P006", error[0])


class CommentIsNotTriviaAtWriteAndLet(unittest.TestCase):
    """Canonical ``expect()`` does not skip comments; these sites reject them.

    ``expect`` matches the very next token, so a block comment before ``)`` /
    ``,`` / ``=`` is a hard error there even though the space-separated spelling
    compiles. These pin the asymmetry so the port is never "fixed" into
    accepting something the reference rejects.
    """

    def test_comment_before_write_close_paren_is_rejected(self):
        self.assertIsNone(_parse_error(PREAMBLE + "noise().write(o0 )\n"))
        for source in (
            "noise().write(o0/*c*/)",
            'noise().write(o0/*c*/, _id: "x")',
        ):
            with self.subTest(source=source):
                error = _parse_error(PREAMBLE + source + "\n")
                self.assertIsNotNone(error, source)
                self.assertEqual("P002", error[0])

    def test_comment_inside_write_id_argument_keeps_canonical_shape(self):
        # ``_id`` is only recognised when IDENT ':' sit adjacent, exactly as the
        # canonical lookahead requires; a comment may not stand between them even
        # though the value side is parsed by an expression rule.
        self.assertIsNone(_parse_error(PREAMBLE + 'noise().write(o0, _id: "x")\n'))
        for source in (
            'noise().write(o0, _id /*c*/: "x")',
            'noise().write(o0,/*c*/_id: "x")',
        ):
            with self.subTest(source=source):
                error = _parse_error(PREAMBLE + source + "\n")
                self.assertIsNotNone(error, source)
                self.assertEqual("P002", error[0])

    def test_comment_before_write3d_comma_is_rejected(self):
        self.assertIsNone(_parse_error(PREAMBLE + "noise().write3d(vol0 , geo0)\n"))
        error = _parse_error(PREAMBLE + "noise().write3d(vol0/*c*/, geo0)\n")
        self.assertIsNotNone(error)
        self.assertEqual("P001", error[0])

    def test_comments_inside_let_are_rejected(self):
        self.assertIsNone(_parse_error(PREAMBLE + "let a = 1\n"))
        for source in (
            "let/*c*/a/*c*/=/*c*/1",
            "let a =/*c*/1",
            "let a/*c*/ = 1",
        ):
            with self.subTest(source=source):
                error = _parse_error(PREAMBLE + source + "\n")
                self.assertIsNotNone(error, source)
                self.assertEqual("P001", error[0])

    def test_let_rejection_is_deterministic(self):
        outcomes = {
            (error[0], error[1]) for error in (
                _parse_error(PREAMBLE + "let/*c*/a/*c*/=/*c*/1\n") for _ in range(3)
            )
        }
        self.assertEqual(1, len(outcomes), outcomes)
        self.assertEqual(("P001", "Expected identifier"), outcomes.pop())


class CommentAfterWriteIdColonIsTrivia(unittest.TestCase):
    """``parseWriteId`` is strict only up to ``:``; the value is ``parseKwarg``.

    Canonical ``parseWriteId`` requires ``,`` ``_id`` ``:`` adjacent and then hands
    the value to ``parseKwarg``, which collects comments before it. A comment
    *before* ``:`` therefore stays a P002, while one *after* ``:`` is trivia.
    """

    def _write_nodes(self, source):
        ast = parse_source(PREAMBLE + source + "\n")
        return [
            (node["type"], node["_id"]["value"])
            for plan in ast["plans"]
            for node in plan["chain"]
            if node["type"] in ("Write", "Write3D")
        ]

    def test_comment_after_colon_separates_like_whitespace(self):
        expected = [("Write", "x")]
        self.assertEqual(expected, self._write_nodes('noise().write(o0, _id:/*c*/"x")'))
        self.assertEqual(
            [("Write3D", "x")],
            self._write_nodes('noise().write3d(vol0, geo0, _id:/*c*/"x")'),
        )
        self.assertEqual(
            self._write_nodes('noise().write(o0, _id: "x")'),
            self._write_nodes('noise().write(o0, _id:/*c*/"x")'),
        )
        self.assertEqual(
            _plan('noise().write(o0, _id: "x")'),
            _plan('noise().write(o0, _id:/*c*/"x")'),
        )

    def test_comment_before_colon_keeps_strict_adjacency(self):
        for source in (
            'noise().write(o0, _id/*c*/:"x")',
            'noise().write3d(vol0, geo0, _id/*c*/:"x")',
            'noise().write(o0,/*c*/_id:"x")',
        ):
            with self.subTest(source=source):
                error = _parse_error(PREAMBLE + source + "\n")
                self.assertIsNotNone(error, source)
                self.assertEqual("P002", error[0])


class CommentInsideSubchainArguments(unittest.TestCase):
    """Subchain argument scanning must treat comments as trivia, not syntax."""

    REFERENCE = 'noise().subchain(name: "a" id: "b") {.noise()}.write(o0)'

    def test_comment_between_subchain_arguments_is_a_missing_comma(self):
        # The no-comma spelling is already a tolerated P010 warning; a comment
        # standing in for that whitespace must not escalate it to a hard error.
        def shape(source):
            # Message text embeds a source column, which moves with the comment.
            return [(code, None) for code, _msg, _ident in _diagnostics(source)]

        for spelling in (
            'noise().subchain(name: "a"/*c*/id: "b") {.noise()}.write(o0)',
            'noise().subchain(name: "a" /*c*/ id: "b") {.noise()}.write(o0)',
        ):
            with self.subTest(spelling=spelling):
                self.assertEqual(shape(self.REFERENCE), shape(spelling))
                self.assertEqual(
                    [("P010", None)], shape(spelling)
                )
                self.assertEqual(_plan(self.REFERENCE), _plan(spelling))

    def test_comments_around_subchain_commas_and_colons(self):
        reference = 'noise().subchain(name: "a", id: "b") {.noise()}.write(o0)'
        spelling = 'noise().subchain(name/*c*/:"a"/*c*/,/*c*/id/*c*/:"b") {.noise()}.write(o0)'
        self.assertEqual([], _diagnostics(spelling))
        self.assertEqual(_plan(reference), _plan(spelling))

    def test_comment_before_subchain_close_paren(self):
        reference = 'noise().subchain("a") {.noise()}.write(o0)'
        spelling = 'noise().subchain("a"/*c*/) {.noise()}.write(o0)'
        self.assertEqual(_diagnostics(reference), _diagnostics(spelling))
        self.assertEqual(_plan(reference), _plan(spelling))


if __name__ == "__main__":
    unittest.main()
