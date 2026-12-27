#!/usr/bin/env python3
"""A saved chain keeps the draws its declaration count promised.

Production Python regression: ``let a = noise().noise()`` saves a two-element
chain, so ``let b = a()`` and the plain copy ``let b = a`` must both resolve the
call against that saved declaration instead of re-drawing it.  When the later
``let b = noise()`` reassignment is honoured, the surviving pass must carry the
seed drawn for the reassigned ``b`` (82), not the seed of an unrelated draw such
as the ``let c = noise()`` declaration (2).
"""

import sys
import unittest
from pathlib import Path

sys.path.insert(0, str(Path(__file__).resolve().parents[1] / "blender"))

from noisemaker_blender.compiler import compile_graph  # noqa: E402

SEARCH = "search synth\nseed 7\n"

CALL = ('let a = noise().noise()\n'
        'let b = a()\n'
        'let b = noise()\n'
        'b().write(o0)\n'
        'render(o0)')

COPY = ('let a = noise().noise()\n'
        'let b = a\n'
        'let b = noise()\n'
        'b().write(o0)\n'
        'render(o0)')


def noise_seeds(body):
    graph = compile_graph(SEARCH + body)
    return [render_pass["uniforms"]["seed"]
            for render_pass in graph["passes"]
            if render_pass.get("effectKey") == "synth.noise"]


class ChainReassignmentTests(unittest.TestCase):
    def test_call_of_saved_chain_keeps_declared_draw(self):
        seeds = noise_seeds(CALL)
        self.assertEqual(seeds, [82])
        self.assertEqual(len(seeds), 1)

    def test_copy_of_saved_chain_keeps_declared_draw(self):
        seeds = noise_seeds(COPY)
        self.assertEqual(seeds, [82])
        self.assertEqual(len(seeds), 1)

    def test_call_and_copy_agree(self):
        self.assertEqual(noise_seeds(CALL), noise_seeds(COPY))

    def test_compiling_twice_draws_the_same_seed(self):
        self.assertEqual(noise_seeds(CALL), noise_seeds(CALL))


if __name__ == "__main__":
    unittest.main()
