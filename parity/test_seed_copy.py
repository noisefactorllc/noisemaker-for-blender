#!/usr/bin/env python3
"""Declared noise draws survive a copy of a blend partial.

Production Python regression: ``let b = a`` (a plain copy, not a call) must not
re-draw or shift the seeds already declared inside ``a``.  The effects inside a
let are counted once, where written, so a copy does not move the seeds of later
elements; it only repeats the inline noise of ``a``.
"""

import sys
import unittest
from pathlib import Path

sys.path.insert(0, str(Path(__file__).resolve().parents[1] / "blender"))

from noisemaker_blender.compiler import compile_graph  # noqa: E402

SEARCH = "search synth\nseed 7\n"
BLEND_SEARCH = "search synth, mixer\nseed 7\n"


def noise_seeds(source):
    graph = compile_graph(source)
    return [render_pass["uniforms"]["seed"]
            for render_pass in graph["passes"]
            if render_pass.get("effectKey") == "synth.noise"]


def blend_count(source):
    graph = compile_graph(source)
    return sum(1 for render_pass in graph["passes"]
               if render_pass.get("effectKey") == "mixer.blendMode")


class SeedCopyTests(unittest.TestCase):
    def test_copy_of_call_result_keeps_declared_draw(self):
        seeds = noise_seeds(
            SEARCH +
            'let a = noise()\n'
            'let b = a()\n'
            'let c = b\n'
            'c().write(o0)\n'
            'render(o0)')
        self.assertEqual(seeds, [22])

    def test_copy_of_blend_partial_keeps_outer_draws(self):
        source = (
            BLEND_SEARCH +
            'let a = blendMode(blendTex: noise())\n'
            'let b = a\n'
            'noise().b().b().noise().write(o0)\n'
            'render(o0)')
        seeds = noise_seeds(source)
        # The first outer noise is 22.  Each use of the copy repeats the inline
        # noise of ``a``, 61; the last outer noise is 61 too.
        self.assertEqual(seeds, [22, 61, 61, 61])
        self.assertEqual(blend_count(source), 2)

    def test_copy_let_keeps_original_draw(self):
        copied = noise_seeds(
            SEARCH +
            'let a = noise()\n'
            'let d = a\n'
            'let d = noise()\n'
            'd().write(o0)\n'
            'render(o0)')
        omitted = noise_seeds(
            SEARCH +
            'let a = noise()\n'
            'let d = noise()\n'
            'd().write(o0)\n'
            'render(o0)')
        self.assertEqual(copied, [47])
        self.assertEqual(omitted, [71])

    def test_copy_of_call_at_saving_let_keeps_outer_draws(self):
        source = (
            BLEND_SEARCH +
            'let a = blendMode(blendTex: noise())\n'
            'let b = a()\n'
            'let c = b\n'
            'noise().c().noise().write(o0)\n'
            'render(o0)')
        self.assertEqual(noise_seeds(source), [22, 50, 61])


if __name__ == "__main__":
    unittest.main()
