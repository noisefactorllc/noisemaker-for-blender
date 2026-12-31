"""Regression: an inline starter must not leak geometry or particles.

After a chain inline starter replaces a 3D generator, the generator's geometry
buffer (its volume atlas) must not survive as the pipeline geometry: a later
``renderLandscape3d`` reads ``analyticalGeo`` from the current geometry, which
would otherwise be the discarded generator's atlas instead of the pass's own
``inputGeo`` placeholder.

The same boundary releases particle state, so a pointsRender stage following an
inline starter reads its own particle textures rather than a replaced
emitter's positions (``global_xyz_...``). Volume is out of scope here; it has
its own handling.
"""

from __future__ import annotations

import os
import sys
import unittest

_REPO = os.path.dirname(os.path.dirname(os.path.abspath(__file__)))
_BLENDER_DIR = os.path.join(_REPO, "blender")
if _BLENDER_DIR not in sys.path:
    sys.path.insert(0, _BLENDER_DIR)

from noisemaker_blender.compiler import compile_graph  # noqa: E402

# 3D generator, then an inline 2D starter, then a landscape reading geometry.
_LANDSCAPE = (
    "search synth, synth3d, render\n"
    "noise3d(volumeSize: x16).solid().renderLandscape3d().write(o0)\n"
    "render(o0)\n"
)

# Emitter, then an inline starter, then a particle render stage.
_POINTS = (
    "search synth, points, render\n"
    "noise().pointsEmit(stateSize: x64).solid().pointsRender().write(o0)\n"
    "render(o0)\n"
)

# Control: no inline starter between generator and landscape.
_PLAIN_LANDSCAPE = (
    "search synth3d, render\n"
    "noise3d(volumeSize: x16).renderLandscape3d().write(o0)\n"
    "render(o0)\n"
)


def _passes(graph):
    return {p["id"]: p for p in graph["passes"]}


def _landscape(passes):
    found = [p for p in passes.values() if "analyticalGeo" in p.get("inputs", {})]
    assert len(found) == 1, sorted(passes)
    return found[0]


class InlineGeometryResetTests(unittest.TestCase):
    def test_landscape_reads_its_own_geometry(self):
        passes = _passes(compile_graph(_LANDSCAPE))
        landscape = _landscape(passes)
        self.assertEqual(landscape["id"], "node_2_pass_0")
        self.assertEqual(landscape["inputs"]["analyticalGeo"], "inputGeo")
        self.assertNotIn("node_0_geoBuffer", landscape["inputs"].values())

    def test_written_surface_is_what_render_reads(self):
        passes = _passes(compile_graph(_LANDSCAPE))
        self.assertEqual(passes["node_3_write_blit"]["inputs"], {"src": "node_2_out"})

    def test_without_inline_starter_geometry_is_kept(self):
        passes = _passes(compile_graph(_PLAIN_LANDSCAPE))
        landscape = _landscape(passes)
        self.assertEqual(landscape["inputs"]["analyticalGeo"], "node_0_geoBuffer")

    def test_points_render_ignores_the_replaced_emitter(self):
        passes = _passes(compile_graph(_POINTS))
        emitter = passes["node_1_pass_0"]
        self.assertEqual(emitter["uniforms"]["stateSize"], 64)
        self.assertEqual(emitter["inputs"]["xyzTex"], "global_xyz_node_1")

        renders = [p for pid, p in passes.items() if pid.startswith("node_3_")]
        self.assertTrue(renders, sorted(passes))
        for render in renders:
            self.assertEqual(render["uniforms"]["stateSize"], 256)
            self.assertNotEqual(render["inputs"].get("xyzTex"), "global_xyz_node_1")


# A filter whose definition declares ``outputGeo`` for a lane none of its own
# passes write (filter3d.flow3d's ``geoBuffer``).
_UNDECLARED_GEO = (
    "search synth3d, filter3d, render\n"
    "noise3d(volumeSize: x32).cell3d().flow3d().renderLandscape3d().write(o0)\n"
    "render(o0)\n"
)

# Control: a filter that declares ``outputGeo: inputGeo`` and forwards upstream.
_GEO_PASSTHROUGH = (
    "search synth3d, filter3d, render\n"
    "noise3d(volumeSize: x32).cell3d().palette3d().renderLandscape3d().write(o0)\n"
    "render(o0)\n"
)


def _producers(graph):
    produced = set()
    for p in graph["passes"]:
        produced.update((p.get("outputs") or {}).values())
    return produced


class GeometryBindingContractTests(unittest.TestCase):
    """Every geometry binding must resolve to a texture some pass writes."""

    def test_declared_but_unemitted_geometry_is_not_adopted(self):
        graph = compile_graph(_UNDECLARED_GEO)
        landscape = _landscape(_passes(graph))
        produced = _producers(graph)
        self.assertEqual(landscape["inputs"]["analyticalGeo"], "node_1_geoBuffer")
        self.assertIn(landscape["inputs"]["analyticalGeo"], produced)
        # The filter's phantom atlas is never bound nor produced.
        self.assertNotIn("node_2_geoBuffer", landscape["inputs"].values())
        self.assertNotIn("node_2_geoBuffer", produced)

    def test_geometry_passthrough_filter_still_forwards(self):
        graph = compile_graph(_GEO_PASSTHROUGH)
        landscape = _landscape(_passes(graph))
        self.assertEqual(landscape["inputs"]["analyticalGeo"], "node_1_geoBuffer")
        self.assertIn("node_1_geoBuffer", _producers(graph))

    def test_geometry_binding_precedes_its_reader(self):
        graph = compile_graph(_UNDECLARED_GEO)
        passes = graph["passes"]
        producer = next(p for p in passes if "node_1_geoBuffer" in (p.get("outputs") or {}).values())
        reader = _landscape(_passes(graph))
        self.assertLess(passes.index(producer), passes.index(reader))


if __name__ == "__main__":
    unittest.main()
