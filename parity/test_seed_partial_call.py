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
from noisemaker_blender.compiler.compiler import CompilationError  # noqa: E402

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

    def test_alias_of_alias_keeps_the_declaration_draw(self):
        # A second hop through ``let c = b`` must not draw the declaration a
        # third time: the call still resolves to the one draw ``a`` made.
        seeds = noise_seeds(
            'let a = noise()\n'
            'let b = a\n'
            'let c = b\n'
            'c().write(o0)\n'
            'render(o0)')
        self.assertEqual(seeds, [96])

    def test_use_site_seed_override_matches_a_direct_call(self):
        # An authored seed at the call site is honoured through the alias, and
        # lands where the same seed lands on a direct call.  Seed 0 is the
        # falsy boundary: it is authored, not "absent".
        for seed in (9, 0):
            via_alias = noise_seeds(
                'let a = noise()\n'
                'let b = a\n'
                'b(_seed: %d).write(o0)\n'
                'render(o0)' % seed)
            direct = noise_seeds('noise(_seed: %d).write(o0)\nrender(o0)' % seed)
            self.assertEqual(via_alias, direct)
        self.assertEqual(noise_seeds(
            'let a = noise()\n'
            'let b = a\n'
            'b(_seed: 0).write(o0)\n'
            'render(o0)'), [86])

    def test_labelled_call_at_saving_let_draws_its_own_seed(self):
        seeds = noise_seeds(
            'let a = noise()\n'
            'let b = a(_id: "q")\n'
            'b().write(o0)\n'
            'render(o0)')
        self.assertEqual(seeds, [88])

    def test_call_site_seed_beats_one_saved_at_the_let(self):
        # ``a(_seed: 5)`` records the seed at the let; a seed authored on the
        # call that uses the saved call overrides it, landing where a direct
        # call would. An absent call-site seed keeps the saved 5.
        self.assertEqual(noise_seeds(
            'let a = noise()\n'
            'let b = a(_seed: 5)\n'
            'b(_seed: 0).write(o0)\n'
            'render(o0)'), noise_seeds('noise(_seed: 0).write(o0)\nrender(o0)'))
        self.assertEqual(noise_seeds(
            'let a = noise()\n'
            'let b = a(_seed: 5)\n'
            'b().write(o0)\n'
            'render(o0)'), noise_seeds('noise(_seed: 5).write(o0)\nrender(o0)'))

    def test_out_of_range_seed_through_an_alias_is_rejected(self):
        # The 4294967295/4294967296 boundary and the negative/float/bool
        # non-integers are refused wherever the seed is authored, including
        # on a call that goes through a saved alias.
        for seed in ("4294967296", "-1", "1.5", "true"):
            with self.assertRaises(CompilationError) as caught:
                compile_graph(SEARCH +
                              'let a = noise()\n'
                              'let b = a\n'
                              'b(_seed: %s).write(o0)\n'
                              'render(o0)' % seed)
            self.assertIn("S012", [d["code"] for d in caught.exception.diagnostics])
        self.assertEqual(len(noise_seeds(
            'let a = noise()\n'
            'let b = a\n'
            'b(_seed: 4294967295).write(o0)\n'
            'render(o0)')), 1)


if __name__ == "__main__":
    unittest.main()
