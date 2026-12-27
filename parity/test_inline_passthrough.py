"""Regression: an inline replacement that forwards volume/geometry must keep it.

2.x clears the replaced chain's 3D volumes and geometry buffers when an inline
starter takes over, because a starter that neither bound an upstream input nor
produced its own output must not leave the discarded generator's atlases behind.

A starter that explicitly declares ``outputTex3d: inputTex3d`` and
``outputGeo: inputGeo`` forwards the upstream buffers on purpose; the clear must
not run for those channels. An unconditional clear turns
``noise3d(volumeSize: x16).solid().renderLandscape3d()`` into a render that
falls back to the pinned ``inputTex3d``/``inputGeo`` at size 64 instead of the
x16 ``node_0_volumeCache``/``node_0_geoBuffer``.
"""

from __future__ import annotations

import copy
import os
import sys
import unittest
from contextlib import ExitStack

_REPO = os.path.dirname(os.path.dirname(os.path.abspath(__file__)))
_BLENDER_DIR = os.path.join(_REPO, "blender")
if _BLENDER_DIR not in sys.path:
    sys.path.insert(0, _BLENDER_DIR)

from noisemaker_blender.compiler import compile_graph
from noisemaker_blender.compiler import ops, registry

_PROGRAM = (
    "search synth, synth3d, render\n"
    "noise3d(volumeSize: x16).solid().renderLandscape3d().write(o0)\n"
    "render(o0)\n"
)


def _bind(forwarding):
    """Bind the active definitions, optionally on a forwarding ``solid`` copy.

    The stock ``synth.solid`` declares neither ``outputTex3d`` nor ``outputGeo``.
    The forwarding copy adds only those two declarations, which is what the
    2.x inline-passthrough property looks like on a real definition.
    """
    effects = [copy.deepcopy(d) for d in registry.all_effects()]
    if forwarding:
        solid = next(d for d in effects
                     if d.get("namespace") == "synth" and d.get("func") == "solid")
        solid["outputTex3d"] = "inputTex3d"
        solid["outputGeo"] = "inputGeo"

    store = {}
    for definition in effects:
        for key in (definition["func"],
                    "%s.%s" % (definition["namespace"], definition["func"]),
                    "%s/%s" % (definition["namespace"], definition["func"])):
            store[key] = definition

    return registry.with_edition_store(store, effects), \
        ops.with_edition_tables(ops.build_edition_tables(effects))


def _compile(forwarding):
    store, tables = _bind(forwarding)
    with ExitStack() as stack:
        stack.enter_context(store)
        stack.enter_context(tables)
        return compile_graph(_PROGRAM)


def _pass(graph, effect_key):
    return next(p for p in graph["passes"] if p.get("effectKey") == effect_key)


class InlinePassthroughTests(unittest.TestCase):
    def setUp(self):
        registry.load(force=True)
        ops.rebuild()

    def tearDown(self):
        registry.load(force=True)
        ops.rebuild()

    def test_forwarding_starter_keeps_upstream_volume_and_geometry(self):
        graph = _compile(forwarding=True)
        render = _pass(graph, "render.renderLandscape3d")

        # The declared passthroughs reach render as the upstream buffers, not
        # as the pinned pipeline inputs.
        self.assertEqual(render["inputs"], {
            "volumeCache": "node_0_volumeCache",
            "analyticalGeo": "node_0_geoBuffer",
        })
        for tex in ("node_0_volumeCache", "node_0_geoBuffer"):
            self.assertIn(tex, graph["textures"])
            self.assertIn(tex, graph["allocations"])

        # The replaced generator's x16 size survives the inline replacement.
        self.assertEqual(render["uniforms"]["volumeSize"], 16)
        self.assertTrue(render.get("inheritsVolumeSize"))
        self.assertEqual(graph["textures"]["node_0_volumeCache"]["width"],
                         {"param": "volumeSize_chain_0", "default": 64})

    def test_untouched_solid_control_falls_back_to_pinned_inputs(self):
        graph = _compile(forwarding=False)
        render = _pass(graph, "render.renderLandscape3d")

        # The untouched solid produces neither channel, so the clear runs and
        # render reads the pipeline defaults at their own size.
        self.assertEqual(render["inputs"], {
            "volumeCache": "inputTex3d",
            "analyticalGeo": "inputGeo",
        })
        self.assertEqual(render["uniforms"]["volumeSize"], 64)
        self.assertFalse(render.get("inheritsVolumeSize"))

        # Nothing downstream reads the cleared atlases.
        for p in graph["passes"]:
            used = (p.get("inputs") or {}).values()
            self.assertNotIn("node_0_volumeCache", used)
            self.assertNotIn("node_0_geoBuffer", used)

    def test_only_the_declaration_changes_between_the_two_graphs(self):
        forwarded = _pass(_compile(forwarding=True), "render.renderLandscape3d")
        control = _pass(_compile(forwarding=False), "render.renderLandscape3d")
        self.assertNotEqual(forwarded["inputs"], control["inputs"])
        # Same chain, same node ids: the difference is the clear, not a renumber.
        self.assertEqual([p["id"] for p in _compile(forwarding=True)["passes"]],
                         [p["id"] for p in _compile(forwarding=False)["passes"]])


if __name__ == "__main__":
    unittest.main()
