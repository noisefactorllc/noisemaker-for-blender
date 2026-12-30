#!/usr/bin/env python3
"""A texture argument saved by a let keeps the producer it was written against.

Production Python regression, compiled with the shipped ``compile_graph``:

    search synth, mixer
    seed 7
    let c = noise()
    let c = blendMode(blendTex: c())
    noise().c().write(o0)
    render(o0)

The ``c()`` argument is written while the enclosing let is declaring ``c``, so it
must bind the noise drawn for the first ``let c = noise()`` (seed 83), and the
blend's ``blendTex`` input must be that pass's texture -- not the blend's own
output, which would make the pass sample itself.

Rebinding the name afterwards must not reach back into the saved argument:

    let a = noise()
    let c = blendMode(blendTex: a())
    let a = a()
    noise().c().write(o0)
    render(o0)

still binds the texture drawn for ``let a = noise()`` (seed 96), exactly as when
the third let is omitted.

A direct argument needs no saved binding, but it must not reuse the chain's
texture:

    noise().blendMode(blendTex: noise()).write(o0)
    render(o0)

draws seed 8 for the chain's own ``noise()`` and seed 93 for the ``blendTex``
argument, so ``inputTex`` and ``tex`` come from distinct passes. With a starter
that draws nothing (``solid()``) the argument texture is still seed 93.
"""

import sys
import unittest
from pathlib import Path

sys.path.insert(0, str(Path(__file__).resolve().parents[1] / "blender"))

from noisemaker_blender.compiler import CompilationError  # noqa: E402
from noisemaker_blender.compiler import compile as compile_source  # noqa: E402
from noisemaker_blender.compiler import compile_graph  # noqa: E402

SEARCH = "search synth, mixer\nseed 7\n"

SELF_NAMED = ('let c = noise()\n'
              'let c = blendMode(blendTex: c())\n'
              'noise().c().write(o0)\n'
              'render(o0)')

REBOUND = ('let a = noise()\n'
           'let c = blendMode(blendTex: a())\n'
           'let a = a()\n'
           'noise().c().write(o0)\n'
           'render(o0)')

UNREBOUND = ('let a = noise()\n'
             'let c = blendMode(blendTex: a())\n'
             'noise().c().write(o0)\n'
             'render(o0)')

# A direct argument on a call whose chain already drew a noise: the chain
# noise feeds ``inputTex`` (seed 8) and the argument must draw a second,
# distinct noise (seed 93) for ``tex`` -- never the chain's texture.
CHAINED = ('noise().blendMode(blendTex: noise()).write(o0)\n'
           'render(o0)')

# Contrast: with a starter that draws no noise, the argument texture is still
# the noise drawn for ``blendTex`` (seed 93).
SOLID_START = ('solid().blendMode(blendTex: noise()).write(o0)\n'
               'render(o0)')

# Two chain noises before the call: ``inputTex`` is the *last* chain noise
# (seed 22), not the first (seed 8), and the argument is still seed 93.
CHAINED_DEEP = ('noise().noise().blendMode(blendTex: noise()).write(o0)\n'
                'render(o0)')

# A saved argument that is itself a chain: ``c()`` draws seed 61 and the
# ``.noise()`` applied to it draws the separate tail (seed 38), which is what
# ``blendTex`` must sample; the outer ``noise().c()`` chain noise (seed 83) is
# never the blend's argument.
ARGUMENT_CHAIN = ('let c = noise()\n'
                  'let c = blendMode(blendTex: c().noise())\n'
                  'noise().c().write(o0)\n'
                  'render(o0)')

# A use of a ``let`` name that has no binding yet: the substituted call has no
# chain start, which the validator reports at the use site.
UNBOUND_USE = ('let c = blendMode(blendTex: c())\n'
               'noise().c().write(o0)\n'
               'render(o0)')


def passes(body):
    return compile_graph(SEARCH + body)["passes"]


def by_effect(steps, effect):
    return [step for step in steps if step.get("effectKey") == effect]


def producers(steps, texture):
    return [step for step in steps if texture in step["outputs"].values()]


class SeedArgumentCaptureTests(unittest.TestCase):
    def test_self_named_argument_binds_the_declared_noise(self):
        steps = passes(SELF_NAMED)
        seeds = [step["uniforms"]["seed"]
                 for step in by_effect(steps, "synth.noise")]
        self.assertEqual(seeds, [22, 83])

    def test_blend_tex_is_the_argument_producer_not_the_blend(self):
        steps = passes(SELF_NAMED)
        blend = by_effect(steps, "mixer.blendMode")
        self.assertEqual(len(blend), 1)
        argument = blend[0]["inputs"]["tex"]
        self.assertNotEqual(argument, blend[0]["outputs"]["fragColor"])
        makers = [step for step in steps
                  if step["outputs"].get("fragColor") == argument]
        self.assertEqual(len(makers), 1)
        self.assertEqual(makers[0]["effectKey"], "synth.noise")
        self.assertEqual(makers[0]["uniforms"]["seed"], 83)

    def test_rebinding_the_name_keeps_the_saved_producer(self):
        self.assertEqual(passes(REBOUND), passes(UNREBOUND))
        steps = passes(REBOUND)
        seeds = [step["uniforms"]["seed"]
                 for step in by_effect(steps, "synth.noise")]
        self.assertEqual(seeds, [22, 96])
        blend = by_effect(steps, "mixer.blendMode")
        self.assertEqual(len(blend), 1)
        argument = blend[0]["inputs"]["tex"]
        self.assertNotEqual(argument, blend[0]["outputs"]["fragColor"])
        makers = [step for step in steps
                  if step["outputs"].get("fragColor") == argument]
        self.assertEqual(len(makers), 1)
        self.assertEqual(makers[0]["effectKey"], "synth.noise")
        self.assertEqual(makers[0]["uniforms"]["seed"], 96)

    def test_direct_argument_draws_its_own_noise(self):
        steps = passes(CHAINED)
        blend = by_effect(steps, "mixer.blendMode")
        self.assertEqual(len(blend), 1)
        blend = blend[0]
        self.assertEqual(sorted(blend["inputs"]), ["inputTex", "tex"])
        self.assertNotEqual(blend["inputs"]["inputTex"], blend["inputs"]["tex"])

        chain = producers(steps, blend["inputs"]["inputTex"])
        direct = producers(steps, blend["inputs"]["tex"])
        self.assertEqual(len(chain), 1)
        self.assertEqual(len(direct), 1)
        self.assertEqual(chain[0]["effectKey"], "synth.noise")
        self.assertEqual(direct[0]["effectKey"], "synth.noise")
        self.assertEqual(chain[0]["uniforms"]["seed"], 8)
        self.assertEqual(direct[0]["uniforms"]["seed"], 93)
        self.assertNotEqual(chain[0]["id"], direct[0]["id"])
        # Neither blend input is the blend's own output.
        for texture in blend["inputs"].values():
            self.assertNotEqual(texture, blend["outputs"]["fragColor"])

    def test_solid_contrast_uses_the_same_argument_texture(self):
        steps = passes(SOLID_START)
        blend = by_effect(steps, "mixer.blendMode")
        self.assertEqual(len(blend), 1)
        blend = blend[0]
        starter = producers(steps, blend["inputs"]["inputTex"])
        direct = producers(steps, blend["inputs"]["tex"])
        self.assertEqual(len(starter), 1)
        self.assertEqual(starter[0]["effectKey"], "synth.solid")
        self.assertEqual(len(direct), 1)
        self.assertEqual(direct[0]["effectKey"], "synth.noise")
        self.assertEqual(direct[0]["uniforms"]["seed"], 93)
        # The contrast is meaningful only if the chained graph's argument
        # texture carries the same seed as the solid graph's argument texture.
        chained_blend = by_effect(passes(CHAINED), "mixer.blendMode")[0]
        chained_direct = producers(passes(CHAINED),
                                   chained_blend["inputs"]["tex"])
        self.assertEqual(len(chained_direct), 1)
        self.assertEqual(chained_direct[0]["uniforms"]["seed"],
                         direct[0]["uniforms"]["seed"])

    def test_two_chain_noises_feed_the_last_not_the_first(self):
        steps = passes(CHAINED_DEEP)
        blend = by_effect(steps, "mixer.blendMode")
        self.assertEqual(len(blend), 1)
        blend = blend[0]
        chain = producers(steps, blend["inputs"]["inputTex"])
        direct = producers(steps, blend["inputs"]["tex"])
        self.assertEqual(len(chain), 1)
        self.assertEqual(len(direct), 1)
        # The chain's input texture is its most recent noise, seed 22; the
        # earlier chain noise (seed 8) is overwritten and must not be sampled.
        self.assertEqual(chain[0]["uniforms"]["seed"], 22)
        self.assertEqual(direct[0]["uniforms"]["seed"], 93)
        self.assertNotEqual(chain[0]["id"], direct[0]["id"])
        seeds = [step["uniforms"]["seed"]
                 for step in by_effect(steps, "synth.noise")]
        self.assertEqual(seeds, [8, 22, 93])

    def test_saved_argument_chain_captures_its_own_first_noise(self):
        steps = passes(ARGUMENT_CHAIN)
        blend = by_effect(steps, "mixer.blendMode")
        self.assertEqual(len(blend), 1)
        blend = blend[0]
        argument = producers(steps, blend["inputs"]["tex"])
        # ``c()`` expands to ``let c = noise()`` (seed 61) followed by the
        # ``.noise()`` tail (seed 38); blendTex is the tail, not the head.
        self.assertEqual(len(argument), 1)
        self.assertEqual(argument[0]["effectKey"], "synth.noise")
        self.assertEqual(argument[0]["uniforms"]["seed"], 38)
        head = producers(steps, blend["inputs"]["inputTex"])
        self.assertEqual(len(head), 1)
        self.assertEqual(head[0]["uniforms"]["seed"], 61)
        # The outer chain's own noise (seed 83) is never the blend argument.
        self.assertNotEqual(blend["inputs"]["tex"], head[0]["outputs"]["fragColor"])
        for texture in blend["inputs"].values():
            self.assertNotEqual(texture, blend["outputs"]["fragColor"])

    def test_unbound_argument_name_is_reported_at_the_argument_use(self):
        # No prior binding of ``c`` exists, so the substituted argument has no
        # chain start: the refusal is S005 at the nested use of ``c`` -- the
        # ``c`` of ``c()``, line 3 col 29 on ``let c = blendMode(blendTex: c())``
        # -- and it is the only diagnostic: not a success, and not an S003 for
        # the unbound read (the node the extra diagnostic would come from is
        # already marked reads-before-let).
        result = compile_source(SEARCH + UNBOUND_USE)
        diagnostics = result["diagnostics"]
        self.assertEqual([d["code"] for d in diagnostics], ["S005"])
        self.assertEqual(diagnostics[0]["severity"], "error")
        self.assertEqual(diagnostics[0]["location"], {"line": 3, "column": 29})
        self.assertIn("blendMode", diagnostics[0]["message"])
        # The same refusal is a hard error for graph assembly, not a graph.
        with self.assertRaises(CompilationError) as raised:
            compile_graph(SEARCH + UNBOUND_USE)
        self.assertIn("Illegal chain structure", str(raised.exception))


if __name__ == "__main__":
    unittest.main()
