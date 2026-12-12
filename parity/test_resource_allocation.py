#!/usr/bin/env python3
"""allocate_resources releases a texture read under two names in one pass once.

Ported from reference `shaders/tests/test_resource_pooling.js` (upstream 8e583593). lighting
reads the same texture as inputTex and heightMap; releasing it once per name put its slot on the
free list twice, so two textures live at the same time were both given that slot.
"""

import sys
import unittest
from pathlib import Path

sys.path.insert(0, str(Path(__file__).resolve().parents[1] / "blender"))

from noisemaker_blender.compiler.resources import allocate_resources  # noqa: E402


class AllocateResourcesTests(unittest.TestCase):
    def test_unused_attachment_and_storage_texture_release_after_producer(self):
        allocations = allocate_resources([
            {"outputs": {"color": "volume", "geo": "unused"},
             "storageTextures": {"cache": "storage", "alias": "unused"}},
            {"inputs": {"src": "volume"}, "outputs": {"color": "image", "geo": "depth", "a": "extra"}},
        ])
        self.assertEqual(allocations["image"], allocations["unused"])
        self.assertEqual(allocations["depth"], allocations["storage"])
        self.assertEqual(len({allocations[t] for t in ("volume", "image", "depth", "extra")}), 4)

    def test_unwritten_color_alias_releases_the_upstream_output_after_read(self):
        allocations = allocate_resources([
            {"nodeId": "node_0", "outputs": {"out": "node_0_out"}},
            {"nodeId": "node_1", "inputs": {"inputColor": "node_1_inputColor"},
             "outputs": {"out": "node_1_out"}},
            {"nodeId": "node_2", "inputs": {"inputTex": "node_1_out"},
             "outputs": {"out": "node_2_out"}},
        ])
        self.assertNotEqual(allocations["node_0_out"], allocations["node_1_out"])
        self.assertEqual(allocations["node_0_out"], allocations["node_2_out"])

    def test_a_texture_read_under_two_names_in_one_pass_is_released_once(self):
        allocations = allocate_resources([
            {"outputs": {"out": "A"}},
            {"inputs": {"inputTex": "A", "heightMap": "A"}, "outputs": {"out": "B"}},
            {"inputs": {"inputTex": "B"}, "outputs": {"out": "C"}},
            {"inputs": {"inputTex": "B"}, "outputs": {"out": "D"}},
            {"inputs": {"a": "C", "b": "D"}, "outputs": {"out": "E"}},
        ])
        self.assertEqual(allocations["C"], allocations["A"], "C reuses the slot A released")
        self.assertNotEqual(allocations["D"], allocations["C"],
                            "C and D are live together and must not share a slot")


if __name__ == "__main__":
    unittest.main()
