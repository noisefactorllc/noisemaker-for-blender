#!/usr/bin/env python3
"""A let-captured producer chain stays the texture argument, and an authored
solid color survives validation and graph extraction.

Production Python regressions for two Blender compiler fixes:

1. ``let c = noise().blur()`` handed to ``solid().blendMode(c)`` must be
   accepted (no S006 "Starter chain missing write() call", no S005) and the
   blend must sample the *blur output* temp, which traces back through blur to
   the noise pass.  The let holds a starter chain that is never itself written,
   so a validator that inspects the let's chain instead of the argument's
   surface rejects the program.

2. ``solid(vec3(0.1, 0.2, 0.3))`` must carry the three authored components into
   the pass uniform, not fall back to the default grey and not raise S002 for a
   valid three-component vector.

Both are checked against real ``compile`` (stage 1) and real ``compile_graph``
(stage 2 + allocation), with the real effect definitions: no synthetic
fixtures, no mocked passes.  Programs use ``search synth, filter, mixer`` and
``seed 7`` as published.
"""

import sys
import unittest
from pathlib import Path

ROOT = Path(__file__).resolve().parents[1]
sys.path.insert(0, str(ROOT / "blender"))

from noisemaker_blender.compiler import (  # noqa: E402
    compile,
    compile_graph,
    draws,
)

SEARCH = "search synth, filter, mixer\n"
SEED = "seed 7\n"

CHAIN_TEXTURE = (
    "let c = noise().blur()\n"
    "solid().blendMode(c).write(o0)\n"
    "render(o0)"
)

AUTHORED_COLOR = "solid(vec3(0.1, 0.2, 0.3)).write(o0)\nrender(o0)"

TWO_SOLIDS = (
    "solid(vec3(0.1, 0.2, 0.3)).write(o0)\n"
    "solid(vec3(0.7, 0.8, 0.9)).write(o1)\n"
    "render(o0)"
)

# A captured chain rebound to itself, then used as the texture argument.
REBOUND_TEXTURE = (
    "let c = noise().blur()\n"
    "let c = c\n"
    "solid().blendMode(c).write(o0)\n"
)


def _noise_seed(key):
    """The inherited noise seed for ``key`` under ``seed 7``, recomputed."""
    return draws.integer(
        draws.draw(7, "%s/synth.noise@noise_1/seed/inherit" % key), 1, 100)


def rebind_seed():
    """Seed of the declaration draw that the self-rebind must replay."""
    return _noise_seed("let:c")


def inline_seed():
    """Seed of an unbound ``noise()`` occurrence: the plausible-wrong value."""
    return _noise_seed("synth.noise@noise_1")



def graph_of(body):
    return compile_graph(SEARCH + SEED + body)


def passes_for(graph, func_name):
    return [p for p in graph["passes"] if p.get("func") == func_name]


def producer_of(graph, texture):
    """Find the single pass that produces ``texture``."""
    match = [p for p in graph["passes"] if texture in (p.get("outputs") or {}).values()]
    assert len(match) == 1, "expected one producer for %s, got %r" % (texture, match)
    return match[0]


def trace_producers(graph, texture):
    """Walk the primary texture input back from ``texture`` to a chain start."""
    chain = []
    current = texture
    while current is not None:
        pass_ = producer_of(graph, current)
        chain.append(pass_)
        inputs = pass_.get("inputs") or {}
        current = inputs.get("inputTex") or inputs.get("src")
    return chain


class ChainTextureArgumentTests(unittest.TestCase):
    def test_let_captured_chain_is_accepted_without_s006(self):
        result = compile(SEARCH + SEED + CHAIN_TEXTURE)
        codes = [d["code"] for d in result["diagnostics"]]
        self.assertNotIn("S006", codes)
        self.assertNotIn("S005", codes)
        self.assertEqual([d for d in result["diagnostics"] if d["severity"] == "error"], [])

    def test_chain_survives_into_the_validated_plans(self):
        result = compile(SEARCH + SEED + CHAIN_TEXTURE)
        ops = [entry["op"] for entry in result["plans"][0]["chain"]]
        self.assertEqual(
            ops,
            ["synth.solid", "synth.noise", "filter.blur", "mixer.blendMode", "_write"],
        )
        blend = result["plans"][0]["chain"][3]
        self.assertEqual(blend["args"]["blendTex"]["kind"], "temp")
        blur_temp = result["plans"][0]["chain"][2]["temp"]
        self.assertEqual(blend["args"]["blendTex"]["index"], blur_temp)

    def test_blend_samples_the_blur_output_not_the_solid(self):
        graph = graph_of(CHAIN_TEXTURE)
        blends = passes_for(graph, "blendMode")
        self.assertEqual(len(blends), 1)
        blend = blends[0]
        self.assertEqual(blend["inputs"]["inputTex"], "node_0_out")

        blur_passes = passes_for(graph, "blur")
        self.assertEqual(len(blur_passes), 2)
        self.assertEqual(blur_passes[-1]["outputs"]["fragColor"], blend["inputs"]["tex"])

        texture_producer = producer_of(graph, blend["inputs"]["tex"])
        self.assertEqual(texture_producer["func"], "blur")
        self.assertEqual(texture_producer["effectKey"], "filter.blur")

        chain = trace_producers(graph, blend["inputs"]["tex"])
        self.assertEqual([p["effectKey"] for p in chain], ["filter.blur", "filter.blur", "synth.noise"])
        noise = chain[-1]
        self.assertEqual(noise["uniforms"].get("seed"), 83)
        self.assertEqual(noise["inputs"], {})

        self.assertNotEqual(blend["inputs"]["tex"], blend["inputs"]["inputTex"])
        self.assertNotEqual(texture_producer["nodeId"], blend["nodeId"])

    def test_render_surface_is_the_blend_output(self):
        graph = graph_of(CHAIN_TEXTURE)
        self.assertEqual(graph["renderSurface"], "o0")
        blends = passes_for(graph, "blendMode")
        blits = [p for p in graph["passes"] if p.get("func") == "blit"]
        self.assertEqual(len(blits), 1)
        self.assertEqual(blits[0]["inputs"]["src"], blends[0]["outputs"]["fragColor"])
        self.assertEqual(blits[0]["outputs"]["color"], "global_o0")

    def test_the_same_chain_through_a_second_let_alias(self):
        body = "let c = noise().blur()\nlet d = c\nsolid().blendMode(d).write(o0)\nrender(o0)"
        graph = graph_of(body)
        blend = passes_for(graph, "blendMode")[0]
        self.assertEqual(producer_of(graph, blend["inputs"]["tex"])["func"], "blur")

    def test_a_written_starter_chain_keeps_its_own_output(self):
        body = "let c = noise().blur()\nnoise().blendMode(c).write(o0)\nrender(o0)"
        graph = graph_of(body)
        blend = passes_for(graph, "blendMode")[0]
        self.assertEqual(producer_of(graph, blend["inputs"]["tex"])["func"], "blur")
        self.assertEqual([p["func"] for p in graph["passes"]].count("noise"), 2)

    def test_self_rebound_chain_keeps_its_blur_surface(self):
        # A ``let c = c`` self-rebind replays the same Chain (validator §2.10),
        # so blendMode must still sample the blur temp, not the solid, and the
        # traced noise seed must stay the declaration draw.  The expected seed
        # is recomputed from the draw primitive (83 in this scope) instead of
        # being copied from the compiler; the inline control below draws 8, so
        # a resolver that loses the declaration site shows up here.
        graph = graph_of(REBOUND_TEXTURE + "render(o0)")
        blends = passes_for(graph, "blendMode")
        self.assertEqual(len(blends), 1)
        blend = blends[0]
        self.assertEqual(blend["inputs"]["inputTex"], "node_0_out")
        chain = trace_producers(graph, blend["inputs"]["tex"])
        self.assertEqual([p["effectKey"] for p in chain],
                         ["filter.blur", "filter.blur", "synth.noise"])
        noise = chain[-1]
        self.assertEqual(noise["uniforms"].get("seed"), rebind_seed())
        self.assertEqual(noise["uniforms"].get("seed"), 83)
        self.assertNotEqual(noise["uniforms"].get("seed"), inline_seed())

    def test_self_rebind_does_not_double_the_blur_passes(self):
        # The rebind must not re-expand the saved chain: the same program as
        # test_blend_samples_the_blur_output_not_the_solid (three passes with
        # two blurs) and exactly one render blit.
        graph = graph_of(REBOUND_TEXTURE + "render(o0)")
        self.assertEqual([p["func"] for p in graph["passes"]].count("blur"), 2)
        self.assertEqual([p["func"] for p in graph["passes"]].count("noise"), 1)
        blits = [p for p in graph["passes"] if p.get("func") == "blit"]
        self.assertEqual(len(blits), 1)
        self.assertEqual(blits[0]["outputs"]["color"], "global_o0")


class AuthoredSolidColorTests(unittest.TestCase):
    def test_three_components_reach_the_validated_args(self):
        result = compile(SEARCH + SEED + AUTHORED_COLOR)
        self.assertEqual(result["diagnostics"], [])
        args = result["plans"][0]["chain"][0]["args"]
        self.assertEqual(args["color"], [0.1, 0.2, 0.3])

    def test_no_s002_for_a_valid_vec3(self):
        result = compile(SEARCH + SEED + AUTHORED_COLOR)
        self.assertNotIn("S002", [d["code"] for d in result["diagnostics"]])

    def test_pass_uniform_carries_the_authored_components(self):
        graph = graph_of(AUTHORED_COLOR)
        solid = passes_for(graph, "solid")[0]
        self.assertEqual(solid["uniforms"]["color"], [0.1, 0.2, 0.3])
        self.assertEqual(solid["uniforms"]["alpha"], 1)
        self.assertNotEqual(solid["uniforms"]["color"], [0.5, 0.5, 0.5])

    def test_components_are_not_default_grey_in_the_validated_plans(self):
        result = compile(SEARCH + SEED + AUTHORED_COLOR)
        color = result["plans"][0]["chain"][0]["args"]["color"]
        self.assertEqual(color, [0.1, 0.2, 0.3])
        self.assertNotEqual(color, [0.5, 0.5, 0.5])

    def test_color_and_chain_texture_together(self):
        body = (
            "let c = noise().blur()\n"
            "solid(vec3(0.1, 0.2, 0.3)).blendMode(c).write(o0)\n"
            "render(o0)"
        )
        graph = graph_of(body)
        solid = passes_for(graph, "solid")
        self.assertEqual(len(solid), 1)
        solid = solid[0]
        self.assertEqual(solid["uniforms"]["color"], [0.1, 0.2, 0.3])
        self.assertEqual(solid["nodeId"], "node_0")
        blend = passes_for(graph, "blendMode")[0]
        self.assertEqual(blend["inputs"]["inputTex"], solid["outputs"]["color"])
        texture_producer = producer_of(graph, blend["inputs"]["tex"])
        self.assertEqual(texture_producer["func"], "blur")
        self.assertEqual(texture_producer["effectKey"], "filter.blur")
        self.assertNotEqual(blend["inputs"]["tex"], blend["inputs"]["inputTex"])
        self.assertEqual(
            [p["effectKey"] for p in trace_producers(graph, blend["inputs"]["tex"])],
            ["filter.blur", "filter.blur", "synth.noise"],
        )
        written = [p for p in graph["passes"] if p["func"] == "blit"][0]
        self.assertEqual(written["inputs"]["src"], blend["outputs"]["fragColor"])

    def test_components_outside_the_unit_range_are_kept_verbatim(self):
        # Only finiteness is validated on a vec3 component, not the 0..1
        # range, so HDR and negative authored values reach the pass uniform.
        result = compile(SEARCH + SEED + "solid(vec3(1.5, -0.25, 0)).write(o0)\nrender(o0)")
        self.assertEqual(result["diagnostics"], [])
        self.assertEqual(
            result["plans"][0]["chain"][0]["args"]["color"], [1.5, -0.25, 0])

    def test_one_bad_component_zeroes_only_that_component(self):
        # A literal bad component is replaced by 0 and the other two survive.
        result = compile(SEARCH + SEED + 'solid(vec3(0.1, "x", 0.3)).write(o0)\nrender(o0)')
        self.assertEqual([d["code"] for d in result["diagnostics"]], ["S002"])
        self.assertEqual(
            result["plans"][0]["chain"][0]["args"]["color"], [0.1, 0, 0.3])

    def test_nonfinite_component_falls_back_to_grey_with_the_finite_hint(self):
        # A non-literal non-finite component (let-bound Infinity) cannot be
        # zeroed per component, so the whole colour falls back to the default
        # and the diagnostic names the finiteness rule.
        result = compile(
            SEARCH + SEED + "let k = 1/0\nsolid(vec3(0.1, k, 0.3)).write(o0)\nrender(o0)")
        self.assertIn("requires a finite number", result["diagnostics"][0]["message"])
        self.assertEqual(
            result["plans"][0]["chain"][0]["args"]["color"], [0.5, 0.5, 0.5])

    def test_greyscale_expression_still_falls_back(self):
        # Control: a non-literal color argument keeps the documented S002 path.
        result = compile(SEARCH + SEED + "solid(0.1).write(o0)\nrender(o0)")
        self.assertEqual([d["code"] for d in result["diagnostics"]], ["S002"])

    def test_a_four_component_literal_keeps_its_alpha_not_the_default(self):
        # reference/02-validator.md §6.4: a vec4 call with four numeric
        # components is the accepted four-component form, so the alpha
        # component survives instead of collapsing to the default 1.
        result = compile(
            SEARCH + SEED + "solid(vec4(0.1, 0.2, 0.3, 0.5)).write(o0)\nrender(o0)")
        self.assertEqual(result["diagnostics"], [])
        self.assertEqual(
            result["plans"][0]["chain"][0]["args"]["color"], [0.1, 0.2, 0.3, 0.5])

    def test_a_truncated_vec3_literal_is_rejected_as_a_whole(self):
        # Wrong arity is not a partially usable colour: the reference pushes
        # S002 for the argument and keeps the authored default, so two
        # components must not reach the args as a two-element colour.
        result = compile(SEARCH + SEED + "solid(vec3(0.1, 0.2)).write(o0)\nrender(o0)")
        self.assertEqual([d["code"] for d in result["diagnostics"]], ["S002"])
        self.assertEqual(
            result["plans"][0]["chain"][0]["args"]["color"], [0.5, 0.5, 0.5])

    def test_a_hex_literal_color_reaches_the_uniform_as_rgba(self):
        # reference/02-validator.md §6.2: a Color node is the accepted form
        # for a colour parameter, so it must not take the S002 path.
        result = compile(SEARCH + SEED + "solid(#ff0000).write(o0)\nrender(o0)")
        self.assertEqual(result["diagnostics"], [])
        self.assertEqual(
            result["plans"][0]["chain"][0]["args"]["color"], [1, 0, 0, 1])

    def test_vec4_per_component_and_arity_handling(self):
        # §6.4 mirrors §6.3: a bad literal component is zeroed in place, a
        # wrong arity rejects the whole argument, and a non-literal
        # non-finite component falls back to the authored default.
        zeroed = compile(
            SEARCH + SEED + 'solid(vec4(0.1, "x", 0.3, 0.5)).write(o0)\nrender(o0)')
        self.assertEqual([d["code"] for d in zeroed["diagnostics"]], ["S002"])
        self.assertEqual(
            zeroed["plans"][0]["chain"][0]["args"]["color"], [0.1, 0, 0.3, 0.5])
        for arity in ("vec4(0.1, 0.2, 0.3)", "vec4(0.1, 0.2)"):
            with self.subTest(spec=arity):
                wrong = compile(SEARCH + SEED + "solid(%s).write(o0)\nrender(o0)" % arity)
                self.assertEqual([d["code"] for d in wrong["diagnostics"]], ["S002"])
                self.assertEqual(
                    wrong["plans"][0]["chain"][0]["args"]["color"], [0.5, 0.5, 0.5])
        k = compile(
            SEARCH + SEED + "let k = 1/0\nsolid(vec4(0.1, k, 0.3, 0.5)).write(o0)\nrender(o0)")
        self.assertIn("requires a finite number", k["diagnostics"][0]["message"])
        self.assertEqual(
            k["plans"][0]["chain"][0]["args"]["color"], [0.5, 0.5, 0.5])

    def test_a_string_color_is_s001_while_vec3_is_not(self):
        # The string form is the S001 case for a colour parameter, distinct
        # from the S002 range case; both land on the same default.
        string = compile(SEARCH + SEED + 'solid("red").write(o0)\nrender(o0)')
        self.assertEqual([d["code"] for d in string["diagnostics"]], ["S001"])
        self.assertEqual(
            string["plans"][0]["chain"][0]["args"]["color"], [0.5, 0.5, 0.5])
        self.assertNotIn(
            "S001",
            [d["code"] for d in compile(SEARCH + SEED + AUTHORED_COLOR)["diagnostics"]])

    def test_authored_colors_do_not_bleed_between_chains(self):
        # Two solid chains in one program keep their own colour arguments: the
        # plan args, the pass uniform and the write target all pair up in
        # source order.  A resolver that reuses one argument slot shows the
        # first colour twice.
        result = compile(SEARCH + SEED + TWO_SOLIDS)
        self.assertEqual(result["diagnostics"], [])
        colors = [[entry["args"].get("color")
                   for entry in plan["chain"] if entry["op"] == "synth.solid"]
                  for plan in result["plans"]]
        self.assertEqual(colors, [[[0.1, 0.2, 0.3]], [[0.7, 0.8, 0.9]]])
        self.assertEqual([plan["write"]["name"] for plan in result["plans"]], ["o0", "o1"])
        graph = graph_of(TWO_SOLIDS)
        self.assertEqual([p["uniforms"].get("color") for p in passes_for(graph, "solid")],
                         [[0.1, 0.2, 0.3], [0.7, 0.8, 0.9]])

    def test_color_survives_around_a_self_rebound_chain(self):
        # The colour argument is still propagated when the texture argument is
        # a chain rebound to itself: solid keeps [0.2, 0.4, 0.6] (not the grey
        # default) while blendMode samples the blur temp at its declaration
        # draw (83, recomputed above; the inline control is 8).
        body = REBOUND_TEXTURE.replace(
            "solid()", "solid(vec3(0.2, 0.4, 0.6))") + "render(o0)"
        graph = graph_of(body)
        solid = passes_for(graph, "solid")
        self.assertEqual(len(solid), 1)
        self.assertEqual(solid[0]["uniforms"]["color"], [0.2, 0.4, 0.6])
        blend = passes_for(graph, "blendMode")[0]
        self.assertEqual(blend["inputs"]["inputTex"], solid[0]["outputs"]["color"])
        noise = trace_producers(graph, blend["inputs"]["tex"])[-1]
        self.assertEqual(noise["effectKey"], "synth.noise")
        self.assertEqual(noise["uniforms"].get("seed"), rebind_seed())
        self.assertNotEqual(noise["uniforms"].get("seed"), inline_seed())


if __name__ == "__main__":
    unittest.main()
