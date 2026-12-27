#!/usr/bin/env python3
"""Calling a saved draw at the saving let binds the blend texture to that draw.

Production Python regression, 2.x only (GAP-064).  ``let a =
noise().noise()`` saves a two-element chain, ``let c = a()`` saves the call of
it, and the later ``let a = noise`` rebinds the name.  A blend held in the next
let (``let d = blendMode(blendTex: c)``) and started by ``solid().d()`` must
still sample the draw saved at ``c`` - the inner noise, seed 32 - and nothing
else.  The identical program written with a direct ``let t = c`` then
``solid().blendMode(blendTex: t)`` is the control: same graph, same plan, same
saved draw.  The same binding is checked for the call form ``blendTex: c()``
and the positional ``blendMode(c)``, and a quoted ``blendTex: "c"`` is
confirmed to be a compiler error rather than a silent rebind.

Everything runs on the real shipped compiler (``compile_graph`` and
``compile``) with the real effect definitions; no fixtures or mocks.
Producers are found by graph linkage, never by array order.
"""

import sys
import unittest
from pathlib import Path

sys.path.insert(0, str(Path(__file__).resolve().parents[1] / "blender"))

from noisemaker_blender.compiler import (  # noqa: E402
    CompilationError,
    compile,
    compile_graph,
)

SEARCH = "search synth, mixer\nseed 7\n"

BASE = ("let a = noise().noise()\n"
        "let c = a()\n"
        "let a = noise\n")

# The task's program: the blend is held in ``d`` and started by ``solid()``.
HELD = "let d = blendMode(blendTex: %s)\nsolid().d().write(o0)\nrender(o0)"
TARGET = BASE + HELD % "c"
CONTROL = ("let t = c\n"
           "solid().blendMode(blendTex: t).write(o0)\n"
           "render(o0)")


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


def plan_chain(body):
    result = compile(SEARCH + body)
    errors = [d for d in result["diagnostics"] if d["severity"] == "error"]
    assert errors == [], errors
    assert len(result["plans"]) == 1, result["plans"]
    return result["plans"][0]["chain"]


def assert_saved_draw(test, graph):
    """The blend's texture input is the draw saved at ``c`` (seed 32)."""
    b = blend(graph)
    tex = b["inputs"]["tex"]
    test.assertNotEqual(tex, b["inputs"]["inputTex"])

    supply = producer(graph, tex)
    test.assertEqual(supply["effectKey"], "synth.noise")
    test.assertEqual(supply["func"], "noise")
    test.assertEqual(supply["uniforms"].get("seed"), 32)
    test.assertEqual(supply["inputs"], {})
    test.assertNotEqual(supply["nodeId"], b["nodeId"])

    # A solid starter: no outer noise, so only the saved draw draws a seed.
    starter = producer(graph, b["inputs"]["inputTex"])
    test.assertEqual(starter["effectKey"], "synth.solid")
    test.assertEqual(starter["inputs"], {})
    test.assertEqual(starter["uniforms"]["color"], [0.5, 0.5, 0.5])
    test.assertNotEqual(starter["nodeId"], supply["nodeId"])
    test.assertEqual(seeds(graph), [32])
    test.assertNotIn(61, seeds(graph))

    # Only the draw saved at ``c`` writes the sampled texture.
    for other in graph["passes"]:
        if other["nodeId"] != supply["nodeId"]:
            test.assertNotIn(tex, (other.get("outputs") or {}).values())
    return b, supply


class PartialCallSavedDrawTests(unittest.TestCase):
    def test_held_blend_from_partial_call_feeds_blend_tex(self):
        graph = graph_of(TARGET)
        b, supply = assert_saved_draw(self, graph)
        solids = of_key(graph, "synth.solid")
        self.assertEqual(len(solids), 1)
        self.assertEqual(b["inputs"]["inputTex"], solids[0]["outputs"]["color"])
        self.assertEqual(supply["uniforms"].get("seed"), 32)

    def test_matches_the_direct_let_control(self):
        target = graph_of(TARGET)
        control = graph_of(BASE + CONTROL)
        assert_saved_draw(self, target)
        assert_saved_draw(self, control)
        self.assertEqual(blend(target)["inputs"]["tex"],
                         blend(control)["inputs"]["tex"])
        self.assertEqual(seeds(target), seeds(control))
        self.assertEqual([p.get("effectKey") for p in target["passes"]],
                         [p.get("effectKey") for p in control["passes"]])
        self.assertEqual(target["renderSurface"], control["renderSurface"])

    def test_plans_match_the_direct_let_control(self):
        # Held blends (any ``let d = blendMode(...)``) carry no per-step
        # labels in the plan, so the comparison is over op, temp, 'from'
        # linkage and args - the draw the texture resolves to.
        target = plan_chain(TARGET)
        control = plan_chain(BASE + CONTROL)
        shape = [[s["op"], s["temp"], s["from"], s["args"]] for s in target]
        self.assertEqual(shape,
                         [[s["op"], s["temp"], s["from"], s["args"]] for s in control])
        self.assertEqual([s["op"] for s in target],
                         ["synth.solid", "synth.noise", "mixer.blendMode", "_write"])
        self.assertEqual([step["args"]["seed"] for step in target
                          if step.get("op") == "synth.noise"], [32])
        blend_step = [s for s in target if s["op"] == "mixer.blendMode"][0]
        self.assertEqual(blend_step["args"]["blendTex"], {"kind": "temp", "index": 1})
        self.assertEqual(blend_step["from"], 0)
        self.assertEqual(target[-1]["args"]["tex"], {"kind": "output", "name": "o0"})

    def test_direct_let_control_keeps_its_raw_kwarg(self):
        # The control names its texture through a let; the target through the
        # partial call.  Both resolve to the same temp.
        control = plan_chain(BASE + CONTROL)
        blend_step = [s for s in control if s["op"] == "mixer.blendMode"][0]
        self.assertEqual(blend_step["rawKwargs"]["blendTex"], {"name": "t", "type": "Ident"})

    def test_partial_call_inside_the_held_blend_agrees(self):
        # Held blend and the call form of the saved partial together.
        graph = graph_of(BASE + HELD % "c()")
        assert_saved_draw(self, graph)
        self.assertEqual(blend(graph)["inputs"]["tex"],
                         blend(graph_of(TARGET))["inputs"]["tex"])

    def test_quoted_form_is_rejected_not_silently_rerouted(self):
        # A quoted name is not a texture argument; the compiler reports an
        # error rather than binding the rebound ``a``.
        with self.assertRaises(CompilationError) as caught:
            graph_of(BASE + HELD % '"c"')
        self.assertIn("blendTex", str(caught.exception))

    def test_positional_form_agrees(self):
        graph = graph_of(BASE + "let d = blendMode(c)\n"
                                "solid().d().write(o0)\nrender(o0)")
        assert_saved_draw(self, graph)

    def test_render_surface_blits_the_held_blend(self):
        graph = graph_of(TARGET)
        blit = [p for p in graph["passes"] if p.get("func") == "blit"][0]
        self.assertEqual(blit["inputs"]["src"], blend(graph)["outputs"]["fragColor"])
        self.assertEqual(blit["outputs"]["color"], "global_o0")
        self.assertEqual(graph["renderSurface"], "o0")

    def test_errors_are_empty(self):
        result = compile(SEARCH + TARGET)
        self.assertEqual([d for d in result["diagnostics"]
                          if d["severity"] == "error"], [])


if __name__ == "__main__":
    unittest.main()
