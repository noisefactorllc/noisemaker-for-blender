"""write()/read() surface references and P005/L004 diagnostics (Blender 2.x DSL).

Pins the port parser/lexer to the canonical noisemaker 2.x reference
(``shaders/src/lang/lexer.js`` rule 4 and ``parser.js``'s ``write()`/``read()``
handling, documented in ``reference/01-dsl-frontend.md``):

  * ``write(o0)``, ``write(o7)`` and ``write(none)`` are valid terminal write
    targets -- ``o0``/``o7`` become ``OutputRef`` nodes and the bare keyword
    ``none`` is accepted as an ``OutputRef`` named ``none``;
  * ``read(o0)`` / ``read(s0)`` are valid chain starters yielding ``Read``
    nodes whose surface is an ``OutputRef`` / ``SourceRef`` respectively;
  * ``read()`` with a missing argument is *accepted* by the canonical parser:
    it produces a ``Read`` node with ``surface`` set to ``None`` and does not
    raise;
  * ``write(foo)`` (a plain, non-surface identifier) and ``write()`` (missing
    argument) both raise P005 ``write() requires an explicit surface
    reference ...`` at the offending token;
  * ``write(o8)`` raises L004 from the *lexer* (rule 4's ``/^o[0-7]$/`` check),
    before the parser ever sees an ``OUTPUT_REF``.

Note on catching: ``compiler/lexer.py`` and ``compiler/parser.py`` each define
their own ``SyntaxError_`` class, and P005 vs L004 come from different modules.
Both subclass the builtin ``SyntaxError`` (matching the reference's thrown
``SyntaxError``), so these tests catch builtin ``SyntaxError`` and read
``.diagnostic`` rather than importing either module-private class -- that keeps
the assertions valid for lexer- and parser-originated diagnostics alike.

Stdlib ``unittest`` only; no Blender, no GL, no reference harness.
"""

import sys
import unittest
from pathlib import Path

ROOT = Path(__file__).resolve().parents[1]
sys.path.insert(0, str(ROOT / "blender"))

from noisemaker_blender.compiler.parser import parse_source  # noqa: E402

PRELUDE = "search synth\n"

P005_MSG = (
    "write() requires an explicit surface reference "
    "(e.g., o0, o1, xyz0, vel0, rgba0, mesh0, none) at line 2 col 15"
)
L004_MSG = (
    "Output surface reference 'o8' is out of range; "
    "expected o0-o7 at line 2 col 15"
)


def parse(chain):
    return parse_source(PRELUDE + chain + "\n")


def diag(chain):
    """Parse ``chain`` expecting a diagnostic; return its diagnostic dict."""
    try:
        parse(chain)
    except SyntaxError as exc:  # covers lexer's and parser's SyntaxError_
        diagnostic = getattr(exc, "diagnostic", None)
        if diagnostic is None:
            raise AssertionError(f"no .diagnostic on {type(exc).__name__}: {exc}")
        return diagnostic
    raise AssertionError(f"expected a diagnostic for {chain!r}, parsed cleanly")


def plan_of(chain):
    program = parse(chain)
    plans = program["plans"]
    # The program carries a single anonymous plan in these fixtures.
    if isinstance(plans, list):
        assert len(plans) == 1, plans
        return plans[0]
    return plans


def steps(chain):
    return plan_of(chain)["chain"]


class WriteSurfaceTargets(unittest.TestCase):
    """write(o0)/write(o7)/write(none) are valid terminal write targets."""

    def test_write_o0(self):
        write = steps("noise().write(o0)")[-1]
        self.assertEqual(write["type"], "Write")
        self.assertEqual(write["surface"]["type"], "OutputRef")
        self.assertEqual(write["surface"]["name"], "o0")

    def test_write_o7(self):
        write = steps("noise().write(o7)")[-1]
        self.assertEqual(write["type"], "Write")
        self.assertEqual(write["surface"], {"type": "OutputRef", "name": "o7"})

    def test_write_none(self):
        program_plan = plan_of("noise().write(none)")
        write = program_plan["chain"][-1]
        self.assertEqual(write["type"], "Write")
        self.assertEqual(write["surface"]["type"], "OutputRef")
        self.assertEqual(write["surface"]["name"], "none")
        # The plan-level write target mirrors the chain's final write().
        self.assertEqual(program_plan["write"], {"type": "OutputRef", "name": "none"})

    def test_write_targets_have_no_diagnostics(self):
        for chain in ("noise().write(o0)", "noise().write(o7)", "noise().write(none)"):
            with self.subTest(chain=chain):
                self.assertIsNotNone(parse(chain))


class ReadSurfaceStarts(unittest.TestCase):
    """read(o0)/read(s0) are valid chain starters; read() is accepted bare."""

    def test_read_o0(self):
        read = steps("read(o0).write(o0)")[0]
        self.assertEqual(read["type"], "Read")
        self.assertEqual(read["surface"]["type"], "OutputRef")
        self.assertEqual(read["surface"]["name"], "o0")

    def test_read_s0(self):
        read = steps("read(s0).write(o0)")[0]
        self.assertEqual(read["type"], "Read")
        self.assertEqual(read["surface"]["type"], "SourceRef")
        self.assertEqual(read["surface"]["name"], "s0")

    def test_read_without_argument_is_accepted(self):
        """Canonical parser.js does not require an argument in read()."""
        read = steps("read().write(o0)")[0]
        self.assertEqual(read["type"], "Read")
        self.assertIsNone(read["surface"])


class WriteRejections(unittest.TestCase):
    """P005 for non-surface identifiers / missing write() argument."""

    def test_write_plain_identifier_raises_p005(self):
        diagnostic = diag("noise().write(foo)")
        self.assertEqual(diagnostic["code"], "P005")
        self.assertEqual(diagnostic["stage"], "parser")
        self.assertEqual(diagnostic["severity"], "error")
        self.assertEqual(diagnostic["message"], P005_MSG)
        self.assertEqual(diagnostic["location"], {"line": 2, "column": 15})

    def test_write_missing_argument_raises_p005(self):
        diagnostic = diag("noise().write()")
        self.assertEqual(diagnostic["code"], "P005")
        self.assertEqual(diagnostic["stage"], "parser")
        self.assertEqual(diagnostic["message"], P005_MSG)
        self.assertEqual(diagnostic["location"], {"line": 2, "column": 15})

    def test_write_out_of_range_output_ref_raises_l004(self):
        diagnostic = diag("noise().write(o8)")
        self.assertEqual(diagnostic["code"], "L004")
        self.assertEqual(diagnostic["stage"], "lexer")
        self.assertEqual(diagnostic["severity"], "error")
        self.assertEqual(diagnostic["message"], L004_MSG)
        self.assertEqual(diagnostic["location"], {"line": 2, "column": 15})

    def test_write_o8_fails_before_parser_stage(self):
        """L004 is a lexer diagnostic, so it predates any P005 surface check."""
        with self.assertRaises(SyntaxError):
            parse("noise().write(o8)")


if __name__ == "__main__":
    unittest.main()
