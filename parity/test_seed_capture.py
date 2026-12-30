#!/usr/bin/env python3
"""A nested blend argument resolves before the rebinding let takes the name.

Production Python regression: in

    search synth, mixer
    seed 7
    let c = noise()
    let c = blendMode(blendTex: c())
    noise().c().noise().write(o0)
    render(o0)

the ``c()`` passed as ``blendTex`` must capture the *first* ``let c = noise()``
(its declaration), even though the enclosing let rebinds the name ``c`` to the
blend itself.  The graph must therefore be step-for-step identical, apart from
``id``/``source``, to the same program naming the second let ``d`` and using
``d()``.  The rebinding must not re-draw the nested texture (which would shift
the outer seeds off the renamed variant's draws).
"""

import sys
import unittest
from pathlib import Path

sys.path.insert(0, str(Path(__file__).resolve().parents[1] / "blender"))

from noisemaker_blender.compiler import compile_graph  # noqa: E402

SEARCH = "search synth, mixer\nseed 7\n"

REBIND = ('let c = noise()\n'
          'let c = blendMode(blendTex: c())\n'
          'noise().c().noise().write(o0)\n'
          'render(o0)')

RENAMED = ('let c = noise()\n'
           'let d = blendMode(blendTex: c())\n'
           'noise().d().noise().write(o0)\n'
           'render(o0)')

# The saved ``c()`` used a second time after the rebinding let: it must resolve
# to the same declaration pass (node_1) as its first use, and the rebinding must
# not re-draw it -- one ``synth.noise`` for ``let c = noise()`` however many
# times the name is read.
REUSED = ('let c = noise()\n'
          'let d = blendMode(blendTex: c())\n'
          'noise().d().c().write(o0)\n'
          'render(o0)')


def steps(body):
    """Pass-level view of the compiled graph: effect, seed, inputs, outputs."""
    graph = compile_graph(SEARCH + body)
    return [{
        "effect": render_pass.get("effectKey"),
        "seed": render_pass["uniforms"].get("seed"),
        "inputs": dict(render_pass["inputs"]),
        "outputs": dict(render_pass["outputs"]),
    } for render_pass in graph["passes"]]


class SeedCaptureTests(unittest.TestCase):
    def test_actual_steps_are_noise_noise_blend_noise_write(self):
        effects = [step["effect"] for step in steps(REBIND)]
        self.assertEqual(
            effects,
            ["synth.noise", "synth.noise", "mixer.blendMode", "synth.noise", None],
        )

    def test_nested_texture_resolves_to_the_first_noise(self):
        bound = steps(REBIND)
        blend = bound[2]
        self.assertEqual(blend["effect"], "mixer.blendMode")
        # blendTex is the second input of the mixer.blendMode pass.
        self.assertEqual(blend["inputs"],
                         {"inputTex": "node_0_out", "tex": "node_1_out"})
        # node_1 is the pass expanded from the FIRST `let c = noise()`; the
        # rebinding let is node_2, so the argument did not capture itself.
        self.assertEqual(bound[1]["effect"], "synth.noise")
        self.assertEqual(bound[1]["outputs"], {"fragColor": "node_1_out"})
        # ...and it is not one of the two chain noises around the call.
        self.assertNotEqual(blend["inputs"]["tex"], bound[0]["outputs"]["fragColor"])
        self.assertNotEqual(blend["inputs"]["tex"], bound[3]["outputs"]["fragColor"])

    def test_outer_seeds_match_the_renamed_variant(self):
        rebind = steps(REBIND)
        renamed = steps(RENAMED)
        self.assertEqual(len(rebind), len(renamed))
        self.assertEqual([s["seed"] for s in rebind],
                         [s["seed"] for s in renamed])
        self.assertEqual([s["effect"] for s in rebind],
                         [s["effect"] for s in renamed])

    def test_rebinding_binds_the_same_tex_as_the_renamed_let(self):
        self.assertEqual(steps(REBIND)[2]["inputs"], steps(RENAMED)[2]["inputs"])

    def test_full_graph_agrees_apart_from_source_identity(self):
        rebind = compile_graph(SEARCH + REBIND)
        renamed = compile_graph(SEARCH + RENAMED)
        for key in ("passes", "programs", "allocations", "textures", "renderSurface"):
            self.assertEqual(rebind[key], renamed[key], key)
        self.assertNotEqual(rebind["id"], renamed["id"])

    def test_repeated_use_of_the_saved_name_reexpands_with_its_own_seed(self):
        reused = steps(REUSED)
        renamed = steps(RENAMED)
        # The argument's ``c()`` still captures the declaration pass node_1.
        self.assertEqual(reused[2]["inputs"],
                         {"inputTex": "node_0_out", "tex": "node_1_out"})
        # A second use of the saved name re-expands the same chain into a new
        # pass (node_3, not node_1) but draws the declaration's seed again, so
        # the earlier steps keep their seeds; a literally written ``.noise()``
        # in that position would draw the next seed instead (61 vs 83).
        self.assertEqual([step["effect"] for step in reused],
                         ["synth.noise", "synth.noise", "mixer.blendMode",
                          "synth.noise", None])
        self.assertEqual(reused[3]["outputs"], {"fragColor": "node_3_out"})
        self.assertEqual(reused[3]["seed"], reused[1]["seed"])
        self.assertNotEqual(reused[3]["outputs"], reused[1]["outputs"])
        self.assertNotEqual(renamed[3]["seed"], reused[3]["seed"])
        # The seeds of everything drawn before the reuse are unaffected.
        self.assertEqual([step["seed"] for step in reused[:3]],
                         [step["seed"] for step in renamed[:3]])

    def test_compiling_twice_draws_the_same_seeds(self):
        self.assertEqual(steps(REBIND), steps(REBIND))


if __name__ == "__main__":
    unittest.main()
