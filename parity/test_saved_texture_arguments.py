#!/usr/bin/env python3
"""A surface argument saved before a rebinding keeps the texture it captured.

Engine reference (2.x):

    search synth, mixer
    seed 7
    let c = noise(octaves: 3)
    let a = blendMode(blendTex: c())
    let c = noise(octaves: 5)      # rebinding after the save
    solid().a().write(o0)
    render(o0)

The ``c()`` bound to ``blendTex`` is the call in force when ``a`` was
declared, so the inner producer is ``synth.noise`` at seed 83 / octaves 3 --
not the later ``noise(octaves: 5)`` at seed 22.  A control that binds
``octaves: 5`` before saving ``a`` compiles the same shape at octaves 5, which
separates "kept the saved argument" from "re-read the final binding".

``let n = noise`` / ``let n = perlin`` checks that the saved argument keeps the
effect as well as the values: the pass stays ``synth.noise`` and no
``synth.perlin`` pass is emitted.

Assertions read the public ``compile_graph`` and pin literal uniform values and
the pass-to-pass texture binding, so a change to the capture shows up here.
Further cases: a second capture written after the rebind keeps the new values
while the saved one keeps the old, a rebinding of a *value* let read inside the
saved chain (``octaves: oct``) is captured too, and a copy of the saved effect
(``let e = c`` / ``let d = e``) still resolves to the octaves-3 producer.
"""
import os
import sys
import unittest

HERE = os.path.dirname(os.path.abspath(__file__))
ROOT = os.path.dirname(HERE)
sys.path.insert(0, os.path.join(ROOT, "blender"))

from noisemaker_blender.compiler import compile_graph  # noqa: E402

HEADER = "search synth, mixer\nseed 7\n"


def passes(body):
    return compile_graph(HEADER + body)["passes"]


def by_key(graph_passes, key):
    return [p for p in graph_passes if p.get("effectKey") == key]


class SavedTextureArgument(unittest.TestCase):
    def test_rebinding_keeps_the_captured_noise(self):
        graph = passes(
            "let c = noise(octaves: 3)\n"
            "let a = blendMode(blendTex: c())\n"
            "let c = noise(octaves: 5)\n"
            "solid().a().write(o0)\n"
            "render(o0)"
        )
        noise = by_key(graph, "synth.noise")
        self.assertEqual(len(noise), 1)
        self.assertEqual(noise[0]["uniforms"]["seed"], 83)
        self.assertEqual(noise[0]["uniforms"]["octaves"], 3)
        self.assertNotIn(22, [p["uniforms"].get("seed") for p in noise])

        blend = by_key(graph, "mixer.blendMode")
        self.assertEqual(len(blend), 1)
        self.assertEqual(blend[0]["uniforms"]["seed"], 83)
        self.assertEqual(blend[0]["uniforms"]["octaves"], 3)
        # blendTex resolves to the captured producer, not a second texture.
        self.assertEqual(blend[0]["inputs"]["tex"],
                         noise[0]["outputs"]["fragColor"])
        self.assertNotEqual(blend[0]["inputs"]["tex"],
                            blend[0]["inputs"]["inputTex"])

    def test_control_binds_octaves_five_before_the_save(self):
        graph = passes(
            "let c = noise(octaves: 5)\n"
            "let a = blendMode(blendTex: c())\n"
            "let c = noise(octaves: 3)\n"
            "solid().a().write(o0)\n"
            "render(o0)"
        )
        noise = by_key(graph, "synth.noise")
        self.assertEqual(len(noise), 1)
        self.assertEqual(noise[0]["uniforms"]["seed"], 83)
        self.assertEqual(noise[0]["uniforms"]["octaves"], 5)
        blend = by_key(graph, "mixer.blendMode")
        self.assertEqual(blend[0]["uniforms"]["octaves"], 5)
        self.assertEqual(blend[0]["inputs"]["tex"],
                         noise[0]["outputs"]["fragColor"])

    def test_rebinding_after_the_save_does_not_leak_into_a_later_capture(self):
        # The saved ``a`` keeps octaves 3 while a second capture written after
        # the rebinding takes the new octaves 5 -- two producers, two seeds.
        graph = passes(
            "let c = noise(octaves: 3)\n"
            "let a = blendMode(blendTex: c())\n"
            "let c = noise(octaves: 5)\n"
            "solid().a().write(o0)\n"
            "solid().blendMode(blendTex: c()).write(o1)\n"
            "render(o0)"
        )
        noise = by_key(graph, "synth.noise")
        self.assertEqual(
            [(p["uniforms"]["seed"], p["uniforms"]["octaves"]) for p in noise],
            [(83, 3), (22, 5)],
        )
        blend = by_key(graph, "mixer.blendMode")
        self.assertEqual(
            [(p["uniforms"]["seed"], p["uniforms"]["octaves"]) for p in blend],
            [(83, 3), (22, 5)],
        )
        # Each blend reads the producer that was in force when it was saved.
        self.assertEqual(blend[0]["inputs"]["tex"], noise[0]["outputs"]["fragColor"])
        self.assertEqual(blend[1]["inputs"]["tex"], noise[1]["outputs"]["fragColor"])
        self.assertNotEqual(noise[0]["outputs"]["fragColor"],
                            noise[1]["outputs"]["fragColor"])

    def test_value_rebinding_inside_the_saved_chain_is_captured_too(self):
        # The saved producer reads ``oct`` through a let; the later rebinding
        # of that value must not reach into the already-saved argument.
        graph = passes(
            "let oct = 3\n"
            "let c = noise(octaves: oct)\n"
            "let a = blendMode(blendTex: c())\n"
            "let oct = 5\n"
            "solid().a().write(o0)\n"
            "render(o0)"
        )
        noise = by_key(graph, "synth.noise")
        self.assertEqual(len(noise), 1)
        self.assertEqual(noise[0]["uniforms"]["seed"], 83)
        self.assertEqual(noise[0]["uniforms"]["octaves"], 3)
        blend = by_key(graph, "mixer.blendMode")
        self.assertEqual(blend[0]["inputs"]["tex"], noise[0]["outputs"]["fragColor"])

    def test_copy_of_the_saved_effect_is_captured_before_the_rebind(self):
        # ``let e = c`` / ``let d = e`` then ``d()``: the copy still means the
        # octaves-3 noise, and no octaves-5 pass is emitted at all.
        graph = passes(
            "let c = noise(octaves: 3)\n"
            "let e = c\n"
            "let d = e\n"
            "let a = blendMode(blendTex: d())\n"
            "let c = noise(octaves: 5)\n"
            "solid().a().write(o0)\n"
            "render(o0)"
        )
        noise = by_key(graph, "synth.noise")
        self.assertEqual(len(noise), 1)
        self.assertEqual(noise[0]["uniforms"]["seed"], 83)
        self.assertEqual(noise[0]["uniforms"]["octaves"], 3)
        blend = by_key(graph, "mixer.blendMode")
        self.assertEqual(len(blend), 1)
        self.assertEqual(blend[0]["inputs"]["tex"], noise[0]["outputs"]["fragColor"])

    def test_effect_binding_survives_noise_to_perlin(self):
        graph = passes(
            "let n = noise\n"
            "let a = blendMode(blendTex: n())\n"
            "let n = perlin\n"
            "solid().a().write(o0)\n"
            "render(o0)"
        )
        self.assertEqual(by_key(graph, "synth.perlin"), [])
        noise = by_key(graph, "synth.noise")
        self.assertEqual(len(noise), 1)
        self.assertEqual(noise[0]["uniforms"]["seed"], 61)
        self.assertEqual(noise[0]["uniforms"]["octaves"], 2)
        blend = by_key(graph, "mixer.blendMode")
        self.assertEqual(len(blend), 1)
        self.assertEqual(blend[0]["inputs"]["tex"],
                         noise[0]["outputs"]["fragColor"])


if __name__ == "__main__":
    unittest.main()
