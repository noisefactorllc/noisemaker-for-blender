"""Tests for particle emitter heightTex/diffuseTex forwarding on 2.x."""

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


class ParticleSurfacesTests(unittest.TestCase):
    def setUp(self):
        registry.load(force=True)
        ops.rebuild()
        ops.register_portable_effect({
            "name": "srcTex",
            "func": "srcTex",
            "namespace": "user",
            "starter": True,
            "globals": {},
            "shaders": {"main": {"glsl": "void main(){}"}},
            "passes": [{"name": "p", "program": "main", "inputs": {}, "outputs": {"fragColor": "outputTex"}}],
        })
        ops.register_portable_effect({
            "name": "emitSurf",
            "func": "emitSurf",
            "namespace": "user",
            "starter": True,
            "cooperatingGroups": [
                {"group": "particles", "role": "owner", "resources": {"global_xyz": "read-write"}}
            ],
            "textures": {"global_xyz": {"width": 64, "height": 64, "format": "rgba32f"}},
            "globals": {
                "heightTex": {"type": "surface", "default": "none", "colorModeUniform": "fieldActive"},
                "diffuseTex": {"type": "surface", "default": "none", "colorModeUniform": "diffuseActive"},
            },
            "shaders": {"main": {"glsl": "void main(){}"}},
            "passes": [
                {"name": "emit", "program": "main", "inputs": {"h": "heightTex", "d": "diffuseTex"}, "outputs": {"fragColor": "global_xyz"}},
                {"name": "out", "program": "main", "inputs": {"xyz": "global_xyz"}, "outputs": {"fragColor": "outputTex"}},
            ],
        })
        ops.register_portable_effect({
            "name": "behaveSurf",
            "func": "behaveSurf",
            "namespace": "user",
            "starter": False,
            "cooperatingGroups": [
                {"group": "particles", "role": "reader-writer", "resources": {"global_xyz": "read-write"}}
            ],
            "globals": {
                "heightTex": {"type": "surface", "default": "none", "colorModeUniform": "fieldActive"},
                "diffuseTex": {"type": "surface", "default": "none", "colorModeUniform": "diffuseActive"},
            },
            "shaders": {"main": {"glsl": "void main(){}"}},
            "passes": [
                {"name": "step", "program": "main", "inputs": {"xyz": "global_xyz", "h": "heightTex", "d": "diffuseTex"}, "outputs": {"fragColor": "global_xyz"}},
                {"name": "out", "program": "main", "inputs": {"inputTex": "inputTex"}, "outputs": {"fragColor": "outputTex"}},
            ],
        })

    def tearDown(self):
        registry.load(force=True)
        ops.rebuild()

    def test_emitter_forwards_surfaces_with_local_override_isolation(self):
        src = (
            "search user\n"
            "srcTex().write(o1)\n"
            "srcTex().write(o2)\n"
            "srcTex().write(o3)\n"
            "emitSurf(heightTex: o1, diffuseTex: o2)\n"
            "  .behaveSurf()\n"
            "  .behaveSurf(heightTex: o3, diffuseTex: none)\n"
            "  .behaveSurf()\n"
            "  .write(o0)\n"
            "render(o0)\n"
        )
        exp = expand(compile_dsl(src))
        steps = [p for p in exp["passes"] if p.get("effectFunc") == "behaveSurf" and p.get("name") == "step"]
        self.assertEqual(len(steps), 3)

        self.assertEqual(steps[0]["inputs"]["h"], "global_o1")
        self.assertEqual(steps[0]["inputs"]["d"], "global_o2")
        self.assertEqual(steps[0]["uniforms"]["fieldActive"], 1)
        self.assertEqual(steps[0]["uniforms"]["diffuseActive"], 1)

        self.assertEqual(steps[1]["inputs"]["h"], "global_o3")
        self.assertEqual(steps[1]["inputs"]["d"], "none")
        self.assertEqual(steps[1]["uniforms"]["fieldActive"], 1)
        self.assertEqual(steps[1]["uniforms"]["diffuseActive"], 0)

        self.assertEqual(steps[2]["inputs"]["h"], "global_o1")
        self.assertEqual(steps[2]["inputs"]["d"], "global_o2")
        self.assertEqual(steps[2]["uniforms"]["fieldActive"], 1)
        self.assertEqual(steps[2]["uniforms"]["diffuseActive"], 1)

    def test_second_emitter_resets_and_shaders_1_opts_out(self):
        src = (
            "search user\n"
            "srcTex().write(o1)\n"
            "emitSurf(heightTex: o1).behaveSurf().emitSurf(heightTex: none).behaveSurf().emitSurf().behaveSurf().write(o0)\n"
            "render(o0)\n"
        )
        exp = expand(compile_dsl(src))
        steps = [p for p in exp["passes"] if p.get("effectFunc") == "behaveSurf" and p.get("name") == "step"]
        self.assertEqual(len(steps), 3)
        self.assertEqual(steps[0]["inputs"]["h"], "global_o1")
        self.assertEqual(steps[0]["uniforms"]["fieldActive"], 1)
        self.assertEqual(steps[1]["inputs"]["h"], "none")
        self.assertEqual(steps[1]["uniforms"]["fieldActive"], 0)
        self.assertEqual(steps[2]["inputs"]["h"], "node_5_out")
        self.assertEqual(steps[2]["uniforms"]["fieldActive"], 1)

        src_1x = (
            "search user\n"
            "shaders 1\n"
            "srcTex().write(o1)\n"
            "emitSurf(heightTex: o1).behaveSurf().write(o0)\n"
            "render(o0)\n"
        )
        exp_1x = expand(compile_dsl(src_1x))
        b_1x = next(p for p in exp_1x["passes"] if p.get("effectFunc") == "behaveSurf" and p.get("name") == "step")
        self.assertEqual(b_1x["inputs"]["h"], "none")
        self.assertEqual(b_1x["uniforms"]["fieldActive"], 0)


if __name__ == "__main__":
    unittest.main()
