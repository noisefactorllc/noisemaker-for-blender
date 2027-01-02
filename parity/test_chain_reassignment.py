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

from noisemaker_blender.compiler import compile, compile_graph  # noqa: E402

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


def declaration_seed(let_name):
    """Recompute a declaration draw independently of compiler output.

    Inherited seeds come from ``integer(draw(seed, key), min, max)`` with the
    ``<let>/<op>@<occurrence>/<param>/inherit`` key shape.  ``let_name`` of
    ``None`` is the inline (no ``let``) key, which has no prefix.
    """
    from noisemaker_blender.compiler import draws

    if let_name is None:
        key = "synth.noise@noise_1/seed/inherit"
    else:
        key = "%s/synth.noise@noise_1/seed/inherit" % let_name
    return draws.integer(draws.draw(7, key), 1, 100)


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

    def test_self_rebind_of_a_one_element_chain_reuses_its_own_draw(self):
        # ``let c = c`` replays the saved single call, so the pass keeps the
        # declaration draw (83 in this scope): the draw key is not advanced to
        # the second ``let``.  Expected seed is recomputed here from the draw
        # primitive rather than snapshotted from compiler output.
        body = ('let c = noise()\n'
                'let c = c\n'
                'c().write(o0)\n'
                'render(o0)')
        self.assertEqual(noise_seeds(body), [declaration_seed("let:c")])
        self.assertEqual(noise_seeds(body), [83])

    def test_self_rebind_of_a_one_element_chain_by_call_draws_once(self):
        # The single-effect control for the multi-element self-call form: the
        # call rebinding consumes the second declaration draw (53), so the
        # chain is not silently identical to the identifier form above (83).
        body = ('let c = noise()\n'
                'let c = c()\n'
                'c().write(o0)\n'
                'render(o0)')
        self.assertEqual(noise_seeds(body), [declaration_seed("let:c#2")])
        self.assertEqual(noise_seeds(body), [53])
        self.assertNotEqual(noise_seeds(body),
                            [declaration_seed("let:c")])

    def test_inline_control_for_the_one_element_self_rebind(self):
        # The unbound single-effect control draws at the plain occurrence key,
        # so it must differ from both self-rebind forms (8, not 83 or 53).
        body = 'noise().write(o0)\nrender(o0)'
        self.assertEqual(noise_seeds(body), [declaration_seed(None)])
        self.assertEqual(noise_seeds(body), [8])

    def test_self_rebind_of_a_multi_element_chain_by_call_is_unknown_effect(self):
        # Reference/02-validator.md §2.8: only an ``Ident`` or a stored
        # ``Call`` is rewritten by resolveCall.  A stored two-element ``Chain``
        # is not a legal callee, so ``let c = c()`` rebinds ``c`` to an
        # unresolvable call.  This is the multi-element counterpart of the
        # length-1 control above (which resolves to 53).  Expected codes are
        # derived here, not snapshotted: the call cannot name an effect, so
        # S001 lands at the rebinding and S005 follows where write() has no
        # input.  Byte-for-byte the same body without the self-call ("control"
        # below) already fails S001 on its own.
        body = ('let c = noise().blur()\n'
                'let c = c()\n'
                'c().write(o0)\n'
                'render(o0)')
        result = compile(SEARCH + body)
        codes = [d["code"] for d in result["diagnostics"]]
        self.assertEqual(codes, ["S001", "S005"])
        self.assertIn("Unknown effect: 'c'", result["diagnostics"][0]["message"])
        # The call is skipped and never reaches the plan: the one plan that
        # survives carries an empty chain.
        self.assertEqual([plan["chain"] for plan in result["plans"]], [[]])

    def test_calling_a_multi_element_chain_is_s001_without_any_rebind(self):
        # Control for the test above: the S001 is not caused by the self-rebind
        # at all.  A plain call of a captured multi-element chain is already
        # S001, while the one-element chain of the same shape resolves (49 at
        # test_one_element_chain_keeps_its_own_draw).
        control = ('let c = noise().blur()\n'
                   'c().write(o0)\n'
                   'render(o0)')
        result = compile(SEARCH + control)
        self.assertEqual([d["code"] for d in result["diagnostics"]], ["S001", "S005"])
        self.assertEqual([plan["chain"] for plan in result["plans"]], [[]])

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
