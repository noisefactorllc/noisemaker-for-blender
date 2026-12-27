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
"""

import sys
import unittest
from pathlib import Path

sys.path.insert(0, str(Path(__file__).resolve().parents[1] / "blender"))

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


def passes(body):
    return compile_graph(SEARCH + body)["passes"]


def by_effect(steps, effect):
    return [step for step in steps if step.get("effectKey") == effect]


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


if __name__ == "__main__":
    unittest.main()
