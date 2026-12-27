"""A skipped inline starter is transparent to image and volume consumers.

``_skip: true`` on an inline starter (engine pre.27 / pre.47) makes the step a
pure passthrough: the node gets ``_out*`` entries and emits no passes, so the
incoming surface / volume / geometry / particle state must reach the following
consumer exactly as if the step had not been written at all.

The three accepted 2.x forms are exercised through the real compiler
(``compile_graph``), each against a no-step control: the graphs must agree on
every pass (effect, normalized inputs/outputs, volume uniforms, inherited-size
flags) and on the texture set, differing only in the node ids the skipped step
consumes.

A *non-skipped* inline starter keeps its existing chain-head reset behaviour:
replacing the upstream generator releases the volume it cannot produce, so a
subsequent ``render3d`` does not sample the discarded cache. That reset is
unchanged here -- only the skipped path is required to stay transparent.
"""

from __future__ import annotations

import os
import re
import sys
import unittest

_REPO = os.path.dirname(os.path.dirname(os.path.abspath(__file__)))
_BLENDER_DIR = os.path.join(_REPO, "blender")
if _BLENDER_DIR not in sys.path:
    sys.path.insert(0, _BLENDER_DIR)

from noisemaker_blender.compiler import compile_graph  # noqa: E402
from noisemaker_blender.compiler import ops, registry  # noqa: E402

_HEAD = "search synth, synth3d, mixer, render\n"

# noise().noise3d(volumeSize: x16, _skip: true).write(o0)
_SKIP_3D_WRITE = (
    _HEAD
    + "noise().noise3d(volumeSize: x16, _skip: true).write(o0)\n"
    + "render(o0)\n"
)
_CTL_3D_WRITE = (
    _HEAD
    + "noise().write(o0)\n"
    + "render(o0)\n"
)

# noise().noise3d(volumeSize: x16, _skip: true).blendMode(blendTex: noise()).write(o0)
_SKIP_3D_BLEND = (
    _HEAD
    + "noise().noise3d(volumeSize: x16, _skip: true)"
    + ".blendMode(blendTex: noise()).write(o0)\n"
    + "render(o0)\n"
)
_CTL_3D_BLEND = (
    _HEAD
    + "noise().blendMode(blendTex: noise()).write(o0)\n"
    + "render(o0)\n"
)

# noise3d(volumeSize: x16).solid(_skip: true).render3d().write(o0)
_SKIP_SOLID_3D = (
    _HEAD
    + "noise3d(volumeSize: x16).solid(_skip: true).render3d().write(o0)\n"
    + "render(o0)\n"
)
_CTL_SOLID_3D = (
    _HEAD
    + "noise3d(volumeSize: x16).render3d().write(o0)\n"
    + "render(o0)\n"
)

# Volume handed in explicitly, then a skipped 3D starter, then the consumer.
_SKIP_READ3D = (
    _HEAD
    + "read3d(vol0, geo0).noise3d(volumeSize: x16, _skip: true)"
    + ".render3d().write(o0)\n"
    + "render(o0)\n"
)
_CTL_READ3D = (
    _HEAD
    + "read3d(vol0, geo0).render3d().write(o0)\n"
    + "render(o0)\n"
)

# Geometry consumer behind a skipped starter.
_SKIP_LANDSCAPE = (
    _HEAD
    + "noise3d(volumeSize: x16).solid(_skip: true)"
    + ".renderLandscape3d().write(o0)\n"
    + "render(o0)\n"
)
_CTL_LANDSCAPE = (
    _HEAD
    + "noise3d(volumeSize: x16).renderLandscape3d().write(o0)\n"
    + "render(o0)\n"
)

# A skipped 3D starter declaring a different volumeSize must not resize or
# re-scope the volume it inherited.
_SKIP_3D_RESIZED = (
    _HEAD
    + "noise().noise3d(volumeSize: x32, _skip: true)"
    + ".blendMode(blendTex: noise()).write(o0)\n"
    + "render(o0)\n"
)
_CTL_3D_RESIZED = (
    _HEAD
    + "noise().blendMode(blendTex: noise()).write(o0)\n"
    + "render(o0)\n"
)

# Non-skipped replacement: the inline solid clears the volume it cannot make.
_REPLACED_SOLID = (
    _HEAD
    + "noise3d(volumeSize: x16).solid().render3d().write(o0)\n"
    + "render(o0)\n"
)

_SIXTEEN = 16


def _shape(graph):
    """Pass/topology signature with node ids folded, so a skipped step that
    only consumes a temp id compares equal to the no-step control."""
    passes = []
    for p in graph["passes"]:
        passes.append((
            p.get("passType"),
            p.get("effectKey"),
            {k: re.sub(r"node_\d+", "N", v) for k, v in (p.get("inputs") or {}).items()},
            {k: re.sub(r"node_\d+", "N", v) for k, v in (p.get("outputs") or {}).items()},
            {k: v for k, v in (p.get("uniforms") or {}).items() if "volume" in k.lower()},
            p.get("inheritsVolumeSize"),
        ))
    textures = sorted(re.sub(r"node_\d+", "N", t) for t in graph["textures"])
    return passes, textures, graph["renderSurface"]


def _of(graph, effect_key):
    return next(p for p in graph["passes"] if p.get("effectKey") == effect_key)


def _readers(graph, texture):
    return [p for p in graph["passes"]
            if texture in (p.get("inputs") or {}).values()]


def _writers(graph, texture):
    return [p for p in graph["passes"]
            if texture in (p.get("outputs") or {}).values()]


class SkippedInlineStarterTests(unittest.TestCase):
    def setUp(self):
        registry.load(force=True)
        ops.rebuild()

    def tearDown(self):
        registry.load(force=True)
        ops.rebuild()

    def _assert_transparent(self, skipped_source, control_source):
        skipped = compile_graph(skipped_source)
        control = compile_graph(control_source)

        self.assertEqual(_shape(skipped), _shape(control))
        # No pass may be attributed to the skipped node itself.
        self.assertEqual(len(skipped["passes"]), len(control["passes"]))

        # Every producer binding matches the no-step control: the consumer's
        # input resolves to the same upstream output, and that producer is
        # present with the same effect.
        skipped_inputs = [p.get("inputs") for p in skipped["passes"]]
        control_inputs = [p.get("inputs") for p in control["passes"]]
        self.assertEqual(
            [{k: re.sub(r"node_\d+", "N", v) for k, v in (i or {}).items()}
             for i in skipped_inputs],
            [{k: re.sub(r"node_\d+", "N", v) for k, v in (i or {}).items()}
             for i in control_inputs],
        )
        return skipped, control

    def test_skipped_3d_write_preserves_incoming_image(self):
        skipped, control = self._assert_transparent(_SKIP_3D_WRITE, _CTL_3D_WRITE)

        # The 2D image the author produced before the skipped step is what the
        # final blit presents.
        self.assertEqual(skipped["renderSurface"], "o0")
        final = _writers(skipped, "global_o0")
        self.assertEqual(len(final), 1)
        self.assertEqual(final[0]["program"], "blit")
        self.assertIs(skipped["passes"][-1], final[0])

        image = _of(skipped, "synth.noise")
        self.assertEqual(final[0]["inputs"],
                         {"src": image["outputs"]["fragColor"]})

        # The skipped starter emitted nothing: same pass effects and order as
        # the no-step control, and no volume texture of its own.
        self.assertEqual([p.get("effectKey") for p in skipped["passes"]],
                         [p.get("effectKey") for p in control["passes"]])
        self.assertNotIn("node_1_volumeCache", skipped["textures"])
        self.assertEqual(_readers(skipped, "node_0_out")[0]["program"],
                         _readers(control, "node_0_out")[0]["program"])
        self.assertEqual(len(_readers(skipped, "node_0_out")), 1)

    def test_skipped_3d_blend_preserves_incoming_image(self):
        skipped, control = self._assert_transparent(_SKIP_3D_BLEND, _CTL_3D_BLEND)

        blend = _of(skipped, "mixer.blendMode")
        control_blend = _of(control, "mixer.blendMode")
        self.assertEqual(sorted(blend["inputs"]),
                         sorted(control_blend["inputs"]))

        # inputTex is the pre-skip image, not the skipped node's passthrough.
        image = _of(skipped, "synth.noise")
        self.assertEqual(blend["inputs"]["inputTex"], image["outputs"]["fragColor"])
        self.assertNotIn("node_1_volumeCache", skipped["textures"])

    def test_skipped_solid_preserves_incoming_volume(self):
        skipped, control = self._assert_transparent(_SKIP_SOLID_3D, _CTL_SOLID_3D)

        render3d = _of(skipped, "render.render3d")
        control_render3d = _of(control, "render.render3d")

        # The volume generated before the skipped step still backs render3d.
        self.assertEqual(render3d["inputs"], control_render3d["inputs"])
        self.assertEqual(render3d["inputs"], {"volumeCache": "node_0_volumeCache"})
        self.assertEqual(render3d["uniforms"]["volumeSize"], _SIXTEEN)
        self.assertEqual(render3d["uniforms"]["volumeSize_chain_0"], _SIXTEEN)
        self.assertEqual(render3d.get("inheritsVolumeSize"),
                         control_render3d.get("inheritsVolumeSize"))

        generator = _of(skipped, "synth3d.noise3d")
        self.assertIn("node_0_volumeCache", generator["outputs"].values())
        self.assertEqual(
            [p.get("effectKey") for p in _readers(skipped, "node_0_volumeCache")],
            [p.get("effectKey") for p in _readers(control, "node_0_volumeCache")],
        )

    def test_skipped_starter_preserves_explicitly_read_volume(self):
        skipped, control = self._assert_transparent(_SKIP_READ3D, _CTL_READ3D)

        render3d = _of(skipped, "render.render3d")
        self.assertEqual(render3d["inputs"], _of(control, "render.render3d")["inputs"])
        self.assertEqual(render3d["inputs"], {"volumeCache": "global_vol0"})
        self.assertEqual(render3d["uniforms"]["volumeSize"],
                         _of(control, "render.render3d")["uniforms"]["volumeSize"])

    def test_skipped_starter_preserves_incoming_geometry(self):
        skipped, control = self._assert_transparent(_SKIP_LANDSCAPE,
                                                    _CTL_LANDSCAPE)
        landscape = _of(skipped, "render.renderLandscape3d")
        self.assertEqual(landscape["inputs"],
                         _of(control, "render.renderLandscape3d")["inputs"])
        self.assertEqual(landscape["uniforms"],
                         _of(control, "render.renderLandscape3d")["uniforms"])

    def test_skipped_starter_ignores_its_own_volume_size(self):
        self._assert_transparent(_SKIP_3D_RESIZED, _CTL_3D_RESIZED)

    def test_non_skipped_replacement_still_clears_incompatible_input(self):
        graph = compile_graph(_REPLACED_SOLID)
        render3d = _of(graph, "render.render3d")
        solid = _of(graph, "synth.solid")

        # Unchanged chain-head behaviour: the replacement produced no volume,
        # so the discarded generator's cache is released rather than sampled,
        # and render3d falls back to inputTex3d at its own default size while
        # the chain keeps the authored 16-voxel parameter.
        self.assertEqual(render3d["inputs"], {"volumeCache": "inputTex3d"})
        self.assertFalse(render3d.get("inheritsVolumeSize"))
        self.assertEqual(render3d["uniforms"]["volumeSize"], 64)
        self.assertEqual(render3d["uniforms"]["volumeSize_chain_0"], _SIXTEEN)
        self.assertNotIn("volumeCache", solid["outputs"])
        self.assertEqual(_readers(graph, "node_0_volumeCache"), [])

    def test_chain_head_start_is_unaffected(self):
        # Without any inline starter the head step still sizes its own volume.
        graph = compile_graph(_CTL_SOLID_3D)
        generator = _of(graph, "synth3d.noise3d")
        self.assertEqual(generator["inputs"], {})
        self.assertEqual(generator["uniforms"]["volumeSize"], _SIXTEEN)

        for line in ("noise().noise3d(volumeSize: x16, _skip: true).write(o0)",
                     "noise().noise3d(volumeSize: x16, _skip: true)"
                     ".blendMode(blendTex: noise()).write(o0)",
                     "noise3d(volumeSize: x16).solid(_skip: true)"
                     ".render3d().write(o0)"):
            with self.subTest(source=line):
                head = compile_graph(_HEAD + line + "\nrender(o0)\n")["passes"][0]
                self.assertEqual(head["inputs"], {})
                self.assertIsNotNone(head.get("effectKey"))
                # A head 3D generator sizes its own volume at the authored 16;
                # a head 2D generator carries no volume size at all.
                expected = _SIXTEEN if line.startswith("noise3d(") else None
                self.assertEqual(head["uniforms"].get("volumeSize"), expected)


if __name__ == "__main__":
    unittest.main()
