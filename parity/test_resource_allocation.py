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

from noisemaker_blender.compiler.resources import (  # noqa: E402
    allocate_resources,
    analyze_liveness,
)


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

    def test_a_slot_released_in_a_pass_is_not_reused_inside_that_pass(self):
        # reference/04 §1.2 note: release enqueues availableAfter = i, and the
        # reuse test is `availableAfter < i` (strict), so a definition at pass i
        # can never take a slot released at pass i -- a pass must not alias its
        # own dying input as a fresh output.
        allocations = allocate_resources([
            {"outputs": {"color": "A"}},
            {"inputs": {"src": "A"}, "outputs": {"color": "B"}},
            {"inputs": {"src": "B"}, "outputs": {"color": "C"}},
        ])
        self.assertNotEqual(allocations["B"], allocations["A"],
                            "B is defined at the pass A dies in; the slot is not free yet")
        self.assertEqual(allocations["C"], allocations["A"],
                         "one pass later the released slot is reusable")

    def test_simultaneous_outputs_of_one_pass_get_distinct_slots(self):
        allocations = allocate_resources([
            {"outputs": {"color": "A", "geo": "B"}},
            {"inputs": {"src": "A"}, "outputs": {"color": "C"}},
            {"inputs": {"src": "A"}, "outputs": {"color": "D"}},
        ])
        self.assertNotEqual(allocations["A"], allocations["B"],
                            "A and B are live in the same pass")
        self.assertEqual(allocations["C"], allocations["B"],
                         "B dies at pass 1, so C (written at pass 2) recycles it")
        # C ends at pass 2 and D begins at pass 3: strictly sequential, so D
        # recycles the same slot rather than minting phys_2.
        self.assertEqual(allocations["D"], allocations["C"])
        self.assertEqual(sorted(set(allocations.values())), ["phys_0", "phys_1"])

    def test_output_listed_under_two_bindings_is_allocated_and_released_once(self):
        # outputs and storageTextures both name the same texture: a duplicate
        # allocation would mint a second phys_N, a duplicate release would put
        # one slot on the free list twice and hand it to two live textures.
        allocations = allocate_resources([
            {"outputs": {"color": "A"}, "storageTextures": {"cache": "A"}},
            {"inputs": {"src": "A"}, "outputs": {"color": "B"}},
            {"inputs": {"a": "B", "b": "C"}, "outputs": {"color": "D"}},
        ])
        self.assertEqual(allocations["A"], "phys_0")
        self.assertEqual(allocations["B"], "phys_1")
        # Two slots for three textures: the duplicate declaration must not mint
        # a second slot for A nor strand one on the free list.
        self.assertEqual(sorted(allocations.values()), ["phys_0", "phys_0", "phys_1"])
        self.assertEqual(allocations["D"], "phys_0", str(allocations))

    def test_double_named_output_releases_its_slot_only_once(self):
        # The discriminating shape for the case above. A texture declared under
        # both bindings and dying at its first pass enqueues its slot once per
        # binding; the free list is consumed front-to-back, so an unreleased
        # duplicate stays queued and hands a still-live texture's slot to a
        # later output. With the duplicate present C receives phys_0 while B
        # occupies it at pass 2.
        passes = [
            {"outputs": {"color": "A"}, "storageTextures": {"cache": "A"}},
            {"outputs": {"color": "B"}},
            {"inputs": {"src": "B"}, "outputs": {"color": "C"}},
        ]
        allocations = allocate_resources(passes)
        lifetime = analyze_liveness(passes)
        self.assertEqual(lifetime["B"]["end"], 2, "precondition: B is live at pass 2")
        self.assertEqual(allocations["A"], "phys_0")
        self.assertEqual(allocations["B"], "phys_0",
                         "A dies at pass 0, so B recycles its slot")
        self.assertNotEqual(allocations["C"], allocations["B"],
                            "B is still live at pass 2; its slot is not free")
        self.assertEqual(allocations["C"], "phys_1", str(allocations))

    def test_no_two_live_textures_ever_share_a_slot(self):
        # Sweep a diamond graph: every pair whose [start, end] windows overlap
        # must hold distinct physical slots, and the slot count must stay at the
        # max live width (2), i.e. recycling actually happens.
        passes = [
            {"outputs": {"color": "A"}},
            {"inputs": {"src": "A"}, "outputs": {"color": "B"}},
            {"inputs": {"src": "A"}, "outputs": {"color": "C"}},
            {"inputs": {"l": "B", "r": "C"}, "outputs": {"color": "D"}},
            {"inputs": {"src": "D"}, "outputs": {"color": "E"}},
        ]
        allocations = allocate_resources(passes)
        lifetime = analyze_liveness(passes)
        live = [t for t in allocations]
        for i, x in enumerate(live):
            for y in live[i + 1:]:
                overlap = not (lifetime[x]["end"] < lifetime[y]["start"]
                               or lifetime[y]["end"] < lifetime[x]["start"])
                if overlap:
                    self.assertNotEqual(allocations[x], allocations[y],
                                        "%s and %s are live together" % (x, y))
        self.assertEqual(len(set(allocations.values())), 3, str(allocations))

    def test_slot_count_equals_the_maximum_live_width(self):
        # Pool sizing: the slot count must be the peak number of simultaneously
        # live textures, not the texture count. A diamond's two arms are live
        # together (width 3 at pass 2: texA, texB, texC); the tail recycles, so
        # five textures still need only three slots.
        passes = [
            {"outputs": {"color": "A"}},
            {"inputs": {"src": "A"}, "outputs": {"color": "B"}},
            {"inputs": {"src": "A"}, "outputs": {"color": "C"}},
            {"inputs": {"l": "B", "r": "C"}, "outputs": {"color": "D"}},
            {"inputs": {"src": "D"}, "outputs": {"color": "E"}},
        ]
        lifetime = analyze_liveness(passes)
        peak = max(sum(1 for t in lifetime
                       if lifetime[t]["start"] <= i <= lifetime[t]["end"])
                   for i in range(len(passes)))
        allocations = allocate_resources(passes)
        self.assertEqual(allocations["E"], allocations["B"],
                         "texB dies at pass 3, so texE recycles its slot")
        self.assertEqual(peak, 3)
        self.assertEqual(len(set(allocations.values())), peak, str(allocations))

    def test_globals_and_malformed_passes_never_consume_or_strand_a_slot(self):
        # reference/04 §1.3: only `global_` ids are excluded, and only string
        # bindings from a dict `outputs`/`storageTextures` are textures. A
        # non-dict pass, a non-dict binding map, or a non-string id must not
        # mint a slot (which would shift every later phys_N) or leave a
        # phantom entry on the free list that a live texture could inherit.
        self.assertEqual(allocate_resources([]), {})
        self.assertEqual(analyze_liveness([]), {})
        self.assertEqual(allocate_resources([
            {"outputs": {"color": "global_o0"}, "storageTextures": {"c": "global_s"}},
            {"inputs": {"src": "global_o0"}, "outputs": {"color": "global_o1"}},
        ]), {}, "globals are pre-allocated and must never appear in the pool")

        allocations = allocate_resources([
            None,
            {"outputs": {"color": "global_o0"}},
            {"inputs": {"i": None}, "outputs": {"o": "A", "bad": 5},
             "storageTextures": []},
            {"inputs": {"src": "A"}, "outputs": {"color": "B"}},
        ])
        self.assertEqual(list(allocations), ["A", "B"], str(allocations))
        self.assertEqual(sorted(set(allocations.values())), ["phys_0", "phys_1"],
                         "junk bindings must not shift or gap the phys numbering: %s"
                         % allocations)
        lifetime = analyze_liveness([
            None, {"inputs": {"i": None}, "outputs": {"o": "A"}},
        ])
        self.assertEqual(lifetime, {"A": {"start": 1, "end": 1}})


if __name__ == "__main__":
    unittest.main()
