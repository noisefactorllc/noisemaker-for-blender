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


    _HEADER = "search synth, filter, render, points, mixer\n"

    _LABELLED = "noise(seed: 7).pointsEmit(_id: \"emit\").life().pointsRender().write(o0)\nrender(o0)\n"
    _CONTROL = "noise(seed: 7).pointsEmit().life().pointsRender().write(o0)\nrender(o0)\n"

    def _passes(self, source):
        return expand(compile_dsl(self._HEADER + source))["passes"]

    @staticmethod
    def _one(passes, func, name):
        found = [p for p in passes if p.get("effectFunc") == func and p.get("name") == name]
        assert len(found) == 1, (func, name, len(found))
        return found[0]

    def test_named_emitter_resources_survive_life_and_points_render(self):
        exp = expand(compile_dsl(self._HEADER + self._LABELLED))
        passes = exp["passes"]
        emit = "id_emit@render.pointsEmit"
        xyz, vel, rgba = ("global_xyz_" + emit, "global_vel_" + emit, "global_rgba_" + emit)

        init = self._one(passes, "pointsEmit", "init")
        self.assertEqual(init["inputs"]["xyzTex"], xyz)
        self.assertEqual(init["inputs"]["velTex"], vel)
        self.assertEqual(init["inputs"]["rgbaTex"], rgba)

        # life is a modifier: it reads the emitter's identity resources untouched.
        for name in ("baseColor", "agent"):
            life = self._one(passes, "life", name)
            self.assertEqual(life["inputs"]["xyzTex"], xyz, name)
            self.assertEqual(life["inputs"]["rgbaTex"], rgba, name)
        self.assertEqual(self._one(passes, "life", "agent")["inputs"]["velTex"], vel)

        # pointsRender consumes the same identity, and only position/colour.
        for name in ("deposit_0", "deposit_1", "deposit_2"):
            dep = self._one(passes, "pointsRender", name)
            self.assertEqual(dep["inputs"]["xyzTex"], xyz, name)
            self.assertEqual(dep["inputs"]["rgbaTex"], rgba, name)
            self.assertNotIn("velTex", dep["inputs"], name)
            for value in dep["inputs"].values():
                self.assertNotIn("global_vel", str(value), name)

        # Modifier-owned state stays chain-scoped, not emitter-identity-scoped.
        states = exp["stepStateKeys"]
        by_op = {v["op"]: v["state"] for v in states.values()}
        self.assertEqual(set(by_op), {"synth.noise", "render.pointsEmit", "points.life", "render.pointsRender"})
        self.assertEqual(by_op["points.life"]["global_life_data"], "global_life_data_chain_0")
        self.assertEqual(by_op["points.life"]["global_life_base_color"], "global_life_base_color_chain_0")
        self.assertEqual(by_op["render.pointsRender"]["global_points_trail"], "global_points_trail_chain_0")
        self.assertEqual(by_op["render.pointsEmit"]["global_xyz"], xyz)

        # Every particle binding still points at the labelled emitter as owner.
        for binding in exp["cooperatingBindings"]:
            self.assertEqual(binding["ownerIdentity"], "emit", binding)

    def test_unlabelled_control_uses_node_scoped_particle_resources(self):
        passes = self._passes(self._CONTROL)
        xyz, vel, rgba = ("global_xyz_node_1", "global_vel_node_1", "global_rgba_node_1")
        init = self._one(passes, "pointsEmit", "init")
        self.assertEqual(init["inputs"]["xyzTex"], xyz)
        self.assertEqual(init["inputs"]["velTex"], vel)
        self.assertEqual(init["inputs"]["rgbaTex"], rgba)
        self.assertEqual(self._one(passes, "life", "agent")["inputs"]["xyzTex"], xyz)
        dep = self._one(passes, "pointsRender", "deposit_0")
        self.assertEqual(dep["inputs"]["xyzTex"], xyz)
        self.assertEqual(dep["inputs"]["rgbaTex"], rgba)
        self.assertNotIn("velTex", dep["inputs"])

    def _behave_steps(self, source):
        exp = expand(compile_dsl(source))
        return [(p["inputs"], p["uniforms"]) for p in exp["passes"]
                if p.get("effectFunc") == "behaveSurf" and p.get("name") == "step"]

    _SURF_HEADER = "search user\nsrcTex().write(o1)\nsrcTex().write(o2)\n"

    def test_labelled_emitters_do_not_share_surface_state(self):
        src = (self._SURF_HEADER
               + 'emitSurf(_id: "a", heightTex: o1, diffuseTex: o2).behaveSurf().write(o3)\n'
               + 'emitSurf(_id: "b", heightTex: o2, diffuseTex: o1).behaveSurf().write(o4)\n'
               + "render(o3)\n")
        steps = self._behave_steps(src)
        self.assertEqual(len(steps), 2)
        self.assertEqual(steps[0][0]["h"], "global_o1")
        self.assertEqual(steps[0][0]["d"], "global_o2")
        self.assertEqual(steps[1][0]["h"], "global_o2")
        self.assertEqual(steps[1][0]["d"], "global_o1")

    def test_inherited_surfaces_survive_unrelated_filter_steps(self):
        src = (self._SURF_HEADER.replace("search user", "search user, filter")
               + "emitSurf(heightTex: o1, diffuseTex: o2).blur().behaveSurf()"
               + "  .behaveSurf().write(o3)\nrender(o3)\n")
        steps = self._behave_steps(src)
        self.assertEqual(len(steps), 2)
        for inputs, uniforms in steps:
            self.assertEqual(inputs["h"], "global_o1")
            self.assertEqual(inputs["d"], "global_o2")
            self.assertEqual(uniforms["fieldActive"], 1)
            self.assertEqual(uniforms["diffuseActive"], 1)

    def test_surface_activity_flag_tracks_none_binding(self):
        for height, diffuse in (("o1", "o2"), ("none", "o2"), ("o1", "none"),
                                ("none", "none"), ('"none"', '"none"')):
            with self.subTest(heightTex=height, diffuseTex=diffuse):
                src = (self._SURF_HEADER
                       + "emitSurf(heightTex: %s, diffuseTex: %s).behaveSurf()"
                         ".write(o3)\nrender(o3)\n" % (height, diffuse))
                steps = self._behave_steps(src)
                self.assertEqual(len(steps), 1)
                inputs, uniforms = steps[0]
                self.assertEqual(uniforms["fieldActive"], 0 if inputs["h"] == "none" else 1)
                self.assertEqual(uniforms["diffuseActive"], 0 if inputs["d"] == "none" else 1)

    def test_per_step_surface_override_reverts_to_the_emitter_default(self):
        src = (self._SURF_HEADER
               + "emitSurf(heightTex: o1).write(o3).behaveSurf(heightTex: o2)"
                 ".behaveSurf().write(o4)\nrender(o4)\n")
        steps = self._behave_steps(src)
        self.assertEqual(len(steps), 2)
        self.assertEqual(steps[0][0]["h"], "global_o2")
        self.assertEqual(steps[1][0]["h"], "global_o1")
        self.assertEqual(steps[1][1]["fieldActive"], 1)

    def test_emitter_without_surface_args_binds_no_caller_surface(self):
        # The compiler implicitly feeds a caller/output surface into a plain
        # surface global. A particle emitter must not inherit that: its
        # stateSize-named global_xyz is emitter-owned scratch, and binding a
        # chain surface would both sample the wrong texture and report the
        # field as active when nothing was authored.
        for label, src in (
            ("no arguments", "emitSurf().behaveSurf()"),
            ("diffuse only", "emitSurf(diffuseTex: o2).behaveSurf()"),
        ):
            with self.subTest(case=label):
                steps = self._behave_steps(
                    self._SURF_HEADER + src + ".write(o3)\nrender(o3)\n")
                self.assertEqual(len(steps), 1)
                inputs, uniforms = steps[0]
                self.assertEqual(inputs["h"], "none")
                self.assertEqual(uniforms["fieldActive"], 0)
                self.assertEqual(inputs["d"], "none" if label == "no arguments" else "global_o2")
                self.assertEqual(uniforms["diffuseActive"], 0 if label == "no arguments" else 1)



if __name__ == "__main__":
    unittest.main()
