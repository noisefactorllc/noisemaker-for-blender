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

    def test_copy_of_a_copy_keeps_the_declaration_draw(self):
        # A chain through two plain copies must still resolve to the draw made
        # at the original declaration; a re-draw per hop would shift it.
        copied = noise_seeds(
            SEARCH +
            'let a = noise()\n'
            'let b = a\n'
            'let c = b\n'
            'c().c().write(o0)\n'
            'render(o0)')
        direct = noise_seeds(
            SEARCH +
            'let a = noise()\n'
            'a().a().write(o0)\n'
            'render(o0)')
        self.assertEqual(copied, [96, 96])
        self.assertEqual(copied, direct)

    def test_copy_does_not_shift_later_top_level_draws(self):
        # The copy itself draws nothing, so the next top-level noise keeps the
        # same seed as in a program without the copy between them.
        with_copy = noise_seeds(
            SEARCH +
            'let a = noise()\n'
            'let b = a\n'
            'noise().write(o0)\n'
            'render(o0)')
        without_copy = noise_seeds(
            SEARCH +
            'let a = noise()\n'
            'noise().write(o0)\n'
            'render(o0)')
        self.assertEqual(with_copy, [22])
        self.assertEqual(with_copy, without_copy)

    def test_copied_blend_repeats_inline_texture_but_not_outer_seed(self):
        # Each use of the copy repeats the inline texture of ``a`` but never
        # re-draws the outer noise that precedes it.
        source = (
            BLEND_SEARCH +
            'let a = blendMode(blendTex: noise(scaleX: 3))\n'
            'let b = a\n'
            'noise().b().b().noise(scaleY: 5).write(o0)\n'
            'render(o0)')
        graph = compile_graph(source)
        passes = [p for p in graph["passes"]
                  if p.get("effectKey") in ("synth.noise", "mixer.blendMode")]
        self.assertEqual(
            [(p["effectKey"], p["uniforms"]["seed"]) for p in passes],
            [("synth.noise", 22), ("synth.noise", 61), ("mixer.blendMode", 61),
             ("synth.noise", 61), ("mixer.blendMode", 61), ("synth.noise", 61)],
        )
        self.assertEqual(passes[1]["uniforms"]["scaleX"], 3)
        self.assertEqual(passes[5]["uniforms"]["scaleY"], 5)


if __name__ == "__main__":
    unittest.main()
