#!/usr/bin/env python3
"""A saved call re-declares itself through the current binding of its name.

Engine reference for

    search synth, seed 7
    let a = noise().noise()
    let c = a()
    let a = noise            # rebinding: what `a()` now names
    let d = c
    d().write(o0)
    render(o0)

The saved ``c`` keeps the call ``a()``; ``let d = c`` declares that call again,
resolved through the binding of ``a`` in force at that point.  The chain the
first line declared is therefore never drawn: ``d()`` draws what ``a`` names
now, so ``let a = noise`` gives 32 and ``let a = noise()`` gives 60.  Rebinding
``a`` to bare ``perlin`` draws one ``synth.perlin`` pass at seed 43 and no
``synth.noise`` pass at all, which separates "calls the new binding" from
"replays the saved chain".

A ``c()`` reached while ``a`` still names the saved chain reports S001
(``Unknown effect: 'a'``): a call names an effect, not a chain.

These assertions pin the production ``compile_graph``: 32, 60 and S001 are the
reference values, and the ``perlin`` rebinding is a compiler-side
discriminator, so a change to how a rebinding let resolves a saved call shows
up here.
"""

import sys
import unittest
from pathlib import Path

sys.path.insert(0, str(Path(__file__).resolve().parents[1] / "blender"))

from noisemaker_blender.compiler import compile_graph  # noqa: E402
from noisemaker_blender.compiler.compiler import CompilationError  # noqa: E402

SEARCH = "search synth\nseed 7\n"


def passes(body):
    return compile_graph(SEARCH + body)["passes"]


def noise_seeds(body):
    return [render_pass["uniforms"]["seed"]
            for render_pass in passes(body)
            if render_pass.get("effectKey") == "synth.noise"]


BARE = ('let a = noise().noise()\n'
        'let c = a()\n'
        'let a = noise\n'
        'let d = c\n'
        'd().write(o0)\n'
        'render(o0)')

CALLED = ('let a = noise().noise()\n'
          'let c = a()\n'
          'let a = noise()\n'
          'let d = c\n'
          'd().write(o0)\n'
          'render(o0)')

PERLIN = ('let a = noise().noise()\n'
          'let c = a()\n'
          'let a = perlin\n'
          'let d = c\n'
          'd().write(o0)\n'
          'render(o0)')

EARLY = ('let a = noise().noise()\n'
         'let c = a()\n'
         'c().write(o0)\n'
         'let a = noise\n'
         'render(o0)')

# Rebinding before the call: the saved ``c()`` is still not an effect name.
LATE = ('let a = noise().noise()\n'
        'let c = a()\n'
        'let a = perlin\n'
        'c().write(o0)\n'
        'render(o0)')

# Two rebindings: the binding in force at ``let d = c`` is the last one.
LAST = ('let a = noise().noise()\n'
        'let c = a()\n'
        'let a = noise\n'
        'let a = perlin\n'
        'let d = c\n'
        'd().write(o0)\n'
        'render(o0)')


class SeedRebindNameTests(unittest.TestCase):
    def test_bare_rebinding_calls_the_new_binding(self):
        self.assertEqual(noise_seeds(BARE), [32])

    def test_called_rebinding_calls_the_new_binding(self):
        self.assertEqual(noise_seeds(CALLED), [60])

    def test_one_noise_is_drawn(self):
        self.assertEqual(len(noise_seeds(BARE)), 1)
        self.assertEqual(len(noise_seeds(CALLED)), 1)

    def test_bare_perlin_rebinding_draws_perlin_and_no_noise(self):
        graph_passes = passes(PERLIN)
        keys = [render_pass.get("effectKey") for render_pass in graph_passes]
        self.assertEqual(keys.count("synth.perlin"), 1)
        self.assertEqual(keys.count("synth.noise"), 0)
        self.assertEqual([render_pass["uniforms"]["seed"]
                          for render_pass in graph_passes
                          if render_pass.get("effectKey") == "synth.perlin"],
                         [43])

    def test_call_before_any_rebinding_is_s001(self):
        with self.assertRaises(CompilationError) as caught:
            compile_graph(SEARCH + EARLY)
        self.assertIn("S001", [d["code"] for d in caught.exception.diagnostics])

    def test_call_after_rebinding_is_still_s001(self):
        # Rebinding ``a`` does not make the saved ``c()`` legal: a call names
        # an effect, not a chain, whether the chain is still bound or not.
        with self.assertRaises(CompilationError) as caught:
            compile_graph(SEARCH + LATE)
        self.assertIn("S001", [d["code"] for d in caught.exception.diagnostics])

    def test_last_rebinding_is_the_one_a_call_names(self):
        graph_passes = passes(LAST)
        keys = [render_pass.get("effectKey") for render_pass in graph_passes]
        self.assertEqual(keys.count("synth.perlin"), 1)
        self.assertEqual(keys.count("synth.noise"), 0)
        self.assertEqual([render_pass["uniforms"]["seed"]
                          for render_pass in graph_passes
                          if render_pass.get("effectKey") == "synth.perlin"],
                         [43])

    def test_rebinding_to_a_number_still_reports_s001(self):
        # The rebound name need not name an effect or a chain: a scalar
        # binding must produce the same S001 diagnostic, not a crash or a
        # silently empty chain.
        with self.assertRaises(CompilationError) as caught:
            compile_graph(SEARCH +
                          'let a = noise().noise()\n'
                          'let c = a()\n'
                          'let a = 5\n'
                          'let d = c\n'
                          'd().write(o0)\n'
                          'render(o0)')
        self.assertEqual(
            [d["code"] for d in caught.exception.diagnostics if d["code"] == "S001"],
            ["S001"])

    def test_compiling_twice_draws_the_same_seed(self):
        self.assertEqual(noise_seeds(BARE), noise_seeds(BARE))


if __name__ == "__main__":
    unittest.main()
