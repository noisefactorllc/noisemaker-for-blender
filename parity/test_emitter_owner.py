#!/usr/bin/env python3
"""Labelled particle owner resolution through a life modifier.

A ``_id:`` on ``pointsEmit`` renames the particle state textures. Every pass
that touches those state textures downstream (the ``points.life`` modifier and
the ``pointsRender`` draw) must bind the names the emitter actually wrote --
not a stale chain-scoped key -- and the final blit must consume the draw.
"""

import sys
import unittest
from pathlib import Path

sys.path.insert(0, str(Path(__file__).resolve().parents[1] / "blender"))

from noisemaker_blender.compiler import (  # noqa: E402
    compile as compile_program,
    compile_graph,
)

HEAD = "search synth, points, render\nseed 7\n"


def chain(points_emit):
    return (
        HEAD
        + "noise().pointsEmit(%s).life().pointsRender().write(o0)\n" % points_emit
        + "render(o0)"
    )


def pair(emit_a, emit_b):
    """Two labelled emitter chains in one graph, written to o0 and o1."""
    return (
        HEAD
        + "noise().pointsEmit(%s).life().pointsRender().write(o0)\n" % emit_a
        + "noise().pointsEmit(%s).life().pointsRender().write(o1)\n" % emit_b
        + "render(o0)"
    )


def passes(source):
    return compile_graph(source)["passes"]


def only(graph_passes, func, prog=None):
    found = [
        p for p in graph_passes
        if p.get("func") == func and (prog is None or p.get("progName") == prog)
    ]
    assert found, "no %s pass in %r" % (func, graph_passes)
    return found


class LabelledParticleOwnerTests(unittest.TestCase):
    """The emitter's real state texture names must reach the modifier and draw."""

    def resolve(self, points_emit):
        graph_passes = passes(chain(points_emit))
        init = only(graph_passes, "pointsEmit", "init")[0]
        life = only(graph_passes, "life", "agent")[0]
        deposits = only(graph_passes, "pointsRender", "deposit")
        blend = only(graph_passes, "pointsRender", "blend")[0]
        blit = [p for p in graph_passes if p.get("passType") == "blit"]
        self.assertEqual(len(blit), 1)
        return init, life, deposits, blend, blit[0]

    def assert_binds_owner(self, points_emit, xyz, vel, rgba):
        init, life, deposits, blend, blit = self.resolve(points_emit)
        # The emitter's own outputs are the names it wrote.
        self.assertEqual(init["outputs"]["outXYZ"], xyz)
        self.assertEqual(init["outputs"]["outVel"], vel)
        self.assertEqual(init["outputs"]["outRGBA"], rgba)
        self.assertEqual(init["inputs"]["xyzTex"], xyz)
        self.assertEqual(init["inputs"]["velTex"], vel)
        # The life modifier reads exactly those names, and writes them back.
        self.assertEqual(life["inputs"]["xyzTex"], xyz)
        self.assertEqual(life["inputs"]["velTex"], vel)
        self.assertEqual(life["inputs"]["rgbaTex"], rgba)
        self.assertEqual(life["outputs"]["outXYZ"], xyz)
        self.assertEqual(life["outputs"]["outVel"], vel)
        # The downstream draw samples the same names.
        self.assertTrue(deposits)
        for deposit in deposits:
            self.assertEqual(deposit["inputs"]["xyzTex"], xyz)
            self.assertEqual(deposit["inputs"]["rgbaTex"], rgba)
        # And the draw result reaches the rendered surface.
        self.assertEqual(blend["outputs"]["fragColor"], "node_3_out")
        self.assertEqual(blit["inputs"]["src"], "node_3_out")

        self.assertEqual(blit["outputs"]["color"], "global_o0")
        self.assertEqual(compile_graph(chain(points_emit))["renderSurface"], "o0")
        return init

    def test_labelled_emitter_owns_the_state_the_modifier_reads(self):
        init = self.assert_binds_owner(
            '_id: "emit"',
            "global_xyz_id_emit@render.pointsEmit",
            "global_vel_id_emit@render.pointsEmit",
            "global_rgba_id_emit@render.pointsEmit",
        )
        self.assertEqual(init["scopedParams"]["stateSize"],
                         "stateSize_id_emit@render.pointsEmit")

    def test_unlabelled_emitter_keeps_its_node_scoped_state(self):
        init = self.assert_binds_owner(
            "",
            "global_xyz_node_1",
            "global_vel_node_1",
            "global_rgba_node_1",
        )
        self.assertEqual(init["scopedParams"]["stateSize"], "stateSize_node_1")

    def test_a_different_id_owns_different_state(self):
        init = self.assert_binds_owner(
            '_id: "other"',
            "global_xyz_id_other@render.pointsEmit",
            "global_vel_id_other@render.pointsEmit",
            "global_rgba_id_other@render.pointsEmit",
        )
        labelled = self.resolve('_id: "emit"')[0]
        for slot in ("outXYZ", "outVel", "outRGBA"):
            self.assertNotEqual(init["outputs"][slot], labelled["outputs"][slot])
        self.assertNotIn("id_emit", str(init["outputs"]))
        self.assertNotIn("id_emit", str(init["inputs"]))

    def test_two_labelled_chains_keep_their_state_apart(self):
        labels = ("a", "b")
        graph = compile_graph(pair('_id: "a"', '_id: "b"'))
        graph_passes = graph["passes"]

        # One blit per write target, and render(o0) picks the first chain.
        blit = [p for p in graph_passes if p.get("passType") == "blit"]
        self.assertEqual([b["outputs"]["color"] for b in blit],
                         ["global_o0", "global_o1"])
        self.assertEqual(blit[0]["inputs"]["src"], "node_3_out")
        self.assertEqual(blit[1]["inputs"]["src"], "node_8_out")
        self.assertEqual(graph["renderSurface"], "o0")

        # Each chain's lifetimes bind exactly one label's emitter state.
        chains = {}
        for chain_id, node in enumerate((1, 6)):
            inits = [p for p in graph_passes
                     if p.get("func") == "pointsEmit" and p.get("progName") == "init"
                     and p.get("nodeId") == "node_%d" % node]
            self.assertEqual(len(inits), 1)
            init = inits[0]
            agent = only(graph_passes, "life", "agent")[chain_id]
            deposits = [p for p in graph_passes
                        if p.get("func") == "pointsRender"
                        and p.get("progName") == "deposit"
                        and p.get("nodeId") == "node_%d" % (node + 2)]
            blend = [p for p in graph_passes
                     if p.get("func") == "pointsRender"
                     and p.get("progName") == "blend"
                     and p.get("nodeId") == "node_%d" % (node + 2)][0]
            self.assertTrue(deposits)
            chains[chain_id] = (init, agent, deposits, blend)

        for chain_id, label in enumerate(labels):
            init, agent, deposits, blend = chains[chain_id]
            scope = "id_" + label + "@render.pointsEmit"
            xyz, vel, rgba = ("global_xyz_" + scope,
                              "global_vel_" + scope,
                              "global_rgba_" + scope)

            self.assertEqual(init["outputs"]["outXYZ"], xyz)
            self.assertEqual(init["outputs"]["outVel"], vel)
            self.assertEqual(init["outputs"]["outRGBA"], rgba)
            self.assertEqual(init["scopedParams"]["stateSize"],
                             "stateSize_" + scope)

            self.assertEqual(agent["inputs"]["xyzTex"], xyz)
            self.assertEqual(agent["inputs"]["velTex"], vel)
            self.assertEqual(agent["inputs"]["rgbaTex"], rgba)
            self.assertEqual(agent["outputs"]["outXYZ"], xyz)
            self.assertEqual(agent["outputs"]["outVel"], vel)
            self.assertEqual(agent["outputs"]["outRGBA"], rgba)

            for deposit in deposits:
                self.assertEqual(deposit["inputs"]["xyzTex"], xyz)
                self.assertEqual(deposit["inputs"]["rgbaTex"], rgba)

            self.assertEqual(blend["outputs"]["fragColor"],
                             "node_%d_out" % (chain_id * 5 + 3))

        # Nothing from one label leaks into the other chain's passes.
        for chain_id, other in ((0, "id_b"), (1, "id_a")):
            init, agent, deposits, blend = chains[chain_id]
            for p in [init, agent, blend] + deposits:
                blob = str(p.get("inputs")) + str(p.get("outputs")) + str(
                    p.get("scopedParams"))
                self.assertNotIn(other, blob)

        # Chain-scoped side data stays distinct even though labels differ.
        self.assertNotEqual(chains[0][1]["outputs"]["outData"],
                            chains[1][1]["outputs"]["outData"])

    def test_only_the_emitter_label_renames_particle_state(self):
        # Labelling the life modifier or the draw must leave the emitter's
        # node-scoped state names untouched, and a draw label must scope only
        # the trail buffer it owns -- never the state the deposit samples.
        for life_args, draw_args in (('_id: "life"', ""),
                                     ("", '_id: "draw"'),
                                     ('_id: "life"', '_id: "draw"')):
            with self.subTest(life=life_args or "-", draw=draw_args or "-"):
                control_passes = self.resolve("")
                control = control_passes[0]
                graph_passes = compile_graph(
                    HEAD
                    + "noise().pointsEmit().life(%s).pointsRender(%s).write(o0)\n"
                    % (life_args, draw_args)
                    + "render(o0)"
                )["passes"]
                labelled_init = only(graph_passes, "pointsEmit", "init")[0]
                agent = only(graph_passes, "life", "agent")[0]
                deposits = only(graph_passes, "pointsRender", "deposit")
                blend = only(graph_passes, "pointsRender", "blend")[0]
                for slot in ("outXYZ", "outVel", "outRGBA"):
                    self.assertEqual(labelled_init["outputs"][slot],
                                     control["outputs"][slot])
                self.assertEqual(agent["inputs"]["xyzTex"],
                                 control["outputs"]["outXYZ"])
                self.assertEqual(agent["outputs"]["outXYZ"],
                                 control["outputs"]["outXYZ"])
                for deposit in deposits:
                    self.assertEqual(deposit["inputs"]["xyzTex"],
                                     control["outputs"]["outXYZ"])
                    self.assertEqual(deposit["inputs"]["rgbaTex"],
                                     control["outputs"]["outRGBA"])
                self.assertNotIn("id_life", str(
                    [agent["inputs"][k] for k in ("xyzTex", "velTex", "rgbaTex")]))
                # The life label still scopes the modifier's own side data.
                if life_args:
                    self.assertIn("id_life@points.life", agent["inputs"]["dataTex"])
                else:
                    self.assertIn("chain_0", agent["inputs"]["dataTex"])
                self.assertEqual(blend["outputs"]["fragColor"], "node_3_out")
                # The draw's own label scopes the trail buffer, or the chain's
                # default scope when the draw is unlabelled.
                trail = "global_points_trail_"
                expected_trail = (trail + "id_draw@render.pointsRender"
                                  if draw_args else trail + "chain_0")
                self.assertEqual(blend["inputs"]["trailTex"], expected_trail)
                for deposit in deposits:
                    self.assertEqual(deposit["outputs"]["fragColor"],
                                     expected_trail)

    def test_duplicate_emitter_label_falls_back_to_node_scope(self):
        # The second element reusing an _id is rejected (S010) and keeps its
        # own node-scoped state instead of silently sharing the first's.
        source = (
            HEAD
            + 'noise().pointsEmit(_id: "emit").life().pointsRender().write(o0)\n'
            + 'noise().pointsEmit(_id: "emit").life().pointsRender().write(o1)\n'
            + "render(o0)"
        )
        # The program (not the expanded graph) carries the diagnostic.
        self.assertIn("S010", [d.get("code")
                               for d in compile_program(source).get("diagnostics", [])])
        graph = compile_graph(source)
        inits = only(graph["passes"], "pointsEmit", "init")
        self.assertEqual(
            [p["outputs"]["outXYZ"] for p in inits],
            ["global_xyz_id_emit@render.pointsEmit", "global_xyz_node_6"],
        )
        agents = only(graph["passes"], "life", "agent")
        self.assertEqual([a["inputs"]["xyzTex"] for a in agents],
                         [p["outputs"]["outXYZ"] for p in inits])

    def test_no_pass_falls_back_to_a_stale_chain_key(self):
        for points_emit, scope in (
            ('_id: "emit"', "id_emit@render.pointsEmit"),
            ("", "node_1"),
            ('_id: "other"', "id_other@render.pointsEmit"),
        ):
            with self.subTest(points_emit=points_emit or "unlabelled"):
                graph_passes = passes(chain(points_emit))
                expected = {"global_xyz_" + scope,
                            "global_vel_" + scope,
                            "global_rgba_" + scope}
                bound = {
                    p["inputs"][slot]
                    for p in graph_passes
                    if p.get("func") in ("pointsEmit", "life", "pointsRender")
                    for slot in ("xyzTex", "velTex", "rgbaTex")
                    if slot in p.get("inputs", {})
                }
                self.assertEqual(bound - expected, set())
                for p in graph_passes:
                    for value in p.get("outputs", {}).values():
                        if value.startswith(("global_xyz", "global_vel", "global_rgba")):
                            self.assertIn(value, expected)


class InheritedSeedStreamTests(unittest.TestCase):
    """Labelling the emitter must not disturb the inherited seed stream.

    ``noise()`` carries no explicit seed, so the chain draws its values from
    ``seed 7``: 8 for the noise synth, 39 for the labelled emitter and 93 for
    the unlabelled one, then 210 for the life matrix either way. Only the
    emitter draw differs between the labelled chain and its control.
    """

    NOISE_SEED = 8
    LABELLED_EMITTER_SEED = 39
    UNLABELLED_EMITTER_SEED = 93
    LIFE_MATRIX_SEED = 210

    def steps(self, points_emit):
        """Validated plan steps, keyed by op, for one emitter chain."""
        program = compile_program(chain(points_emit))
        self.assertEqual(program["seed"], 7)
        return {step["op"]: step for step in program["plans"][0]["chain"]}

    def uniforms(self, points_emit, func, prog):
        """The uniform bag of the pass that actually owns ``func``/``prog``."""
        return only(passes(chain(points_emit)), func, prog)[0]["uniforms"]

    def assert_seed_stream(self, points_emit, emitter_seed):
        steps = self.steps(points_emit)

        # Nothing in the chain authors a seed: the program seed is inherited.
        noise_step = steps["synth.noise"]
        emitter_step = steps["render.pointsEmit"]
        life_step = steps["points.life"]
        self.assertEqual(noise_step["inheritedSeeds"], {"seed": True})
        self.assertEqual(emitter_step["inheritedSeeds"], {"seed": True})
        self.assertEqual(life_step["inheritedSeeds"], {"matrixSeed": True})

        # The validated plan already carries the drawn values.
        self.assertEqual(noise_step["args"]["seed"], self.NOISE_SEED)
        self.assertEqual(emitter_step["args"]["seed"], emitter_seed)
        self.assertEqual(life_step["args"]["matrixSeed"], self.LIFE_MATRIX_SEED)

        # The expanded pass folds those same draws into its uniform bag, and
        # the life modifier inherits the emitter's seed rather than re-drawing.
        self.assertEqual(
            self.uniforms(points_emit, "noise", "noise")["seed"],
            self.NOISE_SEED,
        )
        self.assertEqual(
            self.uniforms(points_emit, "pointsEmit", "init")["seed"],
            emitter_seed,
        )
        matrix = self.uniforms(points_emit, "life", "matrix")
        self.assertEqual(matrix["seed"], emitter_seed)
        self.assertEqual(matrix["matrixSeed"], self.LIFE_MATRIX_SEED)
        return emitter_seed

    def test_labelled_emitter_keeps_the_inherited_seed_stream(self):
        measured = self.assert_seed_stream(
            '_id: "emit"', self.LABELLED_EMITTER_SEED)
        self.assertEqual(measured, self.LABELLED_EMITTER_SEED)

    def test_unlabelled_control_keeps_the_inherited_seed_stream(self):
        measured = self.assert_seed_stream("", self.UNLABELLED_EMITTER_SEED)
        self.assertEqual(measured, self.UNLABELLED_EMITTER_SEED)

    def test_the_label_moves_only_the_emitter_draw(self):
        labelled = self.steps('_id: "emit"')
        control = self.steps("")
        self.assertEqual(labelled["synth.noise"]["args"]["seed"],
                         control["synth.noise"]["args"]["seed"])
        self.assertEqual(labelled["points.life"]["args"]["matrixSeed"],
                         control["points.life"]["args"]["matrixSeed"])
        self.assertNotEqual(labelled["render.pointsEmit"]["args"]["seed"],
                            control["render.pointsEmit"]["args"]["seed"])

    def test_the_program_seed_drives_the_whole_stream(self):
        # The chain authors no seed and noise() carries no explicit seed, so
        # nothing in the stream is a fixed constant: moving the program seed
        # moves every draw in the same order.
        moved = compile_program(chain("").replace("seed 7", "seed 8"))
        self.assertEqual(moved["seed"], 8)
        steps = moved["plans"][0]["chain"]
        self.assertEqual(
            steps[1]["inheritedSeeds"], {"seed": True})
        self.assertNotEqual(steps[0]["args"]["seed"], self.NOISE_SEED)
        self.assertNotEqual(steps[1]["args"]["seed"], self.UNLABELLED_EMITTER_SEED)
        self.assertNotEqual(
            steps[2]["args"]["matrixSeed"], self.LIFE_MATRIX_SEED)


if __name__ == "__main__":
    unittest.main()
