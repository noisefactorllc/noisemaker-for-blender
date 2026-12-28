"""Blender 2.x: feedback read(oN) self-read and cross-surface pass isolation.

Compiles small DSL programs with the stdlib-only DSL front end and asserts that:
  * ``read(oN)`` binds ``inputTex`` to ``global_oN`` for the *same* N the user
    wrote (no collapse/renumber of the o0..o7 slot),
  * an effect whose pass reads ``selfTex``/``feedback`` receives a node-local
    double-buffer key, never the very surface it is writing in the same pass,
  * a chain that reads one surface and writes another keeps the two keys
    distinct, so a write cannot clobber the value the pass just sampled,
  * graph-level feedback detection (read-before-write of a global surface) sees
    the self-read chain and does not mistake a write-then-read scratch surface
    for cross-frame feedback.

Pure stdlib unittest, no Blender GUI, no GPU: needs ``blender`` on sys.path so
``noisemaker_blender.compiler`` imports.
"""

import os
import sys
import unittest

ROOT = os.path.dirname(os.path.dirname(os.path.abspath(__file__)))
BLENDER_DIR = os.path.join(ROOT, "blender")
if BLENDER_DIR not in sys.path:
    sys.path.insert(0, BLENDER_DIR)

from noisemaker_blender.compiler.compiler import compile_graph  # noqa: E402

PROLOGUE = "search synth, filter\n"


def compile_dsl(body):
    return compile_graph(PROLOGUE + body)


def passes_of(graph):
    return graph["passes"]


def input_refs(graph):
    refs = []
    for p in passes_of(graph):
        for value in (p.get("inputs") or {}).values():
            if isinstance(value, str):
                refs.append(value)
    return refs


def output_refs(graph):
    refs = []
    for p in passes_of(graph):
        for value in (p.get("outputs") or {}).values():
            if isinstance(value, str):
                refs.append(value)
    return refs


def plan_feedback(graph):
    """Recompute read-before-first-write detection over the expanded passes."""
    read_first = set()
    written = set()
    for p in passes_of(graph):
        outs = p.get("outputs") or p.get("storageTextures") or {}
        for ref in (p.get("inputs") or {}).values():
            if isinstance(ref, str) and ref.startswith("global_"):
                name = ref[len("global_"):]
                if name not in written:
                    read_first.add(name)
        for ref in outs.values():
            if isinstance(ref, str) and ref.startswith("global_"):
                written.add(ref[len("global_"):])
    return read_first & written


class FeedbackSelfReadTests(unittest.TestCase):
    def test_self_read_binds_own_surface(self):
        graph = compile_dsl(
            "noise().write(o0)\nread(o0).feedback().write(o0)\nrender(o0)\n"
        )
        self.assertEqual(graph["renderSurface"], "o0")
        feedback_pass = [
            p for p in passes_of(graph) if p.get("program") == "node_3_feedback"
        ]
        self.assertEqual(len(feedback_pass), 1, "feedback effect must expand one main pass")
        inputs = feedback_pass[0]["inputs"]
        self.assertEqual(inputs["inputTex"], "global_o0")
        # The self-sample must not alias the surface this chain writes, otherwise
        # the pass would read back what it is concurrently writing.
        self.assertNotEqual(inputs["selfTex"], "global_o0")
        self.assertIn(inputs["selfTex"], graph["textures"])
        self.assertEqual(output_refs(graph).count("global_o0"), 2)

    def test_self_read_keeps_slot_index(self):
        graph = compile_dsl(
            "noise().write(o5)\nread(o5).feedback().write(o5)\nrender(o5)\n"
        )
        self.assertEqual(graph["renderSurface"], "o5")
        inputs = [p["inputs"] for p in passes_of(graph) if p.get("program") == "node_3_feedback"][0]
        self.assertEqual(inputs["inputTex"], "global_o5")
        globals_seen = {r for r in input_refs(graph) + output_refs(graph) if r.startswith("global_")}
        self.assertEqual(globals_seen, {"global_o5"})

    def test_feedback_needs_no_o0_fallback(self):
        graph = compile_dsl(
            "noise().write(o7)\nread(o7).feedback(mix: 50).write(o7)\nrender(o7)\n"
        )
        joined = " ".join(input_refs(graph) + output_refs(graph))
        self.assertNotIn("global_o0", joined)
        self.assertNotIn("global_inputTex", joined)


class CrossSurfaceIsolationTests(unittest.TestCase):
    def test_read_a_write_b_keeps_keys_distinct(self):
        graph = compile_dsl(
            "noise().write(o2)\nread(o2).feedback().write(o6)\nrender(o6)\n"
        )
        self.assertEqual(graph["renderSurface"], "o6")
        inputs = [p["inputs"] for p in passes_of(graph) if p.get("program") == "node_3_feedback"][0]
        self.assertEqual(inputs["inputTex"], "global_o2")
        self.assertNotEqual(inputs["selfTex"], "global_o6")
        globals_seen = {r for r in input_refs(graph) + output_refs(graph) if r.startswith("global_")}
        self.assertIn("global_o2", globals_seen)
        self.assertIn("global_o6", globals_seen)
        # Writing o6 must not overwrite the source marginal surface o2.
        writes = [r for p in passes_of(graph) for r in (p.get("outputs") or {}).values()]
        self.assertEqual(writes.count("global_o2"), 1)
        self.assertGreaterEqual(writes.count("global_o6"), 1)

    def test_plain_read_write_blit_isolated(self):
        graph = compile_dsl("noise().write(o0)\nread(o0).write(o1)\nrender(o1)\n")
        blits = [p for p in passes_of(graph) if p.get("inputs", {}).get("src") == "global_o0"]
        self.assertTrue(blits, "read(o0) must consume global_o0")
        self.assertIn("global_o1", [r for p in passes_of(graph) for r in p["outputs"].values()])
        self.assertEqual(len([p for p in passes_of(graph) if p.get("id", "").startswith("final_blit")]), 0)


class FeedbackSurfacePlanTests(unittest.TestCase):
    def test_self_read_after_write_is_not_feedback(self):
        # read(oN) lowers to a plain blit of global_oN, so a chain that writes
        # oN first then reads it stays frame-local scratch: no cross-frame
        # feedback surface should be inferred.
        graph = compile_dsl(
            "noise().write(o3)\nread(o3).feedback().write(o3)\nrender(o3)\n"
        )
        self.assertEqual(plan_feedback(graph), set())

    def test_write_then_read_scratch_is_not_feedback(self):
        graph = compile_dsl("noise().write(o1)\nread(o1).write(o2)\nrender(o2)\n")
        self.assertEqual(plan_feedback(graph), set())

    def test_read_before_write_is_graph_feedback(self):
        # read(oN) with no preceding writer of oN is the true cross-frame case.
        graph = compile_dsl("read(o0).feedback(mix: 50).write(o0)\nrender(o0)\n")
        self.assertEqual(plan_feedback(graph), {"o0"})

    def test_cross_chain_surfaces_stay_separate(self):
        graph = compile_dsl(
            "noise(seed: 1).write(o0)\n"
            "read(o0).feedback(mix: 25).write(o1)\n"
            "render(o1)\n"
        )
        globals_seen = {r for r in input_refs(graph) + output_refs(graph) if r.startswith("global_")}
        self.assertTrue({"global_o0", "global_o1"} <= globals_seen, globals_seen)


class AllSlotBindingsTests(unittest.TestCase):
    def test_every_slot_self_read_never_aliases_o0(self):
        for i in range(8):
            with self.subTest(slot=i):
                name = "o%d" % i
                graph = compile_dsl(
                    "noise().write(%s)\n"
                    "read(%s).feedback(mix: 10).write(%s)\n"
                    "render(%s)\n" % (name, name, name, name)
                )
                self.assertEqual(graph["renderSurface"], name)
                seen = {
                    r for r in input_refs(graph) + output_refs(graph)
                    if r.startswith("global_")
                }
                # Exactly the slot the user wrote -- no renumber or o0 fallback.
                self.assertEqual(seen, {"global_" + name})


class TwoChainIsolationTests(unittest.TestCase):
    def test_parallel_chains_do_not_share_feedback_keys(self):
        graph = compile_dsl(
            "noise(seed: 1).write(o0)\n"
            "read(o0).feedback(mix: 10).write(o1)\n"
            "noise(seed: 9).write(o4)\n"
            "read(o4).feedback(mix: 80).write(o5)\n"
            "render(o5)\n"
        )
        self.assertEqual(graph["renderSurface"], "o5")
        self_tex = [
            p["inputs"]["selfTex"]
            for p in passes_of(graph)
            if (p.get("inputs") or {}).get("selfTex")
        ]
        self.assertEqual(len(self_tex), 2, self_tex)
        # Each chain gets its own node-local double buffer...
        self.assertEqual(len(set(self_tex)), 2, self_tex)
        # ...and neither borrows another chain's global surface.
        for key in self_tex:
            self.assertFalse(key.startswith("global_"), key)
            self.assertIn(key, graph["textures"])
        # Cross-surface inputs stay on their own reader chain.
        reads = [
            p["inputs"]["inputTex"]
            for p in passes_of(graph)
            if p.get("program", "").endswith("_feedback")
        ]
        self.assertEqual(reads, ["global_o0", "global_o4"])
        writes = [r for p in passes_of(graph) for r in p["outputs"].values()]
        for surf in ("global_o0", "global_o1", "global_o4", "global_o5"):
            self.assertEqual(writes.count(surf), 1, (surf, writes))


class SlotBoundsTests(unittest.TestCase):
    def test_out_of_range_surface_ref_rejected(self):
        for bad in ("o8", "o9"):
            with self.subTest(surface=bad):
                with self.assertRaises(Exception) as ctx:
                    compile_dsl("noise().write(%s)\nrender(%s)\n" % (bad, bad))
                self.assertIn("out of range", str(ctx.exception))


if __name__ == "__main__":
    unittest.main()
