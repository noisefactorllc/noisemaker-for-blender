#!/usr/bin/env python3
"""A call to a saved noise partial resolves at its declaration site.

Production Python regression: when the compiler rejects ``a()`` (or draws the
wrong seed for it) the nested-partial program below fails or renders noise with
a seed that is not the declaration's draw. The JS reference resolves the call
against the saved declaration, so ``let b = a`` followed by ``b()`` must use the
seed drawn for ``let a = noise()``.
"""

import sys
import unittest
from pathlib import Path

sys.path.insert(0, str(Path(__file__).resolve().parents[1] / "blender"))

from noisemaker_blender.compiler import compile_graph  # noqa: E402

SEARCH = "search synth\nseed 7\n"


def noise_seeds(body):
    graph = compile_graph(SEARCH + body)
    return [render_pass["uniforms"]["seed"]
            for render_pass in graph["passes"]
            if render_pass.get("effectKey") == "synth.noise"]


class SeedPartialCallTests(unittest.TestCase):
    def test_call_through_saved_partial_uses_declaration_draw(self):
        seeds = noise_seeds(
            'let a = noise()\n'
            'let b = a\n'
            'b().write(o0)\n'
            'render(o0)')
        self.assertEqual(seeds, [96])

    def test_call_at_saving_let_draws_its_own_seed(self):
        seeds = noise_seeds(
            'let a = noise()\n'
            'let b = a()\n'
            'b().write(o0)\n'
            'render(o0)')
        self.assertEqual(seeds, [22])

    def test_labelled_call_at_saving_let_draws_its_own_seed(self):
        seeds = noise_seeds(
            'let a = noise()\n'
            'let b = a(_id: "q")\n'
            'b().write(o0)\n'
            'render(o0)')
        self.assertEqual(seeds, [88])


if __name__ == "__main__":
    unittest.main()
