"""Tests for 2.x state scope isolation, cooperatingGroups, and _id state keys."""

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
from noisemaker_blender.compiler.expander import element_state_key, expand
from noisemaker_blender.runtime import inputs as runtime_inputs
from noisemaker_blender.runtime import pipeline as runtime_pipeline


class StateScopeTests(unittest.TestCase):
    def setUp(self):
        registry.load(force=True)
        ops.rebuild()

    def tearDown(self):
        registry.load(force=True)
        ops.rebuild()

    def _register(self, defn):
        ops.register_portable_effect(defn)

    def test_private_globals_isolate_on_2x_and_share_under_shaders_1(self):
        self._register({
            "name": "ca2d",
            "func": "ca2d",
            "namespace": "user",
            "starter": True,
            "textures": {"global_ca_state": {"width": 64, "height": 64, "format": "rgba16f"}},
            "globals": {},
            "shaders": {"main": {"glsl": "void main(){}"}},
            "passes": [
                {"name": "step", "program": "main", "inputs": {"s": "global_ca_state"}, "outputs": {"fragColor": "global_ca_state"}},
                {"name": "out", "program": "main", "inputs": {"s": "global_ca_state"}, "outputs": {"fragColor": "outputTex"}},
            ],
        })
        self._register({
            "name": "ca3d",
            "func": "ca3d",
            "namespace": "user",
            "starter": False,
            "textures": {"global_ca_state": {"width": 64, "height": 64, "format": "rgba16f"}},
            "globals": {},
            "shaders": {"main": {"glsl": "void main(){}"}},
            "passes": [
                {"name": "step", "program": "main", "inputs": {"inputTex": "inputTex", "s": "global_ca_state"}, "outputs": {"fragColor": "global_ca_state"}},
                {"name": "out", "program": "main", "inputs": {"s": "global_ca_state"}, "outputs": {"fragColor": "outputTex"}},
            ],
        })

        exp_2x = expand(compile_dsl("search user\nca2d().ca3d().write(o0)\nrender(o0)\n"))
        p0 = exp_2x["passes"][0]["outputs"]["fragColor"]
        p2 = exp_2x["passes"][2]["outputs"]["fragColor"]
        self.assertEqual(p0, "global_ca_state_chain_0")
        self.assertEqual(p2, "global_ca_state_chain_0_node_1")
        self.assertNotEqual(p0, p2)

        exp_1x = expand(compile_dsl("search user\nshaders 1\nca2d().ca3d().write(o0)\nrender(o0)\n"))
        self.assertEqual(exp_1x["passes"][0]["outputs"]["fragColor"], "global_ca_state_chain_0")
        self.assertEqual(exp_1x["passes"][2]["outputs"]["fragColor"], "global_ca_state_chain_0")

    def test_cooperating_groups_share_and_key_by_owner_id(self):
        self._register({
            "name": "fieldOwner",
            "func": "fieldOwner",
            "namespace": "user",
            "starter": True,
            "cooperatingGroups": [
                {"group": "flowField", "role": "owner", "resources": {"global_flow": "read-write"}}
            ],
            "textures": {"global_flow": {"width": 64, "height": 64, "format": "rgba16f"}},
            "globals": {},
            "shaders": {"main": {"glsl": "void main(){}"}},
            "passes": [
                {"name": "write", "program": "main", "inputs": {}, "outputs": {"fragColor": "global_flow"}},
                {"name": "out", "program": "main", "inputs": {"f": "global_flow"}, "outputs": {"fragColor": "outputTex"}},
            ],
        })
        self._register({
            "name": "fieldReader",
            "func": "fieldReader",
            "namespace": "user",
            "starter": False,
            "cooperatingGroups": [
                {"group": "flowField", "role": "reader", "resources": {"global_flow": "read"}}
            ],
            "globals": {},
            "shaders": {"main": {"glsl": "void main(){}"}},
            "passes": [
                {"name": "read", "program": "main", "inputs": {"inputTex": "inputTex", "f": "global_flow"}, "outputs": {"fragColor": "outputTex"}},
            ],
        })

        compiled = compile_dsl('search user\nfieldOwner(_id: "sim").fieldReader().write(o0)\nrender(o0)\n')
        self.assertEqual(compiled["diagnostics"], [])
        exp = expand(compiled)
        expected_key = element_state_key("sim", "user.fieldOwner")
        self.assertEqual(expected_key, "id_sim@user.fieldOwner")
        expected_tex = f"global_flow_{expected_key}"
        self.assertEqual(exp["passes"][0]["outputs"]["fragColor"], expected_tex)
        self.assertEqual(exp["passes"][2]["inputs"]["f"], expected_tex)
        self.assertEqual(exp["passes"][0]["stateId"], expected_key)
        self.assertEqual(exp["elementKeys"]["sim"]["key"], expected_key)
        self.assertEqual(len(exp["cooperatingBindings"]), 1)
        self.assertEqual(exp["cooperatingBindings"][0]["ownerKey"], expected_key)

    def test_element_id_keys_private_state_and_runtime_patterns(self):
        for name in ("simA", "simB"):
            self._register({
                "name": name,
                "func": name,
                "namespace": "user",
                "starter": True,
                "textures": {
                    "global_buf": {"width": {"param": "grid", "default": 64}, "height": 64, "format": "rgba16f"},
                    "scratch": {"width": 64, "height": 64, "format": "rgba16f"},
                },
                "globals": {"grid": {"type": "int", "default": 64, "uniform": "grid"}},
                "shaders": {"main": {"glsl": "void main(){}"}},
                "passes": [
                    {"name": "p0", "program": "main", "inputs": {"b": "global_buf"}, "outputs": {"fragColor": "scratch"}},
                    {"name": "p1", "program": "main", "inputs": {"s": "scratch"}, "outputs": {"fragColor": "outputTex"}},
                ],
            })

        e1 = expand(compile_dsl('search user\nsimA(_id: "pond").write(o0)\nrender(o0)\n'))
        e2 = expand(compile_dsl('search user\nsimB(_id: "pond").write(o0)\nrender(o0)\n'))
        self.assertIn("global_buf_id_pond@user.simA", e1["textureSpecs"])
        self.assertIn("id_pond@user.simA_scratch", e1["textureSpecs"])
        self.assertEqual(
            e1["textureSpecs"]["global_buf_id_pond@user.simA"]["width"]["param"],
            "grid_id_pond@user.simA",
        )
        self.assertIn("global_buf_id_pond@user.simB", e2["textureSpecs"])
        self.assertNotIn("global_buf_id_pond@user.simA", e2["textureSpecs"])

        self.assertTrue(runtime_pipeline._is_volume_size_uniform("volumeSize_id_v0@synth3d.noise3d"))
        self.assertIsNotNone(runtime_inputs._MESH.match("global_mesh0_positions_id_m0@render.meshLoader"))

    def test_builtin_loop_cooperates_on_2x(self):
        exp = expand(compile_dsl("search synth, render\nnoise().loopBegin().loopEnd().write(o0)\nrender(o0)\n"))
        begin_refs = [
            v for p in exp["passes"] if p.get("effectFunc") == "loopBegin"
            for v in list((p.get("inputs") or {}).values()) + list((p.get("outputs") or {}).values())
        ]
        end_refs = [
            v for p in exp["passes"] if p.get("effectFunc") == "loopEnd"
            for v in list((p.get("inputs") or {}).values()) + list((p.get("outputs") or {}).values())
        ]
        self.assertIn("global_accum_chain_0", begin_refs)
        self.assertIn("global_accum_chain_0", end_refs)

    def test_2x_particle_behavior_isolates_private_base_color_while_sharing_particles(self):
        self._register({
            "name": "customParticleStep",
            "func": "customParticleStep",
            "namespace": "user",
            "starter": False,
            "cooperatingGroups": [
                {
                    "group": "particles",
                    "role": "reader-writer",
                    "resources": {
                        "global_xyz": "read-write",
                        "global_vel": "read-write",
                        "global_rgba": "read-write",
                    },
                }
            ],
            "textures": {
                "global_custom_base_color": {
                    "width": {"param": "stateSize", "inherit": True, "default": 256},
                    "height": {"param": "stateSize", "inherit": True, "default": 256},
                    "format": "rgba8",
                }
            },
            "globals": {},
            "shaders": {"agent": {"glsl": "void main(){}"}},
            "passes": [
                {
                    "name": "agent",
                    "program": "agent",
                    "inputs": {
                        "inputTex": "inputTex",
                        "xyzTex": "global_xyz",
                        "baseColorTex": "global_custom_base_color",
                    },
                    "outputs": {
                        "outXYZ": "global_xyz",
                        "outBaseColor": "global_custom_base_color",
                    },
                }
            ],
        })
        exp = expand(compile_dsl(
            "search synth, render, user\n"
            "solid(color: #00ff00).pointsEmit().customParticleStep().write(o0)\n"
            "render(o0)\n"
        ))
        step_passes = [p for p in exp["passes"] if p.get("effectKey") == "user.customParticleStep"]
        self.assertEqual(len(step_passes), 1)
        self.assertEqual(step_passes[0]["inputs"]["xyzTex"], "global_xyz_node_1")
        self.assertEqual(step_passes[0]["outputs"]["outBaseColor"], "global_custom_base_color_chain_0")
        self.assertEqual(
            exp["textureSpecs"]["global_custom_base_color_chain_0"]["width"]["param"],
            "stateSize_node_1",
        )


if __name__ == "__main__":
    unittest.main()
