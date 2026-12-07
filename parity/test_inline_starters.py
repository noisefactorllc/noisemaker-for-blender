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


if __name__ == "__main__":
    unittest.main()
