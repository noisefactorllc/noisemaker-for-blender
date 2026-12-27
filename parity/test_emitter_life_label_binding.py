"""Labelled emitter state through life() and into pointsRender().

Program under test, on the shipped compiler:

    search synth, points, render
    seed 7
    noise().pointsEmit(_id: "emit").life().pointsRender().write(o0)
    render(o0)

The ``_id`` label must decide the emitter's own state naming
(``global_xyz_id_emit@render.pointsEmit``) at every binding it reaches -- the
emitter's init pass, life()'s baseColor/agent modifiers, and each
pointsRender() deposit -- while the unlabelled control keeps ``node_1``.
Trail and per-particle life state stay chain-scoped in both graphs.

Nothing here re-implements the compiler: every expectation is read from
:func:`compile_graph`.
"""

from __future__ import annotations

import os
import sys
import unittest

_REPO = os.path.dirname(os.path.dirname(os.path.abspath(__file__)))
_BLENDER_DIR = os.path.join(_REPO, "blender")
if _BLENDER_DIR not in sys.path:
    sys.path.insert(0, _BLENDER_DIR)

from noisemaker_blender.compiler import compile_graph  # noqa: E402

HEAD = "search synth, points, render\nseed 7\n"
LABEL_SCOPE = "id_emit@render.pointsEmit"
NODE_SCOPE = "node_1"

# Chain-scoped side state: owned by the chain, never by the labelled emitter.
TRAIL = "global_points_trail_chain_0"
LIFE_DATA = "global_life_data_chain_0"
LIFE_BASE_COLOR = "global_life_base_color_chain_0"
SIDE_STATE = (TRAIL, LIFE_DATA, LIFE_BASE_COLOR)


def source(points_emit_args):
    return (
        HEAD
        + "noise().pointsEmit(%s).life().pointsRender().write(o0)\n" % points_emit_args
        + "render(o0)"
    )


def graph(points_emit_args):
    return compile_graph(source(points_emit_args))


def passes_of(graph_result, func, prog):
    found = [
        p for p in graph_result["passes"]
        if p.get("func") == func and p.get("progName") == prog
    ]
    return found


def only(graph_result, func, prog):
    found = passes_of(graph_result, func, prog)
    if len(found) != 1:
        raise AssertionError("%s/%s: expected 1 pass, got %d" % (func, prog, len(found)))
    return found[0]


class EmitterLifeLabelTests(unittest.TestCase):
    """One emitter -> life() -> pointsRender() chain, labelled vs control."""

    CASES = (("labelled", '_id: "emit"', LABEL_SCOPE),
             ("control", "", NODE_SCOPE))

    def bindings(self, points_emit_args, scope):
        g = graph(points_emit_args)
        xyz = "global_xyz_" + scope
        vel = "global_vel_" + scope
        rgba = "global_rgba_" + scope
        size_param = "stateSize_" + scope

        init = only(g, "pointsEmit", "init")
        self.assertEqual(init["inputs"]["xyzTex"], xyz)
        self.assertEqual(init["inputs"]["velTex"], vel)
        self.assertEqual(init["inputs"]["rgbaTex"], rgba)
        self.assertEqual(init["outputs"]["outXYZ"], xyz)
        self.assertEqual(init["outputs"]["outVel"], vel)
        self.assertEqual(init["outputs"]["outRGBA"], rgba)
        self.assertEqual(init["scopedParams"]["stateSize"], size_param)

        # life() modifiers read and rewrite the emitter's own names.
        base_color = only(g, "life", "baseColor")
        self.assertEqual(base_color["inputs"]["xyzTex"], xyz)
        self.assertEqual(base_color["inputs"]["rgbaTex"], rgba)
        self.assertEqual(base_color["inputs"]["baseColorTex"], LIFE_BASE_COLOR)
        self.assertEqual(base_color["outputs"]["fragColor"], LIFE_BASE_COLOR)

        agent = only(g, "life", "agent")
        self.assertEqual(agent["inputs"]["xyzTex"], xyz)
        self.assertEqual(agent["inputs"]["velTex"], vel)
        self.assertEqual(agent["inputs"]["rgbaTex"], rgba)
        self.assertEqual(agent["inputs"]["dataTex"], LIFE_DATA)
        self.assertEqual(agent["inputs"]["baseColorTex"], LIFE_BASE_COLOR)
        self.assertEqual(agent["outputs"]["outXYZ"], xyz)
        self.assertEqual(agent["outputs"]["outVel"], vel)
        self.assertEqual(agent["outputs"]["outRGBA"], rgba)
        self.assertEqual(agent["outputs"]["outData"], LIFE_DATA)

        # Every draw step samples the same names; velocity is not a draw input.
        deposits = passes_of(g, "pointsRender", "deposit")
        self.assertEqual(len(deposits), 3)
        for deposit in deposits:
            self.assertEqual(deposit["inputs"]["xyzTex"], xyz)
            self.assertEqual(deposit["inputs"]["rgbaTex"], rgba)
            self.assertNotIn("velTex", deposit["inputs"])
            for value in deposit["inputs"].values():
                self.assertNotIn("global_vel_", str(value))

        # Composite/blit wiring is label-independent.
        blend = only(g, "pointsRender", "blend")
        self.assertEqual(blend["outputs"]["fragColor"], "node_3_out")
        blits = [p for p in g["passes"] if p.get("passType") == "blit"]
        self.assertEqual([b["inputs"]["src"] for b in blits], ["node_3_out"])
        self.assertEqual(g["renderSurface"], "o0")
        return g, xyz, vel, rgba, size_param

    def chain_side_state(self, g, xyz, vel, rgba, size_param):
        specs = g["textures"]

        # Side state exists under its chain-scoped key in both graphs.
        for name in SIDE_STATE:
            self.assertIn(name, specs)
            self.assertTrue(name.endswith("_chain_0"), name)
            self.assertNotIn("id_", name)
            self.assertNotIn("node_", name)

        # ...and is sized by the emitter's particle count.
        for name in (LIFE_DATA, LIFE_BASE_COLOR):
            self.assertEqual(specs[name]["width"]["param"], size_param, name)
            self.assertEqual(specs[name]["height"]["param"], size_param, name)

        self.assertEqual(specs[TRAIL]["width"], "100%")
        self.assertEqual(specs[TRAIL]["height"], "100%")
        self.assertEqual(specs[TRAIL]["format"], "rgba16f")
        self.assertEqual(specs[LIFE_DATA]["format"], "rgba16f")
        self.assertEqual(specs[LIFE_BASE_COLOR]["format"], "rgba8")

        # Trail is written and read through the chain, not through the label.
        trail_users = [
            p for p in g["passes"]
            if TRAIL in (p.get("inputs") or {}).values()
            or TRAIL in (p.get("outputs") or {}).values()
        ]
        self.assertEqual(len(trail_users), 6)
        for user in trail_users:
            self.assertEqual(user["func"], "pointsRender")

        # Emitter state is sized and formatted like the particle arrays.
        for name, fmt in ((xyz, "rgba32f"), (vel, "rgba32f"), (rgba, "rgba8")):
            self.assertIn(name, specs)
            self.assertEqual(specs[name]["format"], fmt, name)
            self.assertEqual(specs[name]["width"]["param"], size_param, name)
            self.assertEqual(specs[name]["height"]["param"], size_param, name)
            self.assertEqual(specs[name]["width"]["default"], 256, name)
            self.assertEqual(specs[name]["height"]["default"], 256, name)

    def test_labelled_emitter_binds_label_scope_through_life_and_draw(self):
        g, xyz, vel, rgba, size_param = self.bindings('_id: "emit"', LABEL_SCOPE)
        self.assertEqual(size_param, "stateSize_" + LABEL_SCOPE)
        self.chain_side_state(g, xyz, vel, rgba, size_param)

        # The label replaces the node scope; it does not add a second one.
        for slot in ("xyz", "vel", "rgba"):
            self.assertNotIn("global_%s_%s" % (slot, NODE_SCOPE), g["textures"])
            self.assertNotIn("global_%s_%s" % (slot, NODE_SCOPE),
                             str([p.get("inputs") for p in g["passes"]]))
        self.assertNotIn("stateSize_" + NODE_SCOPE,
                         str([p.get("scopedParams") for p in g["passes"]]))

    def test_unlabelled_control_keeps_node_scope(self):
        g, xyz, vel, rgba, size_param = self.bindings("", NODE_SCOPE)
        self.assertEqual(size_param, "stateSize_" + NODE_SCOPE)
        self.chain_side_state(g, xyz, vel, rgba, size_param)
        self.assertEqual([k for k in g["textures"] if "id_" in k], [])

    def test_label_changes_only_the_emitter_scope(self):
        labelled = graph('_id: "emit"')
        control = graph("")
        l_specs, c_specs = labelled["textures"], control["textures"]

        # Side state is identical apart from the size param it references.
        for name in SIDE_STATE:
            self.assertEqual(l_specs[name]["format"], c_specs[name]["format"], name)
        self.assertEqual(l_specs[TRAIL], c_specs[TRAIL])
        self.assertEqual(l_specs[LIFE_DATA]["width"]["param"],
                         "stateSize_" + LABEL_SCOPE)
        self.assertEqual(c_specs[LIFE_DATA]["width"]["param"],
                         "stateSize_" + NODE_SCOPE)

        # Emitter state differs only in scope suffix and size param.
        for slot in ("xyz", "vel", "rgba"):
            self.assertIn("global_%s_%s" % (slot, LABEL_SCOPE), l_specs)
            self.assertIn("global_%s_%s" % (slot, NODE_SCOPE), c_specs)
            self.assertNotIn("global_%s_%s" % (slot, NODE_SCOPE), l_specs)
            self.assertNotIn("global_%s_%s" % (slot, LABEL_SCOPE), c_specs)

        # Same pass shape, same program names, same composite target.
        self.assertEqual([p.get("progName") for p in labelled["passes"]],
                         [p.get("progName") for p in control["passes"]])
        self.assertEqual(len(labelled["passes"]), len(control["passes"]))
        self.assertEqual(labelled["renderSurface"], control["renderSurface"])

        # Every scoped name in the labelled graph uses the label, not node_1.
        scoped = [v for p in labelled["passes"]
                  for v in list((p.get("inputs") or {}).values())
                  + list((p.get("outputs") or {}).values())]
        for value in scoped:
            if str(value).startswith("global_xyz_") or str(value).startswith("global_vel_"):
                self.assertIn(LABEL_SCOPE, str(value))

        # Oracle stage order: emit init -> life -> deposit -> blend -> blit.
        # The label must not reorder or duplicate any of those stages.
        for g in (labelled, control):
            stages = [(p.get("func"), p.get("progName")) for p in g["passes"]]
            self.assertEqual(stages, [
                ("noise", "noise"),
                ("pointsEmit", "init"),
                ("pointsEmit", "passthrough"),
                ("life", "matrix"),
                ("life", "baseColor"),
                ("life", "agent"),
                ("life", "passthrough"),
                ("pointsRender", "diffuse"),
                ("pointsRender", "copy"),
                ("pointsRender", "deposit"),
                ("pointsRender", "deposit"),
                ("pointsRender", "deposit"),
                ("pointsRender", "blend"),
                ("blit", "blit"),
            ])


if __name__ == "__main__":
    unittest.main()
