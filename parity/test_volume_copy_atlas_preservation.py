#!/usr/bin/env python3
"""A copied volume/geometry surface keeps the atlas size it captured at copy
time, even when its source surface is later overwritten at another size.

Ported from reference `shaders/src/runtime/expander.js` (2.x f20e9567): the
export is a copy, not a live alias, so re-writing the source must not resize
the copy. A forward read (copy before any writer exists) still resolves the
producer registered later, and distinct named buffers stay independent.
"""

import sys
import unittest
from pathlib import Path

ROOT = Path(__file__).resolve().parents[1]
sys.path.insert(0, str(ROOT / "blender"))

from noisemaker_blender.compiler import compile_graph  # noqa: E402
from noisemaker_blender.runtime import graph_loader  # noqa: E402
from noisemaker_blender.runtime.pipeline import (  # noqa: E402
    collect_default_uniforms,
    resolve_dimension,
)

WIDTH, HEIGHT = 192, 128
SURFACES = ("vol0", "geo0", "vol1", "geo1", "vol2", "geo2")


def load(source):
    return graph_loader.Graph(compile_graph(source))


def size(graph, name):
    uniforms = collect_default_uniforms(graph)
    spec = graph.textures["global_" + name]
    return [resolve_dimension(spec["width"], WIDTH, uniforms),
            resolve_dimension(spec["height"], HEIGHT, uniforms)]


def volume_sizes(graph):
    return {p.get("func"): p["uniforms"].get("volumeSize")
            for p in graph.passes if "volumeSize" in (p.get("uniforms") or {})}


COPY_THEN_OVERWRITE = (
    "search synth3d, render\n"
    "noise3d(volumeSize: x16).write3d(vol0, geo0)\n"
    "read3d(vol0, geo0).write3d(vol1, geo1)\n"
    "noise3d(volumeSize: x32).write3d(vol0, geo0)\n"
    "read3d(vol1, geo1).render3d().write(o0)\n"
    "render(o0)\n"
)

FORMARD_READ = (
    "search synth3d, filter3d, render\n"
    "read3d(vol0, geo0).write3d(vol1, geo1)\n"
    "heightmap3d(volumeSize: x16).write3d(vol0, geo0)\n"
    "read3d(vol1, geo1).renderLandscape3d().write(o0)\n"
    "render(o0)\n"
)

DISTINCT_BUFFERS = (
    "search synth3d, render\n"
    "noise3d(volumeSize: x16).write3d(vol0, geo0)\n"
    "noise3d(volumeSize: x32).write3d(vol1, geo1)\n"
    "read3d(vol0, geo0).write3d(vol2, geo2)\n"
    "read3d(vol2, geo2).render3d().write(o0)\n"
    "render(o0)\n"
)


class VolumeCopyAtlasPreservationTests(unittest.TestCase):
    def test_copy_keeps_its_size_when_source_is_overwritten_larger(self):
        graph = load(COPY_THEN_OVERWRITE)
        # The source now really is the larger atlas.
        self.assertEqual(size(graph, "vol0"), [32, 1024])
        self.assertEqual(size(graph, "geo0"), [32, 1024])
        # The copy made at x16 is not resized by that overwrite.
        self.assertEqual(size(graph, "vol1"), [16, 256])
        self.assertEqual(size(graph, "geo1"), [16, 256])
        # The reader of the copy agrees with the atlas it samples.
        self.assertEqual(volume_sizes(graph).get("render3d"), 16)

    def test_copy_made_after_the_overwrite_takes_the_new_size(self):
        graph = load(
            "search synth3d, render\n"
            "noise3d(volumeSize: x16).write3d(vol0, geo0)\n"
            "noise3d(volumeSize: x32).write3d(vol0, geo0)\n"
            "read3d(vol0, geo0).write3d(vol1, geo1)\n"
            "read3d(vol1, geo1).render3d().write(o0)\n"
            "render(o0)\n"
        )
        for name in ("vol0", "geo0", "vol1", "geo1"):
            self.assertEqual(size(graph, name), [32, 1024], name)

    def test_forward_read_of_an_unknown_producer_still_resolves(self):
        graph = load(FORMARD_READ)
        for name in ("vol0", "geo0", "vol1", "geo1"):
            self.assertEqual(size(graph, name), [16, 256], name)

    def test_distinct_named_buffers_stay_isolated(self):
        graph = load(DISTINCT_BUFFERS)
        expected = {"vol0": [16, 256], "geo0": [16, 256],
                    "vol1": [32, 1024], "geo1": [32, 1024],
                    "vol2": [16, 256], "geo2": [16, 256]}
        for name, dims in expected.items():
            self.assertEqual(size(graph, name), dims, name)
        self.assertEqual(volume_sizes(graph).get("render3d"), 16)


if __name__ == "__main__":
    unittest.main()
