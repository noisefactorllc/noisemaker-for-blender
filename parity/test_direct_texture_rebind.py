#!/usr/bin/env python3
"""The saved draw from ``let a = noise().noise()`` still feeds the Blender
texture input after ``a`` is rebound to a bare ``noise``.

Production Python regression, 2.x only.  ``let c = a()`` saves the call of the
two-element chain, so the later ``let a = noise`` must not redirect the texture
consumer: ``noise().blendMode(blendTex: c)`` samples the original declared draw
(inner noise, seed 32), not the caller and not the rebound name.  The outer
starter draws seed 61.  The same binding is checked for the direct call form
``blendTex: c()``, for a blend held in a let and called as ``solid().d()``, for
a solid source (no outer noise, so no 61 promised), and for ``c``/``c()``
appearing twice in one rebound chain.

Everything is checked against the real compiled graph (``compile_graph``) and
the real validated plans (``compile``) with the real effect definitions; no
fixtures or mocks.  Producers are found by graph linkage, never by array order.
"""

import sys
import unittest
from pathlib import Path

sys.path.insert(0, str(Path(__file__).resolve().parents[1] / "blender"))

from noisemaker_blender.compiler import compile, compile_graph  # noqa: E402

SEARCH = "search synth, mixer\nseed 7\n"

BASE = ("let a = noise().noise()\n"
        "let c = a()\n"
        "let a = noise\n")

DIRECT = "noise().blendMode(blendTex: %s).write(o0)\nrender(o0)"
HELD = "let d = blendMode(blendTex: %s)\nsolid().d().write(o0)\nrender(o0)"
SOLID_SOURCE = ("let s = solid()\n"
                "let c = a()\n"
                "let a = noise\n"
                "s().blendMode(blendTex: c).write(o0)\nrender(o0)")


def graph_of(body):
    return compile_graph(SEARCH + body)


def producers(graph, texture):
    return [p for p in graph["passes"]
            if texture in (p.get("outputs") or {}).values()]


def producer(graph, texture):
    matches = producers(graph, texture)
    assert len(matches) == 1, "expected one producer for %s, got %r" % (texture, matches)
    return matches[0]


def of_key(graph, key):
    return [p for p in graph["passes"] if p.get("effectKey") == key]


def blend(graph):
    blends = of_key(graph, "mixer.blendMode")
    assert len(blends) == 1, "expected one blend pass, got %r" % blends
    return blends[0]


def seeds(graph):
    return [p["uniforms"].get("seed") for p in of_key(graph, "synth.noise")]


def assert_saved_draw(test, graph, starter_key="synth.noise"):
    """The blend's texture input is the saved declaration draw (seed 32)."""
    b = blend(graph)
    tex = b["inputs"]["tex"]
    test.assertNotEqual(tex, b["inputs"]["inputTex"])

    supply = producer(graph, tex)
    test.assertEqual(supply["effectKey"], "synth.noise")
    test.assertEqual(supply["func"], "noise")
    test.assertEqual(supply["uniforms"].get("seed"), 32)
    test.assertEqual(supply["inputs"], {})
    test.assertNotEqual(supply["nodeId"], b["nodeId"])

    # Graph linkage, not array order: the blend draws its texture from a pass
    # that is neither itself nor the starter.
    test.assertNotEqual(supply["outputs"]["fragColor"], b["inputs"]["inputTex"])

    starter = producer(graph, b["inputs"]["inputTex"])
    test.assertEqual(starter["effectKey"], starter_key)
    test.assertEqual(starter["inputs"], {})
    test.assertNotEqual(starter["nodeId"], supply["nodeId"])
    if starter_key == "synth.noise":
        # A noise starter draws seed 61; a solid starter draws no seed at all.
        test.assertEqual(starter["uniforms"].get("seed"), 61)
        test.assertEqual(seeds(graph), [61, 32])
    else:
        test.assertEqual(seeds(graph), [32])

    # Only the declared draw writes the sampled texture.
    for other in graph["passes"]:
        if other["nodeId"] != supply["nodeId"]:
            test.assertNotIn(tex, (other.get("outputs") or {}).values())
    return b, supply


class DirectTextureRebindTests(unittest.TestCase):
    def test_direct_saved_call_feeds_blend_tex(self):
        graph = graph_of(BASE + DIRECT % "c")
        assert_saved_draw(self, graph)

    def test_direct_call_form_matches_the_saved_identifier(self):
        graph = graph_of(BASE + DIRECT % "c()")
        assert_saved_draw(self, graph)

    def test_direct_call_form_agrees_with_the_identifier(self):
        kw = graph_of(BASE + DIRECT % "c")
        call = graph_of(BASE + DIRECT % "c()")
        self.assertEqual(blend(kw)["inputs"]["tex"], blend(call)["inputs"]["tex"])
        self.assertEqual(seeds(kw), seeds(call))

    def test_positional_saved_call_still_binds_the_texture(self):
        graph = graph_of(BASE + "noise().blendMode(c).write(o0)\nrender(o0)")
        assert_saved_draw(self, graph)

    def test_saved_source_and_occurrence_reach_the_validated_plans(self):
        result = compile(SEARCH + BASE + DIRECT % "c")
        self.assertEqual([d for d in result["diagnostics"] if d["severity"] == "error"], [])
        chain = result["plans"][0]["chain"]
        self.assertEqual(chain[0]["args"]["seed"], 61)
        self.assertEqual(chain[1]["args"]["seed"], 32)
        self.assertEqual(chain[1]["temp"], 1)
        blend_step = [s for s in chain if s["op"] == "mixer.blendMode"][0]
        self.assertEqual(blend_step["args"]["blendTex"], {"kind": "temp", "index": 1})
        self.assertEqual(blend_step["rawKwargs"]["blendTex"]["name"], "c")

    def test_c_and_c_call_in_one_rebound_chain_agree(self):
        graph = graph_of(BASE + "noise().blendMode(blendTex: c)"
                               ".blendMode(blendTex: c()).write(o0)\nrender(o0)")
        blends = of_key(graph, "mixer.blendMode")
        self.assertEqual(len(blends), 2)
        for b in blends:
            self.assertEqual(producer(graph, b["inputs"]["tex"])["uniforms"]["seed"], 32)
        self.assertEqual(blends[1]["inputs"]["inputTex"], blends[0]["outputs"]["fragColor"])
        blit = [p for p in graph["passes"] if p.get("func") == "blit"][0]
        self.assertEqual(blit["inputs"]["src"], blends[1]["outputs"]["fragColor"])
        self.assertEqual(graph["renderSurface"], "o0")

    def test_render_surface_blits_the_blend_output(self):
        graph = graph_of(BASE + DIRECT % "c")
        blit = [p for p in graph["passes"] if p.get("func") == "blit"][0]
        self.assertEqual(blit["inputs"]["src"], blend(graph)["outputs"]["fragColor"])
        self.assertEqual(blit["outputs"]["color"], "global_o0")
        self.assertEqual(graph["renderSurface"], "o0")


class HeldBlendRebindTests(unittest.TestCase):
    def test_blend_held_in_let_loads_the_saved_texture(self):
        graph = graph_of(BASE + HELD % "c")
        b, supply = assert_saved_draw(self, graph, starter_key="synth.solid")
        solids = of_key(graph, "synth.solid")
        self.assertEqual(len(solids), 1)
        self.assertEqual(b["inputs"]["inputTex"], solids[0]["outputs"]["color"])
        self.assertEqual(solids[0]["nodeId"], "node_0")
        self.assertEqual(supply["uniforms"].get("seed"), 32)

    def test_held_blend_call_form(self):
        graph = graph_of(BASE + HELD % "c()")
        assert_saved_draw(self, graph, starter_key="synth.solid")

    def test_solid_source_has_no_outer_noise(self):
        # Corrected expectation: a solid source contributes no outer noise, so
        # there is no seed 61 here - only the saved declaration draw (32).
        graph = graph_of(SOLID_SOURCE)
        b = blend(graph)
        self.assertEqual(seeds(graph), [32])
        supply = producer(graph, b["inputs"]["tex"])
        self.assertEqual(supply["uniforms"]["seed"], 32)
        starter = producer(graph, b["inputs"]["inputTex"])
        self.assertEqual(starter["effectKey"], "synth.solid")
        self.assertEqual(starter["uniforms"]["color"], [0.5, 0.5, 0.5])
        self.assertNotIn(61, seeds(graph))

    def test_ordinary_and_copied_calls_stay_valid(self):
        # An ordinary inline blend texture and an unrebound copy both compile.
        ordinary = graph_of("noise().blendMode(blendTex: noise().noise())"
                            ".write(o0)\nrender(o0)")
        self.assertEqual(len(of_key(ordinary, "mixer.blendMode")), 1)
        self.assertEqual(len(of_key(ordinary, "synth.noise")), 3)  # 8, 93, 93
        copied_body = ("let a = noise().noise()\nlet c = a()\nlet a = noise\n"
                       "let d = c\nd().write(o0)\nrender(o0)")
        copied = compile(SEARCH + copied_body)
        self.assertEqual([d for d in copied["diagnostics"] if d["severity"] == "error"], [])
        copied_graph = compile_graph(SEARCH + copied_body)
        self.assertEqual(len(of_key(copied_graph, "synth.noise")), 1)
        self.assertEqual(seeds(copied_graph), [32])
        planned = [step["args"]["seed"] for plan in copied["plans"]
                   for step in plan["chain"] if step.get("op") == "synth.noise"]
        self.assertEqual(planned, [32])


if __name__ == "__main__":
    unittest.main()
