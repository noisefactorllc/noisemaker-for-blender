#!/usr/bin/env python3
"""Multi-output surfaces o0..o7 stay isolated, and an unused saved chain is inert.

Production Python regression.  Every ``write(oN)`` must land in its own
``global_oN`` surface fed only by the pass that drew it, so eight writers (and
writers declared out of order) never share, reorder or clobber one another's
attachment.  A saved chain (``let s = ...``) that no statement chain ever draws
must contribute no pass, no write and no reordering: its neighbours' written
outputs and the ``render`` surface are exactly what they are without it.
"""

import sys
import unittest
from pathlib import Path

sys.path.insert(0, str(Path(__file__).resolve().parents[1] / "blender"))

from noisemaker_blender.compiler import compile, compile_graph  # noqa: E402

SEARCH = "search synth, filter, mixer\nseed 7\n"


def writes(graph):
    """(src, surface) for every pass that writes a global surface, in order."""
    return [(p["inputs"].get("src"), p["outputs"].get("color"))
            for p in graph["passes"]
            if p["outputs"].get("color", "").startswith("global_")]


def shape(graph):
    """Pass structure with draws and seeds removed (surfaces, wiring, order)."""
    return [(p["passType"], p["func"], dict(p["inputs"]), dict(p["outputs"]))
            for p in graph["passes"]]


def seed_by_node(graph):
    return {p["nodeId"]: p["uniforms"].get("seed")
            for p in graph["passes"] if p["uniforms"].get("seed") is not None}


class MultiOutputIsolationTests(unittest.TestCase):
    def test_eight_writers_keep_one_attachment_each(self):
        source = SEARCH + "".join("noise(seed: %d).write(o%d)\n" % (i + 1, i)
                                 for i in range(8)) + "render(o7)"
        graph = compile_graph(source)
        self.assertEqual(graph["renderSurface"], "o7")
        got = writes(graph)
        self.assertEqual([surface for _, surface in got],
                         ["global_o%d" % i for i in range(8)])
        self.assertEqual(len(set(surface for _, surface in got)), 8)
        # Each write is fed by the drawing pass immediately before it, and by
        # no other pass, so no surface samples a neighbour's draw.
        self.assertEqual(len(graph["passes"]), 16)
        for index, (src, _) in enumerate(got):
            effect = graph["passes"][2 * index]
            self.assertEqual(effect["passType"], "effect")
            self.assertEqual(effect["outputs"]["fragColor"], src)
        sources = [src for src, _ in got]
        self.assertEqual(len(set(sources)), 8)

    def test_each_surface_carries_only_its_own_draw(self):
        source = SEARCH + "".join("noise(seed: %d).write(o%d)\n" % (i + 1, i)
                                  for i in range(8)) + "render(o4)"
        graph = compile_graph(source)
        seeds = seed_by_node(graph)
        got = writes(graph)
        self.assertEqual([seeds[src[: -len("_out")]] for src, _ in got],
                         list(range(1, 9)))

    def test_out_of_order_writes_do_not_share_or_move_attachments(self):
        graph = compile_graph(SEARCH +
                              "solid().write(o5)\n"
                              "noise(seed: 2).write(o2)\n"
                              "perlin(seed: 3).write(o0)\n"
                              "render(o2)")
        self.assertEqual(graph["renderSurface"], "o2")
        self.assertEqual([surface for _, surface in writes(graph)],
                         ["global_o5", "global_o2", "global_o0"])
        self.assertEqual([p["func"] for p in graph["passes"] if p["passType"] == "effect"],
                         ["solid", "noise", "perlin"])
        plans = compile(SEARCH + "solid().write(o5)\n"
                        "noise(seed: 2).write(o2)\n"
                        "perlin(seed: 3).write(o0)\n"
                        "render(o2)")
        self.assertEqual([plan["write"] for plan in plans["plans"]],
                         [{"kind": "output", "name": name} for name in ("o5", "o2", "o0")])
        self.assertEqual(plans["render"], "o2")

    def test_unused_saved_chain_adds_no_pass_and_no_write(self):
        used = compile_graph(SEARCH + "noise().write(o0)\nrender(o0)")
        unused = compile_graph(SEARCH + "let s = noise().blur().invert()\n"
                                       "noise().write(o0)\nrender(o0)")
        self.assertEqual(shape(unused), shape(used))
        self.assertEqual(writes(unused), [writes(used)[0]])
        self.assertEqual([p["nodeId"] for p in unused["passes"]],
                         ["node_0", "node_1"])
        self.assertEqual(unused["renderSurface"], "o0")

    def test_unused_saved_chain_between_writers_leaves_both_writes_intact(self):
        graph = compile_graph(SEARCH +
                              "noise(seed: 1).write(o2)\n"
                              "let s = noise().blur().invert()\n"
                              "solid().write(o5)\n"
                              "render(o5)")
        self.assertEqual([surface for _, surface in writes(graph)],
                         ["global_o2", "global_o5"])
        self.assertEqual([p["func"] for p in graph["passes"]],
                         ["noise", "blit", "solid", "blit"])
        self.assertEqual(graph["renderSurface"], "o5")

    def test_unused_saved_chain_over_a_written_surface_reads_nothing(self):
        graph = compile_graph(SEARCH +
                              "noise(seed: 1).write(o3)\n"
                              "let s = read(o3)\n"
                              "solid().write(o0)\n"
                              "render(o0)")
        self.assertEqual([surface for _, surface in writes(graph)],
                         ["global_o3", "global_o0"])
        # The saved read is never expanded, so global_o3 has a single consumer.
        self.assertNotIn("global_o3", [p["inputs"].get("src") for p in graph["passes"]])
        self.assertEqual(graph["renderSurface"], "o0")

    def test_saved_copies_and_saved_blends_are_inert_too(self):
        for body in ("let s = noise()\nlet t = s()\n",
                     "let d = blendMode(blendTex: noise())\n",
                     "let s = noise()\nlet s = perlin()\n"):
            with self.subTest(body=body.strip()):
                graph = compile_graph(SEARCH + body + "solid().write(o4)\nrender(o4)")
                self.assertEqual([surface for _, surface in writes(graph)],
                                 ["global_o4"])
                self.assertEqual([p["func"] for p in graph["passes"]], ["solid", "blit"])

    def test_unused_chain_does_not_change_written_outputs_across_recompiles(self):
        body = ("".join("noise(seed: %d).write(o%d)\n" % (i + 1, i) for i in range(8))
                + "render(o6)")
        plain = compile_graph(SEARCH + body)
        unused = compile_graph(SEARCH + "let g = perlin().blur()\n" + body)
        self.assertEqual(shape(unused), shape(plain))
        self.assertEqual(writes(unused), writes(plain))
        self.assertEqual(unused["allocations"], plain["allocations"])
        self.assertEqual(compile_graph(SEARCH + "let g = perlin().blur()\n" + body),
                         unused)


if __name__ == "__main__":
    unittest.main()
