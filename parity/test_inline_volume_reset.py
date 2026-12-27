"""Regression: an inline 2D starter must not inherit the replaced chain's volume.

Measured Unity graph defect: ``noise3d(volumeSize: x16).solid(...).render3d()``
made render3d read the discarded ``node_0_volumeCache`` at x16 instead of
falling back to the pinned ``inputTex3d`` at the default 64.
"""

from __future__ import annotations

import os
import sys
import unittest

_REPO = os.path.dirname(os.path.dirname(os.path.abspath(__file__)))
_BLENDER_DIR = os.path.join(_REPO, "blender")
if _BLENDER_DIR not in sys.path:
    sys.path.insert(0, _BLENDER_DIR)

from noisemaker_blender.compiler import compile_graph
from noisemaker_blender.compiler import ops, registry

_PROGRAM = (
    "search synth, synth3d, render\n"
    "noise3d(volumeSize: x16).solid(color: #00ff00).render3d().write(o0)\n"
    "render(o0)\n"
)
_CONTROL = (
    "search synth, render\n"
    "solid(color: #00ff00).render3d().write(o0)\n"
    "render(o0)\n"
)
_PLAIN = (
    "search synth3d, render\n"
    "noise3d(volumeSize: x16).render3d().write(o0)\n"
    "render(o0)\n"
)


def _passes(graph):
    return [p for p in graph["passes"] if p.get("effectKey")]


def _render3d(graph):
    return next(p for p in graph["passes"] if p.get("effectKey") == "render.render3d")


def _solid(graph):
    return next(p for p in graph["passes"] if p.get("effectKey") == "synth.solid")


class InlineVolumeResetTests(unittest.TestCase):
    def setUp(self):
        registry.load(force=True)
        ops.rebuild()

    def tearDown(self):
        registry.load(force=True)
        ops.rebuild()

    def test_solid_after_noise3d_drops_previous_volume(self):
        graph = compile_graph(_PROGRAM)
        solid = _solid(graph)
        render3d = _render3d(graph)

        # Inline solid replaces the volume chain: no volume output of its own,
        # but the accumulated pipeline volumeSize still reaches it.
        self.assertEqual(solid["outputs"], {"color": "node_1_out"})
        self.assertNotIn("node_1_volumeCache", graph["textures"])
        self.assertEqual(solid["uniforms"].get("volumeSize"), 16)

        # render3d must not read the dropped cache nor inherit its x16 size.
        self.assertEqual(render3d["inputs"], {"volumeCache": "inputTex3d"})
        self.assertEqual(render3d["uniforms"]["volumeSize"], 64)
        self.assertFalse(render3d.get("inheritsVolumeSize"))

        # The dropped volume is not referenced by any pass.
        for p in graph["passes"]:
            self.assertNotIn("node_0_volumeCache", (p.get("inputs") or {}).values())

    def test_matches_solid_only_control(self):
        graph = compile_graph(_PROGRAM)
        control = compile_graph(_CONTROL)
        # Node ids differ, and unrelated upstream uniforms (noise3d's own
        # scale/seed/...) still accumulate as in the reference; the volume
        # binding and its size must match the control exactly.
        for field in ("inputs", "inheritsVolumeSize", "scopedParams"):
            self.assertEqual(_render3d(graph).get(field), _render3d(control).get(field))
            self.assertEqual(_solid(graph).get(field), _solid(control).get(field))
        self.assertEqual(_render3d(graph)["uniforms"]["volumeSize"],
                         _render3d(control)["uniforms"]["volumeSize"])

    def test_noise3d_render3d_without_solid_still_uses_its_volume(self):
        graph = compile_graph(_PLAIN)
        render3d = _render3d(graph)
        self.assertEqual(render3d["inputs"], {"volumeCache": "node_0_volumeCache"})
        self.assertEqual(render3d["uniforms"]["volumeSize"], 16)
        self.assertTrue(render3d.get("inheritsVolumeSize"))


if __name__ == "__main__":
    unittest.main()
