#!/usr/bin/env python3
"""2.x DSL surface diagnostics: undefined named-surface reads and duplicate
output-surface writes.

Pins the contract in ``reference/02-validator.md`` §5.1: a ``Read`` whose surface
is falsy pushes S001 and is skipped (leaving ``current`` null), and the ``Write``
that follows then reports S005 because it has no input. Reading an output
surface that nothing writes this frame is legal -- it resolves to the previous
frame's content (``reference/09-authoritative-docs.md`` §6.5), so it must be
silent. Writing one surface from several chains is accepted; the resulting plan
and pass order must be deterministic.

Offline and engine-free: only the CPU-side compiler stages (lex/parse/validate/
expand) run here.
"""

import sys
import unittest
from pathlib import Path

sys.path.insert(0, str(Path(__file__).resolve().parents[1] / "blender"))

from noisemaker_blender.compiler import compile, compile_graph  # noqa: E402
from noisemaker_blender.compiler.compiler import CompilationError  # noqa: E402
from noisemaker_blender.compiler.parser import SyntaxError_  # noqa: E402

HEADER = "search synth, filter\n"


def codes(result):
    return [d["code"] for d in result["diagnostics"]]


def messages(result):
    return [d["message"] for d in result["diagnostics"]]


class UndefinedSurfaceReadTest(unittest.TestCase):
    def test_read_missing_reports_s001_for_the_read(self):
        result = compile(HEADER + "read(missing).write(o0)\n")
        self.assertIn("S001", codes(result))
        self.assertTrue(
            any("read() requires a valid surface reference" in m for m in messages(result)),
            messages(result),
        )

    def test_read_missing_leaves_the_chain_empty(self):
        result = compile(HEADER + "read(missing).write(o0)\n")
        self.assertEqual([plan["chain"] for plan in result["plans"]], [[]])

    def test_failed_read_makes_the_following_write_report_s005(self):
        # Reference §5.1: the skipped Read leaves current == null, so the Write
        # is diagnosed as having no input. Both codes, in chain order.
        result = compile(HEADER + "read(missing).write(o0)\n")
        self.assertEqual(codes(result), ["S001", "S005"])

    def test_read_missing_is_fatal_for_the_graph_stage(self):
        with self.assertRaises(CompilationError):
            compile_graph(HEADER + "read(missing).write(o0)\nrender(o0)\n")

    def test_read_missing_does_not_discard_a_sibling_chain(self):
        # Pass/plan isolation: the empty plan stays in place, the valid chain
        # beside it compiles untouched.
        result = compile(HEADER + "read(missing).write(o0)\nnoise().write(o1)\n")
        chains = [plan["chain"] for plan in result["plans"]]
        self.assertEqual(len(chains), 2)
        self.assertEqual(chains[0], [])
        self.assertEqual(chains[1][0]["op"], "synth.noise")
        last = chains[1][-1]
        self.assertEqual(last["op"], "_write")
        self.assertEqual(last["args"]["tex"], {"kind": "output", "name": "o1"})

    def test_read_missing_does_not_shift_sibling_temp_indices(self):
        # Pass isolation: the empty plan left behind by the skipped Read/Write
        # consumes no temp indices, so a valid sibling compiles to the same
        # steps it would on its own.
        solo = compile(HEADER + "noise().write(o1)\n")["plans"][0]["chain"]
        beside = compile(HEADER + "read(missing).write(o0)\nnoise().write(o1)\n")
        self.assertEqual(codes(beside), ["S001", "S005"])
        self.assertEqual(beside["plans"][1]["chain"], solo)

    def test_read_of_never_written_surface_is_silent_feedback(self):
        # A surface not yet written this frame reads the previous frame.
        result = compile(HEADER + "read(o0).blur().write(o1)\n")
        self.assertEqual(codes(result), [])
        self.assertEqual(result["plans"][0]["chain"][0]["op"], "_read")

    def test_read_after_write_same_program_reports_nothing(self):
        result = compile(HEADER + "noise().write(o0)\nread(o0).write(o1)\n")
        self.assertEqual(codes(result), [])
        second = result["plans"][1]["chain"]
        self.assertEqual(second[0]["args"]["tex"], {"kind": "output", "name": "o0"})

    def test_read_chained_inline_is_rejected(self):
        result = compile(HEADER + "noise().read(o0).write(o1)\n")
        self.assertEqual(codes(result), ["S001"])
        self.assertTrue(any("cannot be chained inline" in m for m in messages(result)), messages(result))


class DuplicateWriteTest(unittest.TestCase):
    def test_duplicate_output_write_across_chains_is_accepted(self):
        result = compile(HEADER + "noise().write(o0)\nsolid().write(o0)\n")
        self.assertEqual(codes(result), [])
        self.assertEqual(len(result["plans"]), 2)
        for plan in result["plans"]:
            self.assertEqual(plan["chain"][-1]["args"]["tex"], {"kind": "output", "name": "o0"})

    def test_duplicate_output_write_within_one_chain_is_accepted(self):
        result = compile(HEADER + "noise().write(o0).blur().write(o0)\n")
        self.assertEqual(codes(result), [])
        writes = [s for s in result["plans"][0]["chain"] if s["op"] == "_write"]
        self.assertEqual(len(writes), 2)
        self.assertEqual({w["args"]["tex"]["name"] for w in writes}, {"o0"})

    def test_duplicate_write_pass_layout_is_deterministic(self):
        source = HEADER + "noise().write(o0)\nsolid().write(o0)\nrender(o0)\n"
        first = compile_graph(source)
        second = compile_graph(source)
        self.assertEqual(first, second)
        targets = [p["outputs"] for p in first["passes"] if p["passType"] == "blit"]
        self.assertEqual(targets, [{"color": "global_o0"}, {"color": "global_o0"}])
        self.assertEqual([p["id"] for p in first["passes"]],
                         [p["id"] for p in second["passes"]])
        self.assertEqual(first["renderSurface"], "o0")

    def test_duplicate_write_keeps_each_producer_stage_separate(self):
        graph = compile_graph(HEADER + "noise().write(o0)\nsolid().write(o0)\nrender(o0)\n")
        blits = [p for p in graph["passes"] if p["passType"] == "blit"]
        self.assertEqual([p["outputs"]["color"] for p in blits], ["global_o0", "global_o0"])
        sources = [p["inputs"]["src"] for p in blits]
        self.assertEqual(len(set(sources)), 2, sources)
        for source in sources:
            self.assertIn(source, graph["textures"])


class NamedSurfaceWriteTest(unittest.TestCase):
    def test_write_of_a_bare_name_is_a_syntax_error_not_a_crash(self):
        # 2.x output surfaces are the o0..o7 / vol / geo / xyz family; a bare
        # identifier is refused while lexing/parsing (P005), with an actionable
        # message and a source position.
        with self.assertRaises(SyntaxError_) as caught:
            compile(HEADER + "noise().write(buf)\n")
        self.assertIn("requires an explicit surface reference", str(caught.exception))
        diagnostic = caught.exception.diagnostic or {}
        self.assertEqual(diagnostic.get("code"), "P005")
        self.assertEqual(diagnostic.get("location"), {"line": 2, "column": 15})

    def test_write_of_a_bare_name_in_two_chains_still_errors(self):
        with self.assertRaises(SyntaxError_) as caught:
            compile(HEADER + "noise().write(buf)\nsolid().write(buf)\n")
        self.assertEqual((caught.exception.diagnostic or {}).get("code"), "P005")


if __name__ == "__main__":
    unittest.main()
