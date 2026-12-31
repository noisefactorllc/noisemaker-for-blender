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

    def test_inline_starter_binds_only_surface_type_and_zeroes_absent_modes(self):
        # Automatic binding must respect the declared global type: an upstream
        # 2D output feeds the single `surface` slot and never a `volume` /
        # `geometry` slot, and slots with no upstream keep "none" with their
        # colorMode uniform at 0 (else the shader samples an absent texture).
        ops.register_portable_effect({
            "name": "typedMix",
            "func": "typedMix",
            "namespace": "user",
            "starter": True,
            "globals": {
                "surfaceTex": {"type": "surface", "default": "none", "colorModeUniform": "surfaceActive"},
                "volumeTex": {"type": "volume", "default": "none"},
                "geoTex": {"type": "geometry", "default": "none"},
            },
            "shaders": {"main": {"glsl": "void main(){}"}},
            "passes": [{
                "name": "p",
                "program": "main",
                "inputs": {"s": "surfaceTex", "v": "volumeTex", "g": "geoTex"},
                "outputs": {"fragColor": "outputTex"},
            }],
        })
        ops.register_portable_effect({
            "name": "genT",
            "func": "genT",
            "namespace": "user",
            "starter": True,
            "globals": {},
            "shaders": {"main": {"glsl": "void main(){}"}},
            "passes": [{"name": "p", "program": "main", "inputs": {}, "outputs": {"fragColor": "outputTex"}}],
        })

        compiled = compile_dsl("search user\ngenT().write(o1)\ngenT().typedMix().write(o0)\nrender(o0)\n")
        self.assertEqual(compiled["diagnostics"], [])
        exp = expand(compiled)
        mixed = next(p for p in exp["passes"] if p.get("effectFunc") == "typedMix")
        self.assertEqual(mixed["inputs"], {"s": "node_2_out", "v": "none", "g": "none"})
        self.assertEqual(mixed["uniforms"]["surfaceActive"], 1)
        self.assertNotIn("volumeActive", mixed["uniforms"])

        # No upstream at all: the surface slot stays "none" and mode 0.
        bare = expand(compile_dsl("search user\ntypedMix().write(o0)\nrender(o0)\n"))
        bare_pass = next(p for p in bare["passes"] if p.get("effectFunc") == "typedMix")
        self.assertEqual(bare_pass["inputs"], {"s": "none", "v": "none", "g": "none"})
        self.assertEqual(bare_pass["uniforms"]["surfaceActive"], 0)

    def test_authored_none_suppresses_autobind_for_typed_slot(self):
        # An explicit `surfaceTex: none` is an authored input, so auto-binding
        # must leave the slot at "none" and keep its colorMode uniform at 0
        # instead of pulling the upstream surface in. Without the authored-
        # input guard the starter would silently sample the replaced chain.
        ops.register_portable_effect({
            "name": "typedTwo",
            "func": "typedTwo",
            "namespace": "user",
            "starter": True,
            "globals": {
                "surfaceTex": {"type": "surface", "default": "none", "colorModeUniform": "surfaceActive"},
                "volumeTex": {"type": "volume", "default": "none", "colorModeUniform": "volumeActive"},
            },
            "shaders": {"main": {"glsl": "void main(){}"}},
            "passes": [{
                "name": "p",
                "program": "main",
                "inputs": {"s": "surfaceTex", "v": "volumeTex"},
                "outputs": {"fragColor": "outputTex"},
            }],
        })
        ops.register_portable_effect({
            "name": "genTwo",
            "func": "genTwo",
            "namespace": "user",
            "starter": True,
            "globals": {},
            "shaders": {"main": {"glsl": "void main(){}"}},
            "passes": [{"name": "p", "program": "main", "inputs": {}, "outputs": {"fragColor": "outputTex"}}],
        })

        compiled = compile_dsl(
            "search user\ngenTwo().write(o1)\ngenTwo().typedTwo(surfaceTex: none).write(o0)\nrender(o0)\n"
        )
        self.assertEqual(compiled["diagnostics"], [])
        exp = expand(compiled)
        two = next(p for p in exp["passes"] if p.get("effectFunc") == "typedTwo")
        self.assertEqual(two["inputs"], {"s": "none", "v": "none"})
        self.assertEqual(two["uniforms"]["surfaceActive"], 0)
        self.assertEqual(two["uniforms"]["volumeActive"], 0)

        # Control: with no authored argument the same chain does auto-bind.
        auto = expand(compile_dsl(
            "search user\ngenTwo().write(o1)\ngenTwo().typedTwo().write(o0)\nrender(o0)\n"
        ))
        auto_two = next(p for p in auto["passes"] if p.get("effectFunc") == "typedTwo")
        self.assertEqual(auto_two["inputs"]["s"], "node_2_out")
        self.assertEqual(auto_two["uniforms"]["surfaceActive"], 1)

    def test_authored_none_is_scoped_to_its_own_slot(self):
        # The authored-input guard must suppress auto-binding for *one* global
        # slot, not for the pass. With a predecessor that emits both 2D and 3D,
        # `volumeTex: none` must leave the surface slot auto-bound (and vice
        # versa). A guard that switches autobind off wholesale still passes the
        # single-predator test above, because there both slots end at "none".
        ops.register_portable_effect({
            "name": "bothOut",
            "func": "bothOut",
            "namespace": "user",
            "starter": True,
            "globals": {},
            "shaders": {"main": {"glsl": "void main(){}\n"}},
            "passes": [{
                "name": "p",
                "program": "main",
                "inputs": {},
                "outputs": {"fragColor": "outputTex", "out3d": "outputTex3d"},
            }],
        })
        ops.register_portable_effect({
            "name": "dualCons",
            "func": "dualCons",
            "namespace": "user",
            "starter": True,
            "globals": {
                "surfaceTex": {"type": "surface", "default": "none", "colorModeUniform": "surfaceActive"},
                "volumeTex": {"type": "volume", "default": "none", "colorModeUniform": "volumeActive"},
            },
            "shaders": {"main": {"glsl": "void main(){}\n"}},
            "passes": [{
                "name": "p",
                "program": "main",
                "inputs": {"s": "surfaceTex", "v": "volumeTex"},
                "outputs": {"fragColor": "outputTex"},
            }],
        })

        def consume(args):
            compiled = compile_dsl("search user\nbothOut().dualCons(%s).write(o0)\nrender(o0)\n" % args)
            self.assertEqual(compiled["diagnostics"], [])
            exp = expand(compiled)
            return next(p for p in exp["passes"] if p.get("effectFunc") == "dualCons")

        # Authoring the volume slot to none must not disturb the surface slot.
        vol_off = consume("volumeTex: none")
        self.assertEqual(vol_off["inputs"], {"s": "node_0_out", "v": "none"})
        self.assertEqual(vol_off["uniforms"]["surfaceActive"], 1)
        self.assertEqual(vol_off["uniforms"]["volumeActive"], 0)

        # ...and the mirror case: the surface slot's mode uniform drops while
        # the volume slot still binds the 3D payload.
        surf_off = consume("surfaceTex: none")
        self.assertEqual(surf_off["inputs"], {"s": "none", "v": "node_0_out3d"})
        self.assertEqual(surf_off["uniforms"]["surfaceActive"], 0)
        self.assertEqual(surf_off["uniforms"]["volumeActive"], 1)

    def test_upstream_3d_output_binds_volume_slot_only(self):
        # A starter whose predecessor emits both a 2D output and a 3D payload
        # binds the 2D output to `surface` and the *3d* output to `volume`;
        # the volume slot must never receive the 2D texture.
        ops.register_portable_effect({
            "name": "bothOut",
            "func": "bothOut",
            "namespace": "user",
            "globals": {},
            "shaders": {"main": {"glsl": "void main(){}"}},
            "passes": [{
                "name": "p",
                "program": "main",
                "inputs": {},
                "outputs": {"fragColor": "outputTex", "out3d": "outputTex3d"},
            }],
        })
        ops.register_portable_effect({
            "name": "volConsumer",
            "func": "volConsumer",
            "namespace": "user",
            "starter": True,
            "globals": {
                "surfaceTex": {"type": "surface", "default": "none", "colorModeUniform": "surfaceActive"},
                "volumeTex": {"type": "volume", "default": "none", "colorModeUniform": "volumeActive"},
            },
            "shaders": {"main": {"glsl": "void main(){}"}},
            "passes": [{
                "name": "p",
                "program": "main",
                "inputs": {"s": "surfaceTex", "v": "volumeTex"},
                "outputs": {"fragColor": "outputTex"},
            }],
        })
        compiled = compile_dsl("search user\nbothOut().volConsumer().write(o0)\nrender(o0)\n")
        self.assertEqual(compiled["diagnostics"], [])
        chain = compiled["plans"][0]["chain"]
        self.assertTrue(chain[1].get("inlineStarter"))
        exp = expand(compiled)
        consumer = next(p for p in exp["passes"] if p.get("effectFunc") == "volConsumer")
        self.assertEqual(consumer["inputs"]["s"], "node_0_out")
        self.assertEqual(consumer["inputs"]["v"], "node_0_out3d")
        self.assertEqual(consumer["uniforms"]["surfaceActive"], 1)
        self.assertEqual(consumer["uniforms"]["volumeActive"], 1)

        # Control: when the predecessor emits only 2D, the volume slot stays
        # "none" and its mode uniform drops to 0, so the shader never samples
        # a 2D texture as if it were a volume.
        ops.register_portable_effect({
            "name": "flatOut",
            "func": "flatOut",
            "namespace": "user",
            "globals": {},
            "shaders": {"main": {"glsl": "void main(){}"}},
            "passes": [{"name": "p", "program": "main", "inputs": {},
                        "outputs": {"fragColor": "outputTex"}}],
        })
        flat = expand(compile_dsl("search user\nflatOut().volConsumer().write(o0)\nrender(o0)\n"))
        flat_consumer = next(p for p in flat["passes"] if p.get("effectFunc") == "volConsumer")
        self.assertEqual(flat_consumer["inputs"], {"s": "node_0_out", "v": "none"})
        self.assertEqual(flat_consumer["uniforms"]["surfaceActive"], 1)
        self.assertEqual(flat_consumer["uniforms"]["volumeActive"], 0)


if __name__ == "__main__":
    unittest.main()
