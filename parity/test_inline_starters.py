"""Tests for 2.x inline starters, automatic input binding, volumeSize isolation, and shaders 1 S005."""

from __future__ import annotations

import os
import sys
import unittest

_REPO = os.path.dirname(os.path.dirname(os.path.abspath(__file__)))
_BLENDER_DIR = os.path.join(_REPO, "blender")
if _BLENDER_DIR not in sys.path:
    sys.path.insert(0, _BLENDER_DIR)

from noisemaker_blender.compiler import ops, registry
from noisemaker_blender.compiler.compile import compile as compile_dsl
from noisemaker_blender.compiler.expander import expand


class InlineStartersTests(unittest.TestCase):
    def setUp(self):
        registry.load(force=True)
        ops.rebuild()

    def tearDown(self):
        registry.load(force=True)
        ops.rebuild()

    def test_inline_starter_binds_first_unset_surface_and_preserves_authored(self):
        ops.register_portable_effect({
            "name": "genA",
            "func": "genA",
            "namespace": "user",
            "starter": True,
            "globals": {},
            "shaders": {"main": {"glsl": "void main(){}"}},
            "passes": [{"name": "p", "program": "main", "inputs": {}, "outputs": {"fragColor": "outputTex"}}],
        })
        ops.register_portable_effect({
            "name": "starterDual",
            "func": "starterDual",
            "namespace": "user",
            "starter": True,
            "globals": {
                "firstTex": {"type": "surface", "default": "none", "colorModeUniform": "firstActive"},
                "secondTex": {"type": "surface", "default": "none", "colorModeUniform": "secondActive"},
            },
            "shaders": {"main": {"glsl": "void main(){}"}},
            "passes": [{
                "name": "p",
                "program": "main",
                "inputs": {"a": "firstTex", "b": "secondTex"},
                "outputs": {"fragColor": "outputTex"},
            }],
        })

        compiled = compile_dsl("search user\ngenA().starterDual().write(o0)\nrender(o0)\n")
        self.assertEqual(compiled["diagnostics"], [])
        step = compiled["plans"][0]["chain"][1]
        self.assertTrue(step.get("inlineStarter"))
        self.assertEqual(step.get("from"), 0)

        exp = expand(compiled)
        self.assertEqual(exp["passes"][1]["inputs"]["a"], "node_0_out")
        self.assertEqual(exp["passes"][1]["inputs"]["b"], "none")
        self.assertEqual(exp["passes"][1]["uniforms"]["firstActive"], 1)
        self.assertEqual(exp["passes"][1]["uniforms"]["secondActive"], 0)

        # Authored firstTex is preserved; upstream binds to secondTex.
        compiled2 = compile_dsl(
            "search user\ngenA().write(o1)\ngenA().starterDual(firstTex: o1).write(o0)\nrender(o0)\n"
        )
        self.assertEqual(compiled2["diagnostics"], [])
        exp2 = expand(compiled2)
        dual_pass = next(p for p in exp2["passes"] if p.get("effectFunc") == "starterDual")
        self.assertEqual(dual_pass["inputs"]["a"], "global_o1")
        self.assertEqual(dual_pass["inputs"]["b"], "node_2_out")
        self.assertEqual(dual_pass["uniforms"]["firstActive"], 1)
        self.assertEqual(dual_pass["uniforms"]["secondActive"], 1)

    def test_inline_starter_replaces_chain_on_2x_and_shaders_1_emits_s005(self):
        ops.register_portable_effect({
            "name": "plainGen",
            "func": "plainGen",
            "namespace": "user",
            "starter": True,
            "globals": {},
            "shaders": {"main": {"glsl": "void main(){}"}},
            "passes": [{"name": "p", "program": "main", "inputs": {}, "outputs": {"fragColor": "outputTex"}}],
        })
        c_2x = compile_dsl("search user\nplainGen().plainGen().write(o0)\nrender(o0)\n")
        self.assertEqual(c_2x["diagnostics"], [])

        c_1x = compile_dsl("search user\nshaders 1\nplainGen().plainGen().write(o0)\nrender(o0)\n")
        self.assertIn("S005", [d["code"] for d in c_1x["diagnostics"]])
        self.assertIsNone(c_1x["plans"][0]["chain"][1]["from"])
        self.assertNotIn("inlineStarter", c_1x["plans"][0]["chain"][1])

    def test_inline_3d_starter_isolates_volume_size(self):
        ops.register_portable_effect({
            "name": "volGen",
            "func": "volGen",
            "namespace": "user",
            "starter": True,
            "textures": {
                "volAtlas": {
                    "width": {"param": "volumeSize", "default": 32},
                    "height": {"param": "volumeSize", "default": 32},
                    "format": "rgba16f",
                }
            },
            "outputTex3d": "volAtlas",
            "globals": {
                "volumeSize": {"type": "int", "default": 32, "uniform": "volumeSize"},
            },
            "shaders": {"main": {"glsl": "void main(){}"}},
            "passes": [{"name": "p", "program": "main", "inputs": {}, "outputs": {"fragColor": "volAtlas"}}],
        })
        c = compile_dsl(
            "search user\nvolGen(volumeSize: 32).volGen(volumeSize: 64).write3d(vol0, none).write(o0)\nrender(o0)\n"
        )
        exp = expand(c)
        self.assertEqual(exp["passes"][0]["uniforms"]["volumeSize"], 32)
        self.assertEqual(exp["passes"][1]["uniforms"]["volumeSize"], 64)
        self.assertNotIn("inheritsVolumeSize", exp["passes"][1])
        self.assertEqual(exp["textureSpecs"]["node_0_volAtlas"]["width"]["param"], "volumeSize_chain_0")
        self.assertEqual(exp["textureSpecs"]["node_1_volAtlas"]["width"]["param"], "volumeSize_chain_0_node_1")

    def test_solid_replacing_3d_starter_renders_2d_color_not_volume(self):
        compiled = compile_dsl(
            "search synth, synth3d\n"
            "noise3d(volumeSize: x16).solid(color: #00ff00).write(o0)\n"
            "render(o0)\n"
        )
        self.assertEqual(compiled["diagnostics"], [])
        chain = compiled["plans"][0]["chain"]
        self.assertEqual([s["op"] for s in chain[:2]], ["synth3d.noise3d", "synth.solid"])
        self.assertEqual(chain[0]["args"]["volumeSize"], 16)
        self.assertTrue(chain[1]["inlineStarter"])

        exp = expand(compiled)
        self.assertEqual(exp["errors"], [])
        solid = next(p for p in exp["passes"] if p.get("effectFunc") == "solid")
        blit = exp["passes"][-1]

        # The starter's atlas is 16x256 (volumeSize x volumeSize^2)...
        atlas = exp["textureSpecs"]["node_0_volumeCache"]
        self.assertEqual(atlas["width"]["param"], "volumeSize_chain_0")
        self.assertEqual(atlas["height"]["power"], 2)
        noise3d = next(p for p in exp["passes"] if p.get("effectFunc") == "noise3d")
        self.assertEqual(noise3d["uniforms"]["volumeSize_chain_0"], 16)

        # ...while the 2D solid that replaces it renders at screen size and
        # inherits neither the volume texture, its size scope, nor a volume input.
        self.assertEqual(solid["outputs"], {"color": "node_1_out"})
        self.assertNotIn("node_1_volumeCache", exp["textureSpecs"])
        self.assertEqual(solid["inputs"], {})
        self.assertNotIn("inheritsVolumeSize", solid)
        self.assertIsNone(solid.get("scopedParams"))
        self.assertEqual([p["id"] for p in exp["passes"]
                          if "node_0_volumeCache" in (p.get("inputs") or {}).values()], [])

        # The render surface is the solid's 2D output.
        self.assertEqual(exp["renderSurface"], "o0")
        self.assertEqual(blit["inputs"], {"src": "node_1_out"})

        # Final colour: solid.frag emits vec4(color * alpha, alpha), so the
        # rendered pixel is opaque green from the 2D solid, not volume texels.
        red, green, blue, _ = solid["uniforms"]["color"]
        alpha = solid["uniforms"]["alpha"]
        self.assertEqual([red * alpha, green * alpha, blue * alpha, alpha], [0, 1, 0, 1])


if __name__ == "__main__":
    unittest.main()
