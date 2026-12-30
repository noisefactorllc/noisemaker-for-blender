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

TRIO_CALL = ('let a = noise().noise().noise()\n'
             'let b = a()\n'
             'let b = noise()\n'
             'b().write(o0)\n'
             'render(o0)')

TRIO_COPY = ('let a = noise().noise().noise()\n'
             'let b = a\n'
             'let b = noise()\n'
             'b().write(o0)\n'
             'render(o0)')

COPY_OF_REASSIGNED = ('let a = noise().noise()\n'
                      'let b = a()\n'
                      'let b = noise()\n'
                      'let c = b\n'
                      'c().write(o0)\n'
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

    def test_three_element_chain_keeps_one_draw(self):
        # A longer saved chain must still resolve to a single call; the
        # reassignment must not multiply the declared draws.
        self.assertEqual(noise_seeds(TRIO_CALL), [82])
        self.assertEqual(noise_seeds(TRIO_COPY), [82])

    def test_copy_of_the_reassigned_name_keeps_the_surviving_draw(self):
        # Reassignment then a further copy: the copy of ``b`` sees the seed
        # drawn for the reassigned declaration, not a fresh draw.
        self.assertEqual(noise_seeds(COPY_OF_REASSIGNED), [82])

    def test_one_element_chain_keeps_its_own_draw(self):
        # Complements the multi-element cases: a single-effect chain still
        # resolves the reassigned name to one declared draw (49 here).
        single = ('let a = noise()\n'
                  'let b = a()\n'
                  'let b = noise()\n'
                  'b().write(o0)\n'
                  'render(o0)')
        self.assertEqual(noise_seeds(single), [49])

    def test_five_element_chain_keeps_one_declared_draw(self):
        # Seed 27 is unique to this chain length, so it cannot be produced by
        # collapsing every chain onto a shared constant.
        five = ('let a = noise().noise().noise().noise().noise()\n'
                'let b = a()\n'
                'let b = noise()\n'
                'b().write(o0)\n'
                'render(o0)')
        self.assertEqual(noise_seeds(five), [27])

    def test_repeated_reassignment_keeps_only_the_last_draw(self):
        # Two reassignments of the same name must not stack allowances: the
        # surviving pass carries the seed of the final draw (20), and a single
        # draw survives rather than one per assignment.
        twice = ('let a = noise().noise()\n'
                 'let b = a()\n'
                 'let b = noise()\n'
                 'let b = noise()\n'
                 'b().write(o0)\n'
                 'render(o0)')
        seeds = noise_seeds(twice)
        self.assertEqual(seeds, [20])
        self.assertEqual(len(seeds), 1)

    def test_seed_is_the_reassigned_draw_not_an_unrelated_later_draw(self):
        # ``let c = noise()`` after the reassignment must not donate its seed.
        with_extra = ('let a = noise().noise()\n'
                      'let b = a()\n'
                      'let b = noise()\n'
                      'let c = noise()\n'
                      'b().write(o0)\n'
                      'render(o0)')
        self.assertEqual(noise_seeds(with_extra), [82])

    def test_four_element_chain_keeps_its_own_declared_draw(self):
        # The expected value differs from the other cases (14), so a resolution
        # that collapses to one constant seed cannot satisfy this assert.
        quad = ('let a = noise().noise().noise().noise()\n'
                'let b = a()\n'
                'let b = noise()\n'
                'b().write(o0)\n'
                'render(o0)')
        self.assertEqual(noise_seeds(quad), [14])

    def test_reassigned_name_resolves_to_its_own_chain_draw(self):
        # Same shape under a different name draws 48, pinning the value to the
        # declaration site rather than to any single hard-coded seed.
        renamed = ('let a = noise().noise()\n'
                   'let b = a()\n'
                   'let b = noise()\n'
                   'let d = noise().noise()\n'
                   'let d = noise()\n'
                   'd().write(o0)\n'
                   'render(o0)')
        self.assertEqual(noise_seeds(renamed), [48])
        self.assertNotEqual(noise_seeds(renamed), noise_seeds(COPY))


if __name__ == "__main__":
    unittest.main()
