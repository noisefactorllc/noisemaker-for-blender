#!/usr/bin/env python3
"""A runtime zoom change reaches each stateful instance's own sizing uniform."""

import sys
import unittest
from pathlib import Path

ROOT = Path(__file__).resolve().parents[1]
sys.path.insert(0, str(ROOT / "blender"))

from noisemaker_blender.compiler import compile_graph, ops, registry  # noqa: E402
from noisemaker_blender.runtime.session import Program, RenderSession  # noqa: E402


class RecordingBackend:
    def __init__(self, shaders_root=None, *, width=256, height=256):
        self.uniforms = None

    def setup(self, graph, uniforms):
        self.uniforms = uniforms

    def compile(self, *args):
        pass

    def free(self):
        pass


SOURCE = ("search synth, mixer, filter, render\n"
          "reactionDiffusion(zoom: x4)"
          ".blendMode(blendTex: reactionDiffusion(zoom: x16)).write(o0)\n"
          "render(o0)")

VOLUME_SOURCE = ("search synth3d, filter3d, render\n"
                 "read3d(vol1, geo1).palette3d().renderLandscape3d().write(o0)\n"
                 "read3d(vol0, geo0).write3d(vol1, geo1)\n"
                 "heightmap3d(volumeSize: x16).write3d(vol0, geo0)\n"
                 "render(o0)")


class ScopedRuntimeParameterTests(unittest.TestCase):
    def test_a_runtime_zoom_change_resizes_only_the_target_instance(self):
        program = Program.from_graph(SOURCE, compile_graph(SOURCE))
        session = RenderSession(program, size=256, backend_factory=RecordingBackend)

        self.assertEqual(session.backend.uniforms["zoom_chain_0"], 4)
        self.assertEqual(session.backend.uniforms["zoom_chain_0_node_1"], 16)

        invalidation = session.set_parameter("synth.reactionDiffusion#1.zoom", 2)

        self.assertEqual(invalidation, "resource",
                         "a scoped sizing param must rebuild the resources")
        self.assertEqual(session.backend.uniforms["zoom_chain_0"], 4)
        self.assertEqual(session.backend.uniforms["zoom_chain_0_node_1"], 2)
        for p in session.graph.passes:
            if "zoom_chain_0_node_1" in (p.get("uniforms") or {}):
                self.assertEqual(p["uniforms"]["zoom_chain_0_node_1"], 2)

        session.set_parameter("synth.reactionDiffusion#0.zoom", 32)

        self.assertEqual(session.backend.uniforms["zoom_chain_0"], 32)
        self.assertEqual(session.backend.uniforms["zoom_chain_0_node_1"], 2)

    def test_a_consumer_volume_size_write_never_reaches_an_inheriting_pass(self):
        program = Program.from_graph(VOLUME_SOURCE, compile_graph(VOLUME_SOURCE))
        session = RenderSession(program, size=256, backend_factory=RecordingBackend)

        self.assertEqual(session.backend.uniforms["volumeSize_chain_2"], 16)

        invalidation = session.set_parameter("filter3d.palette3d#0.volumeSize", 64)

        self.assertEqual(invalidation, "resource")
        self.assertEqual(session.backend.uniforms["volumeSize_chain_2"], 16,
                         "a consumer's local volumeSize must not resize the source")
        for p in session.graph.passes:
            if p.get("func") == "palette3d":
                self.assertEqual(p["uniforms"]["volumeSize"], 16,
                                 "an inheriting consumer keeps the chain value")
                self.assertEqual(p["uniforms"]["volumeSize_chain_2"], 16)
            if p.get("func") == "heightmap3d":
                self.assertEqual(p["uniforms"]["volumeSize"], 16)
                self.assertEqual(p["uniforms"]["volumeSize_chain_2"], 16)

        invalidation = session.set_parameter("render.renderLandscape3d#0.volumeSize", 64)

        self.assertEqual(invalidation, "resource")
        for p in session.graph.passes:
            if p.get("func") == "renderLandscape3d":
                self.assertEqual(p["uniforms"]["volumeSize"], 16,
                                 "a consumer that samples the volume keeps the chain size")
        self.assertEqual(session.backend.uniforms["volumeSize_chain_2"], 16)

        invalidation = session.set_parameter("synth3d.heightmap3d#0.volumeSize", 32)

        self.assertEqual(invalidation, "resource")
        self.assertEqual(session.backend.uniforms["volumeSize_chain_2"], 32,
                         "the chain source's own write sizes the whole chain")

    def test_two_instances_of_one_effect_keep_independent_scoped_sizes(self):
        source = ('search user\n'
                  'simA(_id: "pond").simA(_id: "lake").write(o0)\nrender(o0)\n')
        element = {
            "starter": True,
            "textures": {
                "global_buf": {"width": {"param": "grid", "default": 64}, "height": 64, "format": "rgba16f"},
                "scratch": {"width": 64, "height": 64, "format": "rgba16f"},
            },
            "globals": {"grid": {"type": "int", "default": 64, "uniform": "grid"}},
            "shaders": {"main": {"glsl": "void main(){}"}},
            "passes": [
                {"name": "p0", "program": "main", "inputs": {"b": "global_buf"}, "outputs": {"fragColor": "scratch"}},
                {"name": "p1", "program": "main", "inputs": {"s": "scratch"}, "outputs": {"fragColor": "outputTex"}},
            ],
        }
        registry.load(force=True)
        ops.rebuild()
        try:
            ops.register_portable_effect(dict(element, name="simA", func="simA", namespace="user"))
            program = Program.from_graph(source, compile_graph(source))
            session = RenderSession(program, size=256, backend_factory=RecordingBackend)

            pond, lake = "id_pond@user.simA", "id_lake@user.simA"
            self.assertEqual(session.backend.uniforms["grid_" + pond], 64)
            self.assertEqual(session.backend.uniforms["grid_" + lake], 64)
            self.assertEqual(session.graph.textures["global_buf_" + pond]["width"]["param"], "grid_" + pond)
            self.assertEqual(session.graph.textures["global_buf_" + lake]["width"]["param"], "grid_" + lake)

            self.assertEqual(session.set_parameter("user.simA#1.grid", 32), "resource")
            self.assertEqual(session.backend.uniforms["grid_" + lake], 32)
            self.assertEqual(session.backend.uniforms["grid_" + pond], 64,
                             "resizing one instance must leave its sibling at its own size")
            self.assertEqual(session.backend.uniforms["grid"], 32)

            # The same key in the other direction resolves to the first
            # occurrence's own scoped uniform, not back onto the sibling.
            self.assertEqual(session.set_parameter("user.simA#0.grid", 16), "resource")
            self.assertEqual(session.backend.uniforms["grid_" + pond], 16)
            self.assertEqual(session.backend.uniforms["grid_" + lake], 32,
                             "a second scoped write must not follow the sibling")
            scoped_passes = [p for p in session.graph.passes if p.get("scopedParams")]
            self.assertEqual([[p["stepIndex"], p["scopedParams"]["grid"],
                               p["uniforms"][p["scopedParams"]["grid"]]] for p in scoped_passes],
                             [[0, "grid_id_pond@user.simA", 16],
                              [0, "grid_id_pond@user.simA", 16],
                              [1, "grid_id_lake@user.simA", 32],
                              [1, "grid_id_lake@user.simA", 32]])

            # Occurrences are the ones the graph actually contains; one past
            # the last instance is not a scoped-parameter target.
            with self.assertRaises(KeyError):
                session.set_parameter("user.simA#2.grid", 8)
            self.assertEqual(session.backend.uniforms["grid_" + pond], 16)
            self.assertEqual(session.backend.uniforms["grid_" + lake], 32)
        finally:
            registry.load(force=True)
            ops.rebuild()


    def test_a_rejected_write_leaves_the_graph_and_parameter_state_untouched(self):
        # set_parameter validates before it mutates: a KeyError for an unknown
        # uniform and a TypeError for a wrong-typed value must not resize the
        # chain, drop the scoped broadcast, or record a phantom parameter that a
        # later replay would try to re-apply.
        program = Program.from_graph(VOLUME_SOURCE, compile_graph(VOLUME_SOURCE))
        session = RenderSession(program, size=256, backend_factory=RecordingBackend)

        with self.assertRaises(KeyError):
            session.set_parameter("synth3d.heightmap3d#0.volumeSizeTypo", 32)
        # volumeSize is an enum global (16/32/64): validation rejects an
        # out-of-domain value with ValueError before either mutation below.
        with self.assertRaises(ValueError):
            session.set_parameter("synth3d.heightmap3d#0.volumeSize", "big")
        with self.assertRaises(KeyError):
            session.set_parameter("noSuchEffect#0.volumeSize", 32)

        self.assertEqual(session._parameters, {},
                         "a rejected write must not be recorded for replay")
        self.assertEqual(session.backend.uniforms["volumeSize_chain_2"], 16)
        for p in session.graph.passes:
            for key, value in (p.get("uniforms") or {}).items():
                if key.startswith("volumeSize"):
                    self.assertEqual(value, 16, "%s on %s" % (key, p.get("func")))


if __name__ == "__main__":
    unittest.main()
