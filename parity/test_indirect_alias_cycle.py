#!/usr/bin/env python3
"""An indirect alias cycle is refused at the first declaration of the name.

Engine reference S001, reproduced against the pinned revision
(``parity/reference-revision`` 0bd35aa1): ``let a = noise`` followed by
``let noise = a`` closes the loop ``noise -> a -> noise``.  The loop is
decided while the let is bound, because binding substitutes the initializer
through ``symbols`` and a name already being resolved is a cycle
(``reference/02-validator.md`` 2.10, 3).  Nothing after the declarations
changes the verdict: the unused program is refused exactly like the one that
draws ``noise()``.

``let a = noise()`` stays valid (it binds a drawn call rather than a bare
name), and ordinary alias capture (``let b = a``) still resolves to the saved
declaration and draws the seed of a direct ``noise()``.
"""

import sys
import unittest
from pathlib import Path

sys.path.insert(0, str(Path(__file__).resolve().parents[1] / "blender"))

from noisemaker_blender.compiler import CompilationError, compile_graph  # noqa: E402

SEARCH = "search synth, mixer\nseed 7\n"

CYCLE = ('let a = noise\n'
         'let noise = a\n'
         'noise().write(o0)\n'
         'render(o0)')

CYCLE_UNUSED = ('let a = noise\n'
                'let noise = a\n'
                'render(o0)')

THREE_STEP = ('let a = noise\n'
              'let b = a\n'
              'let noise = b\n'
              'render(o0)')

VALID = ('let a = noise()\n'
         'let noise = a\n'
         'noise().write(o0)\n'
         'render(o0)')

DIRECT = 'noise().write(o0)\nrender(o0)'

CAPTURE = ('let a = noise\n'
           'let b = a\n'
           'b().write(o0)\n'
           'render(o0)')


def noise_seeds(body):
    graph = compile_graph(SEARCH + body)
    return [render_pass["uniforms"]["seed"]
            for render_pass in graph["passes"]
            if render_pass.get("effectKey") == "synth.noise"]


def diagnostics(body):
    try:
        graph = compile_graph(SEARCH + body)
    except CompilationError as error:
        return error.diagnostics
    raise AssertionError("expected a refusal, got passes %r" % (
        [render_pass.get("effectKey") for render_pass in graph["passes"]],))


class IndirectAliasCycleTests(unittest.TestCase):
    def assert_cycle_refused(self, body, path):
        self.assertEqual(
            [(d["code"], d["severity"], d.get("identifier"), d["message"])
             for d in diagnostics(body)],
            [("S001", "error", "noise",
              "Automation cycle detected: %s" % path)],
        )

    def test_called_cycle_is_rejected_at_the_first_declaration(self):
        self.assert_cycle_refused(CYCLE, "noise -> a -> noise")

    def test_unused_cycle_is_rejected_too(self):
        self.assert_cycle_refused(CYCLE_UNUSED, "noise -> a -> noise")

    def test_called_and_unused_cycles_agree(self):
        self.assertEqual(diagnostics(CYCLE), diagnostics(CYCLE_UNUSED))

    def test_three_step_cycle_reports_the_whole_path(self):
        self.assert_cycle_refused(THREE_STEP, "noise -> b -> noise")

    def test_drawn_call_alias_stays_valid(self):
        self.assertEqual(noise_seeds(VALID), [96])

    def test_ordinary_alias_capture_still_draws_the_direct_seed(self):
        self.assertEqual(noise_seeds(CAPTURE), noise_seeds(DIRECT))
        self.assertEqual(noise_seeds(CAPTURE), [8])


if __name__ == "__main__":
    unittest.main()
