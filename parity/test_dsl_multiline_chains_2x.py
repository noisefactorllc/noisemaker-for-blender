#!/usr/bin/env python3
"""Parity tests: multiline call chains in the 2.x DSL front end.

Canonical Noisemaker 2.x (shaders/src/lang/parser.js, mirrored by
``reference/01-dsl-frontend.md`` §4.1) breaks a chain only when the *next*
token is not ``DOT``: ``parseChain`` collects leading comments, peeks for
``.``, and restores the cursor when it is absent. Newlines are whitespace at the
token level, so a chain may be split anywhere a dot can legally appear:

* leading dot   ``noise()\\n  .posterize()\\n  .write(o0)``
* trailing dot  ``noise().\\n  posterize().\\n  write(o0)``
* either dot with line/block comments in between
* multiline argument lists, including CRLF (``\\r\\n``) line endings

Every spelling must produce one chain plan whose AST equals the single-line
chain, with line numbers that follow the physical source.

stdlib unittest only; no pytest, no Blender/bpy imports.
"""

import copy
import sys
import unittest
from pathlib import Path

sys.path.insert(0, str(Path(__file__).resolve().parents[1] / "blender"))

from noisemaker_blender.compiler import compile as compile_source  # noqa: E402
from noisemaker_blender.compiler.parser import parse_source  # noqa: E402

PREAMBLE = "search synth\n"

# Keys that record *where* something sits, not *what* it is. Comment trivia is
# attached to chain nodes by position, so it is dropped too.
LOCATION_KEYS = frozenset(
    {"loc", "position", "span", "leadingComments", "trailingComments"}
)

SINGLE = "noise().gradient().write(o0)"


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


def _ast(source, newline="\n"):
    """Parse ``source`` (newline-normalized) into the raw Program AST."""
    return parse_source(PREAMBLE + source.replace("\n", newline) + newline)


def _compile(source, newline="\n"):
    """Compile ``source`` (newline-normalized) to effect plans + diagnostics."""
    return compile_source(PREAMBLE + source.replace("\n", newline) + newline)


def _plans(source, newline="\n"):
    return _strip_locations(_ast(source, newline)["plans"])


def _chain(source, newline="\n"):
    """The single chain of ``source``; fails loudly if it is not exactly one."""
    return _ast(source, newline)["plans"][0]["chain"]


def _shapes(chain):
    """(type, name) per chain node, so a wrong node order is visible."""
    return [(node.get("type"), node.get("name")) for node in chain]


class ChainSplitAcrossNewlinesIsOneChain(unittest.TestCase):
    """Leading-dot and trailing-dot spellings equal the single-line chain."""

    def test_leading_dot_chain(self):
        reference = _plans(SINGLE)
        for spelling in (
            "noise()\n  .gradient()\n  .write(o0)",
            "noise()\n.gradient()\n.write(o0)",
            "noise()\n\n\n.gradient()\n\n.write(o0)",
            "noise()\n\t.gradient()\n\t.write(o0)",
            "noise()\n . gradient()\n . write(o0)",
        ):
            with self.subTest(spelling=spelling):
                self.assertEqual(reference, _plans(spelling))

    def test_trailing_dot_chain(self):
        reference = _plans(SINGLE)
        for spelling in (
            "noise().\n  gradient().\n  write(o0)",
            "noise().\n\ngradient().\n\nwrite(o0)",
            "noise().\n  gradient().\n  write(o0)",
        ):
            with self.subTest(spelling=spelling):
                self.assertEqual(reference, _plans(spelling))

    def test_mixed_leading_and_trailing_dots(self):
        reference = _plans(SINGLE)
        for spelling in (
            "noise().\n  gradient()\n  .write(o0)",
            "noise()\n  .gradient().\n  write(o0)",
            "noise() .\n gradient() .\n write(o0)",
        ):
            with self.subTest(spelling=spelling):
                self.assertEqual(reference, _plans(spelling))

    def test_chain_is_one_plan_with_three_nodes(self):
        for spelling in (
            SINGLE,
            "noise()\n  .gradient()\n  .write(o0)",
            "noise().\n  gradient().\n  write(o0)",
        ):
            with self.subTest(spelling=spelling):
                program = _compile(spelling)
                self.assertEqual([], program["diagnostics"])
                self.assertEqual(1, len(program["plans"]))
                # ``compile`` rewrites calls to ``{op, args, …}``; the raw
                # parser AST is what carries ``type``/``name``.
                self.assertEqual(
                    [("Call", "noise"), ("Call", "gradient"), ("Write", None)],
                    _shapes(_chain(spelling)),
                )


class CommentsBetweenChainSteps(unittest.TestCase):
    """Line and block comments between steps must not split the chain."""

    def test_line_comment_between_steps(self):
        for spelling in (
            "noise()\n  // mid\n  .gradient()\n  .write(o0)",
            "noise() // mid\n  .gradient() // tail\n  .write(o0)",
            "noise().\n  // mid\n  gradient().\n  write(o0)",
        ):
            with self.subTest(spelling=spelling):
                self.assertEqual(_plans(SINGLE), _plans(spelling))

    def test_block_comment_between_steps(self):
        for spelling in (
            "noise()\n  /* block */\n  .gradient()\n  .write(o0)",
            "noise(). /* mid */ gradient(). /* tail */ write(o0)",
            "noise()\n/* a\nb */\n.gradient()\n.write(o0)",
        ):
            with self.subTest(spelling=spelling):
                self.assertEqual(_plans(SINGLE), _plans(spelling))

    def test_mixed_comment_styles_between_steps(self):
        self.assertEqual(
            _plans(SINGLE),
            _plans("noise()\n  // mid\n  .gradient()\n  /* block */\n  .write(o0)"),
        )
        self.assertEqual(
            _plans(SINGLE),
            _plans("noise().\n  // mid\n  gradient().\n  /* block */\n  write(o0)"),
        )

    def test_dot_inside_comment_is_not_a_chain_step(self):
        # Comment bodies are trivia, not tokens, so a '.' written inside a
        # comment must not be mistaken for a continuation dot.
        self.assertEqual(
            _plans(SINGLE),
            _plans("noise()\n  // .blur()\n  .gradient()\n  .write(o0)"),
        )
        self.assertEqual(
            _plans(SINGLE),
            _plans("noise() /* .blur() */ .gradient() /* .x() */ .write(o0)"),
        )

    def test_comment_only_tail_after_trailing_dot_is_rejected(self):
        # A dangling dot before only comments/newlines has no chain step.
        for source in ("noise().\n  // tail", "noise().\n  /* tail */"):
            with self.subTest(source=source):
                with self.assertRaises(SyntaxError) as ctx:
                    _ast(source)
                self.assertEqual(
                    "P001", getattr(ctx.exception, "diagnostic", {}).get("code")
                )


class MultilineArgumentsWithMultilineChain(unittest.TestCase):
    """Argument lists split across lines keep the chain in one plan."""

    REFERENCE = "noise(octaves: 4, scaleX: 50).gradient().write(o0)"

    def test_keyword_arguments_split_across_lines(self):
        for spelling in (
            "noise(octaves: 4,\n  scaleX: 50)\n  .gradient()\n  .write(o0)",
            "noise(\n  octaves: 4,\n  scaleX: 50,\n)\n  .gradient()\n  .write(o0)",
            "noise(octaves: 4, /* c */\n  scaleX: 50)\n  .gradient()\n  .write(o0)",
        ):
            with self.subTest(spelling=spelling):
                self.assertEqual(_plans(self.REFERENCE), _plans(spelling))

    def test_trailing_dot_after_multiline_arguments(self):
        self.assertEqual(
            _plans(self.REFERENCE),
            _plans("noise(octaves: 4,\n  scaleX: 50).\n  gradient().\n  write(o0)"),
        )

    def test_positional_arguments_split_across_lines(self):
        self.assertEqual(
            _plans("noise(4, 50).gradient().write(o0)"),
            _plans("noise(4,\n  50)\n  .gradient()\n  .write(o0)"),
        )

    def test_write_arguments_split_across_lines(self):
        self.assertEqual(
            _plans(SINGLE),
            _plans("noise()\n  .gradient()\n  .write(\n    o0\n  )"),
        )


class CrlfLineEndings(unittest.TestCase):
    """CRLF is whitespace + newline, so it must behave like LF throughout."""

    def test_leading_dot_chain_with_crlf(self):
        for spelling in (
            "noise()\n  .gradient()\n  .write(o0)",
            "noise()\n.gradient()\n.write(o0)",
        ):
            with self.subTest(spelling=spelling):
                self.assertEqual(_plans(spelling), _plans(spelling, newline="\r\n"))

    def test_trailing_dot_chain_with_crlf(self):
        spelling = "noise().\n  gradient().\n  write(o0)"
        self.assertEqual(_plans(spelling), _plans(spelling, newline="\r\n"))

    def test_comments_between_steps_with_crlf(self):
        spelling = "noise()\n  // mid\n  .gradient()\n  /* block */\n  .write(o0)"
        self.assertEqual(_plans(spelling), _plans(spelling, newline="\r\n"))

    def test_multiline_arguments_and_chain_with_crlf(self):
        spelling = "noise(octaves: 4,\n  scaleX: 50)\n  .gradient()\n  .write(o0)"
        reference = "noise(octaves: 4, scaleX: 50).gradient().write(o0)"
        self.assertEqual(_plans(reference), _plans(spelling, newline="\r\n"))


class LineNumbersFollowTheSource(unittest.TestCase):
    """Locations must track physical lines, for LF and CRLF alike."""

    PREAMBLE_LINES = PREAMBLE.count("\n")  # 'search synth' is line 1

    def _lines(self, source, newline="\n"):
        chain = _chain(source, newline)
        return [node["loc"]["line"] - self.PREAMBLE_LINES for node in chain]

    def test_leading_dot_lines(self):
        self.assertEqual(
            [1, 2, 3], self._lines("noise()\n  .gradient()\n  .write(o0)")
        )

    def test_trailing_dot_lines(self):
        self.assertEqual(
            [1, 2, 3],
            self._lines("noise().\n  gradient().\n  write(o0)"),
        )

    def test_comment_lines_are_skipped(self):
        self.assertEqual(
            [1, 3, 5],
            self._lines(
                "noise()\n  // mid\n  .gradient()\n  /* block */\n  .write(o0)"
            ),
        )

    def test_multiline_argument_lines(self):
        chain = _chain("noise(octaves: 4,\n  scaleX: 50)\n  .gradient()\n  .write(o0)")
        self.assertEqual(
            [1, 3, 4], [node["loc"]["line"] - self.PREAMBLE_LINES for node in chain]
        )
        self.assertEqual(
            [1, 2],
            [
                chain[0]["kwargs"][name]["loc"]["line"] - self.PREAMBLE_LINES
                for name in ("octaves", "scaleX")
            ],
        )

    def test_crlf_lines_match_lf_lines(self):
        source = "noise(octaves: 4,\n  scaleX: 50)\n  .gradient()\n  .write(o0)"
        self.assertEqual(self._lines(source), self._lines(source, newline="\r\n"))
        self.assertEqual([1, 3, 4], self._lines(source, newline="\r\n"))


class ContinuationNeedsADot(unittest.TestCase):
    """A bare newline must not continue a chain; the dot is what continues it."""

    def test_newline_without_dot_starts_a_new_statement(self):
        program = _ast("noise()\ngradient()")
        self.assertEqual(2, len(program["plans"]))
        self.assertEqual([("Call", "noise")], _shapes(program["plans"][0]["chain"]))
        self.assertEqual(
            [("Call", "gradient")], _shapes(program["plans"][1]["chain"])
        )

    def test_bare_newline_then_write_is_rejected(self):
        # ``write`` is a statement keyword, not an identifier, so it cannot
        # start a fresh chain: the missing dot surfaces as a parser error.
        with self.assertRaises(SyntaxError) as ctx:
            _compile("noise()\nwrite(o0)")
        self.assertEqual("P001", getattr(ctx.exception, "diagnostic", {}).get("code"))

    def test_dot_at_end_of_input_is_rejected(self):
        for source in ("noise().", "noise().\n", "noise().\n.gradient().\n"):
            with self.subTest(source=source):
                with self.assertRaises(SyntaxError) as ctx:
                    _compile(source)
                self.assertEqual(
                    "P001", getattr(ctx.exception, "diagnostic", {}).get("code")
                )

    def test_dot_then_semicolon_is_rejected(self):
        for newline in ("\n", "\r\n"):
            with self.subTest(newline=repr(newline)):
                with self.assertRaises(SyntaxError) as ctx:
                    _compile("noise();\n.gradient();\n.write(o0)", newline=newline)
                self.assertEqual(
                    "P001", getattr(ctx.exception, "diagnostic", {}).get("code")
                )


class MultilineChainInOtherContexts(unittest.TestCase):
    """The same continuation rules hold inside parts, blocks and let values."""

    def test_chain_in_part_body(self):
        program = _ast("part p {\n.noise()\n.gradient()\n.write(o0)\n}")
        body = program["parts"][0]["body"]
        self.assertEqual(1, len(body))
        self.assertEqual(
            [("Call", "noise"), ("Call", "gradient"), ("Write", None)],
            _shapes(body[0]["chain"]),
        )

    def test_chain_in_if_block(self):
        program = _ast("if (1) {\nnoise()\n.gradient()\n.write(o0)\n}")
        self.assertEqual(1, len(program["plans"]))
        plan = program["plans"][0]
        # An ``if`` in statement position routes to ``plans`` as an IfStmt;
        # its body is where the single chain lives.
        self.assertEqual("IfStmt", plan["type"])
        self.assertEqual(1, len(plan["then"]))
        self.assertEqual(
            [("Call", "noise"), ("Call", "gradient"), ("Write", None)],
            _shapes(plan["then"][0]["chain"]),
        )

    def test_chain_as_let_value(self):
        program = _ast("let x = noise()\n  .gradient()\n" + SINGLE)
        self.assertEqual(1, len(program["vars"]))
        expr = program["vars"][0]["expr"]
        self.assertEqual("Chain", expr["type"])
        self.assertEqual([("Call", "noise"), ("Call", "gradient")], _shapes(expr["chain"]))

    def test_chain_inside_subchain_body(self):
        single = 'noise().subchain(name: "a") {.noise().gradient()}.write(o0)'
        multi = (
            'noise().subchain(name: "a") {\n'
            "  .noise()\n"
            "  .gradient()\n"
            "}.write(o0)"
        )
        self.assertEqual(_plans(single), _plans(multi))

    def test_subchain_step_after_trailing_dot(self):
        single = 'noise().subchain(name: "a") {.noise()}.write(o0)'
        multi = 'noise().\n  subchain(name: "a") {.noise()}\n  .write(o0)'
        self.assertEqual(_plans(single), _plans(multi))
        self.assertEqual([("Subchain", "a")], _shapes(_chain(multi))[1:2])

    def test_write3d_step_after_leading_dot(self):
        # The second write3d operand is a ``geoN`` ref (GEO_REF), not ``mesh0``.
        single = "noise().write3d(o0, geo0)"
        multi = "noise()\n  .write3d(\n    o0,\n    geo0\n  )"
        self.assertEqual(_plans(single), _plans(multi))
        self.assertEqual([("Write3D", None)], _shapes(_chain(multi))[1:])


if __name__ == "__main__":
    unittest.main()
