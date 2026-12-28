"""Multi-line call chains and newline continuation in the 2.x DSL parser.

Stdlib ``unittest`` only; no Blender/bpy imports and no pytest.

Contract under test (``reference/01-dsl-frontend.md``):

  * Lexer rule 1 (1.4) skips whitespace and turns ``\\n`` into ``line += 1,
    col = 1``. No newline token is ever emitted, so a newline is never a
    statement separator by itself.
  * §4.1 ``parseChain`` step 2a/2c: the loop collects ``COMMENT`` tokens before
    ``.`` and again after it, then requires a ``DOT`` to continue. A ``DOT`` on
    the next line therefore continues the chain exactly like an inline ``.``.
  * §3.1 step 2e: each iteration of the program loop calls ``parseStatement``
    once, and ``parseChain`` stops at the first token that is not ``.`` (or a
    ``maybe`` tail). Two calls on consecutive lines are two separate chains.
  * ArgList (rule 13 / §4.2) accepts newlines and a trailing comma before ``)``,
    so an argument list may be spread over many lines.

Guarantees pinned here: a chain broken before or after ``.``, with comments at
the break, or with multi-line argument lists, compiles to the same plan (module
source locations) as the single-line spelling; consecutive top-level statements
stay separate plans and are never merged or split.
"""

import sys
import unittest
from pathlib import Path

_ROOT = Path(__file__).resolve().parents[1]
sys.path.insert(0, str(_ROOT / "blender"))

from noisemaker_blender.compiler.compile import compile as dsl_compile  # noqa: E402
from noisemaker_blender.compiler.lexer import lex  # noqa: E402
from noisemaker_blender.compiler.parser import parse  # noqa: E402
from noisemaker_blender.compiler.registry import load as load_effects  # noqa: E402

PREFIX = "search synth, filter\n"
SINGLE = "noise().grade(exposure: 0.5).write(o0)\nrender(o0)"


def _strip(node):
    """Structural view with source locations and comment attachments dropped."""
    if isinstance(node, dict):
        return {k: _strip(v) for k, v in node.items() if k not in ("loc", "leadingComments")}
    if isinstance(node, list):
        return [_strip(item) for item in node]
    return node


def _plans(body):
    """Compile ``search`` + ``body`` (body must end with ``render(o0)``)."""
    return _strip(dsl_compile(PREFIX + body)["plans"])


def _diagnostics(body):
    return [d["code"] for d in dsl_compile(PREFIX + body)["diagnostics"]]


def _chain(src):
    return parse(lex(PREFIX + src + "\nrender(o0)"))["plans"][0]["chain"]


def _ops(plan):
    return [step["op"] for step in plan["chain"]]


class ChainBrokenBeforeDot(unittest.TestCase):
    def setUp(self):
        load_effects()
        self.expected = _plans(SINGLE)

    def test_dot_on_next_line_matches_single_line(self):
        broken = "noise()\n  .grade(exposure: 0.5)\n  .write(o0)\nrender(o0)"
        self.assertEqual([], _diagnostics(broken))
        self.assertEqual(self.expected, _plans(broken))
        self.assertEqual(["synth.noise", "filter.grade", "_write"], _ops(_plans(broken)[0]))

    def test_one_break_per_call(self):
        broken = "noise()\n.grade(exposure: 0.5)\n.write(o0)\nrender(o0)"
        self.assertEqual(self.expected, _plans(broken))

    def test_deep_and_mixed_indentation(self):
        broken = "noise()\n\t\t.grade(exposure: 0.5)\n                       .write(o0)\nrender(o0)"
        self.assertEqual(self.expected, _plans(broken))

    def test_blank_lines_at_the_breaks(self):
        broken = "noise()\n\n  .grade(exposure: 0.5)\n\n\n  .write(o0)\nrender(o0)"
        self.assertEqual(self.expected, _plans(broken))

    def test_comments_at_the_breaks_do_not_change_the_plan(self):
        broken = "noise() // blend\n  /* stage */ .grade(exposure: 0.5)\n  .write(o0) // out\nrender(o0)"
        self.assertEqual([], _diagnostics(broken))
        self.assertEqual(self.expected, _plans(broken))

    def test_comments_at_the_break_attach_to_the_continued_call(self):
        chain = _chain("noise() // blend\n  .grade(exposure: 0.5)")
        self.assertEqual(2, len(chain))
        self.assertEqual(["// blend"], chain[1]["leadingComments"])

    def test_chain_keeps_source_order(self):
        chain = _chain("noise()\n  .grade(exposure: 0.5)\n  .write(o0)")
        self.assertEqual(["Call", "Call", "Write"], [n["type"] for n in chain])
        self.assertEqual(["noise", "grade"], [chain[0]["name"], chain[1]["name"]])


class ChainBrokenAfterDot(unittest.TestCase):
    def setUp(self):
        load_effects()
        self.expected = _plans(SINGLE)

    def test_call_on_next_line_after_dot_matches_single_line(self):
        broken = "noise().\n  grade(exposure: 0.5).\n  write(o0)\nrender(o0)"
        self.assertEqual([], _diagnostics(broken))
        self.assertEqual(self.expected, _plans(broken))

    def test_dot_and_call_on_separate_lines(self):
        broken = "noise()\n.\ngrade(exposure: 0.5)\n.\nwrite(o0)\nrender(o0)"
        self.assertEqual(self.expected, _plans(broken))

    def test_comment_between_dot_and_name(self):
        broken = "noise(). // blend\n  grade(exposure: 0.5).\n  write(o0)\nrender(o0)"
        self.assertEqual([], _diagnostics(broken))
        self.assertEqual(self.expected, _plans(broken))

    def test_comment_after_dot_attaches_to_the_called_step(self):
        chain = _chain("noise(). // blend\n  grade(exposure: 0.5)")
        self.assertEqual(2, len(chain))
        self.assertEqual(["// blend"], chain[1]["leadingComments"])


class MultilineArgumentLists(unittest.TestCase):
    def setUp(self):
        load_effects()

    def test_kwargs_spread_over_lines_match_single_line(self):
        single = _plans("noise(seed: 1, scaleX: 50).grade(exposure: 0.5).write(o0)\nrender(o0)")
        spread = _plans("noise(\n  seed: 1,\n  scaleX: 50\n).grade(\n  exposure: 0.5\n).write(o0)\nrender(o0)")
        self.assertEqual(1, len(single))
        self.assertEqual(single, spread)

    def test_positional_args_spread_over_lines(self):
        single = _plans("noise(1, 2).write(o0)\nrender(o0)")
        spread = _plans("noise(\n  1,\n  2\n).write(o0)\nrender(o0)")
        self.assertEqual(single, spread)

    def test_trailing_comma_before_closing_paren_is_lossless(self):
        single = _plans("noise(seed: 1, scaleX: 50).write(o0)\nrender(o0)")
        trailing = _plans("noise(\n  seed: 1,\n  scaleX: 50,\n).write(o0)\nrender(o0)")
        self.assertEqual(single, trailing)

    def test_argument_list_spread_inside_a_broken_chain(self):
        body = "noise(\n)\n  .grade(\n    exposure: 0.5,\n  )\n  .write(o0)\nrender(o0)"
        self.assertEqual([], _diagnostics(body))
        self.assertEqual(_plans(SINGLE), _plans(body))

    def test_chain_is_still_one_plan(self):
        program = parse(lex(PREFIX + "noise(\n  1,\n  2\n)\n  .write(o0)\nrender(o0)"))
        self.assertEqual(1, len(program["plans"]))
        self.assertEqual(2, len(program["plans"][0]["chain"]))


class NewlineIsNotAToken(unittest.TestCase):
    def test_multiline_chain_lexes_to_the_same_token_types(self):
        flat = [t["type"] for t in lex(PREFIX + SINGLE)]
        broken = [t["type"] for t in lex(PREFIX + "noise()\n  .grade(exposure: 0.5)\n  .write(o0)\nrender(o0)")]
        self.assertEqual(flat, broken)

    def test_no_newline_token_type_exists(self):
        types = {t["type"] for t in lex("a\n\nb\r\n")}
        self.assertFalse([t for t in types if "NEWLINE" in t or "EOL" in t])

    def test_newlines_do_not_move_the_chain_length(self):
        self.assertEqual(3, len(_chain(SINGLE.splitlines()[0])))
        self.assertEqual(3, len(_chain("noise()\n  .grade(exposure: 0.5)\n  .write(o0)")))


class SeparateTopLevelStatements(unittest.TestCase):
    def setUp(self):
        load_effects()

    def test_two_statements_on_consecutive_lines_stay_distinct(self):
        program = parse(lex(PREFIX + "noise().write(o0)\nnoise(2).write(o1)\nrender(o0)"))
        self.assertEqual(2, len(program["plans"]))
        self.assertEqual(["Call", "Write"], [n["type"] for n in program["plans"][0]["chain"]])
        self.assertEqual(["Call", "Write"], [n["type"] for n in program["plans"][1]["chain"]])
        self.assertEqual("o0", program["plans"][0]["write"]["name"])
        self.assertEqual("o1", program["plans"][1]["write"]["name"])

    def test_statements_without_a_terminal_write_stay_distinct(self):
        program = parse(lex(PREFIX + "noise().grade(exposure: 0.5)\nnoise().grade(exposure: 0.25)\nrender(o0)"))
        self.assertEqual(2, len(program["plans"]))
        self.assertEqual(2, len(program["plans"][0]["chain"]))
        self.assertEqual(2, len(program["plans"][1]["chain"]))
        self.assertEqual(0.5, program["plans"][0]["chain"][1]["kwargs"]["exposure"]["value"])
        self.assertEqual(0.25, program["plans"][1]["chain"][1]["kwargs"]["exposure"]["value"])

    def test_three_statements_stay_distinct(self):
        program = parse(lex(PREFIX + "noise().write(o0)\nnoise(2).write(o1)\nnoise(3).write(o2)\nrender(o0)"))
        self.assertEqual(3, len(program["plans"]))

    def test_statement_after_a_multiline_chain_is_not_absorbed(self):
        program = parse(lex(PREFIX + "noise()\n  .grade(exposure: 0.5)\n  .write(o0)\nnoise(2).write(o1)\nrender(o0)"))
        self.assertEqual(2, len(program["plans"]))
        self.assertEqual(3, len(program["plans"][0]["chain"]))
        self.assertEqual(2, len(program["plans"][1]["chain"]))
        self.assertEqual(["o0", "o1"], [program["plans"][0]["write"]["name"], program["plans"][1]["write"]["name"]])

    def test_separate_statements_compile_without_diagnostics(self):
        body = "noise().write(o0)\nnoise(seed: 2).grade(exposure: 0.5).write(o1)\nrender(o0)"
        self.assertEqual([], _diagnostics(body))
        self.assertEqual(["o0", "o1"], [plan["write"]["name"] for plan in _plans(body)])

    def test_semicolons_do_not_merge_statements(self):
        program = parse(lex(PREFIX + "noise().write(o0);\nnoise(2).write(o1);\nrender(o0)"))
        self.assertEqual(2, len(program["plans"]))


if __name__ == "__main__":
    unittest.main()
