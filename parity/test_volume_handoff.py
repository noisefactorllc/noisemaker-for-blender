"""An inline 2D starter replaces an explicitly read volume (no stale volume).

W14: the pinned reference releases (pre.24 and pre.27) bind ``render3d``'s
``volumeCache`` to ``inputTex3d`` at ``volumeSize`` 16 when an inline ``solid``
replaces the volume that ``read3d(vol0, geo0)`` loaded, and to ``global_vol0``
at 16 for the direct ``read3d(vol0, geo0).render3d()`` chain. Both chains keep
the 16 voxel size on every final pass. These values are the pin recorded for
this task; the reference checkout is not part of this tree, so they are not
re-derived here.

The stale-volume defect this guards against is: ``solid()`` inheriting the
discarded ``node_0_volumeCache`` at x16 so ``render3d`` samples a volume the
author replaced. The port must instead keep the pinned ``inputTex3d`` fallback
and never reference the dropped cache.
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

# read3d(vol0, geo0) loads the explicit volume; solid() replaces the 2D chain.
_REPLACED = (
    "search synth, synth3d, render\n"
    "noise3d(volumeSize: x16).write3d(vol0, geo0)\n"
    "read3d(vol0, geo0).solid().render3d().write(o0)\n"
    "render(o0)\n"
)
# Control: render3d reads the written volume directly.
_DIRECT = (
    "search synth3d, render\n"
    "noise3d(volumeSize: x16).write3d(vol0, geo0)\n"
    "read3d(vol0, geo0).render3d().write(o0)\n"
    "render(o0)\n"
)
_SIZE = 16


def _of(graph, effect_key):
    return next(p for p in graph["passes"] if p.get("effectKey") == effect_key)


def _readers(graph, texture):
    return [p for p in graph["passes"] if texture in (p.get("inputs") or {}).values()]


def _writers(graph, texture):
    return [p for p in graph["passes"] if texture in (p.get("outputs") or {}).values()]


class VolumeHandoffTests(unittest.TestCase):
    def setUp(self):
        registry.load(force=True)
        ops.rebuild()

    def tearDown(self):
        registry.load(force=True)
        ops.rebuild()

    def test_replaced_volume_binds_input_tex3d_at_pinned_size(self):
        graph = compile_graph(_REPLACED)
        render3d = _of(graph, "render.render3d")

        # Pinned binding: the replaced volume must not reach render3d.
        self.assertEqual(render3d["inputs"], {"volumeCache": "inputTex3d"})
        self.assertEqual(render3d["uniforms"]["volumeSize"], _SIZE)
        self.assertEqual(render3d["uniforms"]["volumeSize_chain_0"], _SIZE)
        self.assertFalse(render3d.get("inheritsVolumeSize"))

        # The inline solid produced no volume of its own.
        solid = _of(graph, "synth.solid")
        self.assertEqual(list(solid["outputs"]), ["color"])
        self.assertNotIn("volumeCache", solid["outputs"])
        self.assertNotIn(solid["nodeId"] + "_volumeCache", graph["textures"])
        self.assertEqual(solid["uniforms"]["volumeSize"], _SIZE)

        # Nothing samples the dropped cache, and nothing samples the write
        # target it was exported to: exactly one reader, the write3d blit.
        readers = _readers(graph, "node_0_volumeCache")
        self.assertEqual([p["id"] for p in readers], ["node_1_write3d_vol_blit"])
        self.assertEqual(_readers(graph, "global_vol0"), [])

    def test_direct_read_binds_global_volume_at_pinned_size(self):
        graph = compile_graph(_DIRECT)
        render3d = _of(graph, "render.render3d")

        self.assertEqual(render3d["inputs"], {"volumeCache": "global_vol0"})
        self.assertEqual(render3d["uniforms"]["volumeSize"], _SIZE)
        self.assertEqual(render3d["uniforms"]["volumeSize_chain_0"], _SIZE)
        self.assertTrue(render3d.get("inheritsVolumeSize"))

        # The explicit read survives: the written volume backs render3d.
        self.assertEqual([p["id"] for p in _writers(graph, "global_vol0")],
                         ["node_1_write3d_vol_blit"])

    def test_both_final_passes_present_and_sized(self):
        graphs = {"replaced": compile_graph(_REPLACED), "direct": compile_graph(_DIRECT)}
        for name, graph in graphs.items():
            with self.subTest(program=name):
                self.assertEqual(graph["renderSurface"], "o0")
                render3d = _of(graph, "render.render3d")
                self.assertEqual(render3d["uniforms"]["volumeSize"], _SIZE)

                finals = _writers(graph, "global_o0")
                self.assertEqual(len(finals), 1, "exactly one pass presents o0")
                final = finals[0]
                self.assertEqual(final["program"], "blit")
                self.assertEqual(final["inputs"], {"src": render3d["outputs"]["color"]})
                self.assertIs(graph["passes"][-1], final)

                # Volume and geometry keep the 16-voxel chain parameter so the
                # pin's size holds at runtime, not just in the uniform.
                for exported in ("global_vol0", "global_geo0"):
                    spec = graph["textures"][exported]
                    self.assertEqual(spec["width"]["param"], "volumeSize_chain_0")
                    self.assertEqual(spec["height"]["param"], "volumeSize_chain_0")
                    self.assertEqual(spec["height"]["power"], 2)

    def test_solid_replacement_is_the_only_difference(self):
        replaced = _of(compile_graph(_REPLACED), "render.render3d")
        direct = _of(compile_graph(_DIRECT), "render.render3d")
        self.assertNotEqual(replaced["inputs"], direct["inputs"])
        # Node ids differ, so `program`/`outputs` carry a node prefix and are
        # compared by shape instead; `progName`/`func`/`defines`/`drawBuffers`
        # are node-independent and must match exactly.
        for field in ("func", "effectKey", "drawBuffers", "defines"):
            self.assertEqual(replaced[field], direct[field])
        self.assertEqual(replaced["uniformSpecs"], direct["uniformSpecs"])
        self.assertEqual(replaced["outputs"].keys(), direct["outputs"].keys())
        # Non-volume uniforms differ by design: solid's color/alpha accumulate
        # into render3d as in the reference. Only the volume binding is pinned.
        self.assertEqual(replaced["uniforms"]["volumeSize"],
                         direct["uniforms"]["volumeSize"])
        self.assertEqual(replaced["uniforms"]["volumeSize_chain_0"],
                         direct["uniforms"]["volumeSize_chain_0"])
        self.assertEqual(replaced["progName"], direct["progName"])
        self.assertEqual(replaced["uniforms"]["volumeSize"], _SIZE)


if __name__ == "__main__":
    unittest.main()
