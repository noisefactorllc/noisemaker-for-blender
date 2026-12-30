#!/usr/bin/env python3
"""Pass-condition evaluation: per-pass resolved uniforms and strict equality."""

import sys
import unittest
from pathlib import Path
from types import SimpleNamespace


sys.path.insert(0, str(Path(__file__).resolve().parents[1] / "blender"))

from noisemaker_blender import api, compiler  # noqa: E402
from noisemaker_blender.runtime import pipeline  # noqa: E402
from noisemaker_blender.runtime.graph_loader import Graph  # noqa: E402


class CaptureBackend:
    size = width = height = 64

    def __init__(self):
        self.executed = []
        self.frame_read = {}

    def setup(self, graph, defaults):
        self.frame_read[graph.render_surface] = "out"

    def frame_begin(self):
        pass

    def begin_phase(self, simulation):
        pass

    def execute(self, render_pass, graph, engine):
        self.executed.append((
            render_pass.get("id"),
            render_pass.get("program"),
            render_pass.get("conditions"),
        ))

    def swap_after_write(self, texture_id):
        pass

    def frame_persist(self):
        pass

    def read_surface(self, name):
        return None


def render_program(source):
    backend = CaptureBackend()
    graph = Graph(compiler.compile_graph(source))
    pipeline.render(backend, graph, time=0.25, frames=1)
    return backend.executed


def deposit_programs(executed):
    return [program for _, program, _ in executed if program and "deposit" in program]


class MultiInstanceConditionTests(unittest.TestCase):
    def test_each_points_render_uses_its_own_view_mode(self):
        executed = render_program(
            "search render, synth, mixer\n"
            "solid().pointsEmit().pointsRender(viewMode: ortho).write(o0)\n"
            "solid().pointsEmit().pointsRender(viewMode: perspective).write(o1)\n"
            "read(o0).blendMode(tex: read(o1)).write(o2)\n"
            "render(o2)\n"
        )

        deposits = deposit_programs(executed)
        self.assertEqual(2, len(deposits))
        self.assertTrue(deposits[0].endswith("deposit__VIEW_MODE_1"), deposits[0])
        self.assertTrue(deposits[1].endswith("deposit__VIEW_MODE_2"), deposits[1])


class AutomatedConditionTests(unittest.TestCase):
    def test_oscillator_view_mode_selects_the_first_variant(self):
        executed = render_program(
            "search render, synth\n"
            "solid().pointsEmit().pointsRender(viewMode: osc(min: 0, max: 0)).write(o0)\n"
            "render(o0)\n"
        )

        deposits = deposit_programs(executed)
        self.assertEqual(1, len(deposits), deposits)
        self.assertTrue(deposits[0].endswith("deposit__VIEW_MODE_0"), deposits[0])

    def test_zero_aperture_skips_every_billboard_deposit(self):
        executed = render_program(
            "search render, synth\n"
            "solid().pointsEmit().pointsBillboardRender("
            "viewMode: perspective, aperture: osc(min: 0, max: 0)).write(o0)\n"
            "render(o0)\n"
        )

        aperture_passes = [
            render_pass_id
            for render_pass_id, _, conditions in executed
            if conditions and any(c.get("uniform") == "aperture" for c in (conditions.get("skipIf") or []))
        ]
        self.assertEqual([], aperture_passes)


class SessionCaptureBackend:
    instances = []

    def __init__(self, shaders_root=None, *, width=64, height=64):
        self.width, self.height, self.size = width, height, width
        self.executed = []
        self.frame_read = {
            name: SimpleNamespace(texture_color=object(), width=width, height=height)
            for name in ("o0", "o1", "o2")
        }
        SessionCaptureBackend.instances.append(self)

    def setup(self, graph, defaults):
        pass

    def frame_begin(self):
        pass

    def execute(self, render_pass, graph, engine):
        self.executed.append((render_pass.get("id"), render_pass.get("program"),
                              render_pass.get("conditions")))

    def swap_after_write(self, texture_id):
        pass

    def frame_persist(self):
        pass

    def read_surface(self, name):
        return self.frame_read[name]

    def read_surface_float(self, name):
        return (name, self.width, self.height)

    def free(self):
        pass


def render_session_step(source):
    """Render one frame through the persistent session path (api.open_session)."""
    SessionCaptureBackend.instances.clear()
    program = api.Program.from_graph(source, compiler.compile_graph(source))
    session = api.open_session(program, width=64, height=64,
                               backend_factory=SessionCaptureBackend)
    try:
        session.evaluate(api.FrameRequest(frame=1))
    finally:
        session.close()
    return SessionCaptureBackend.instances[-1].executed


class SessionPathConditionTests(unittest.TestCase):
    def test_session_uses_each_points_render_own_view_mode(self):
        executed = render_session_step(
            "search render, synth, mixer\n"
            "solid().pointsEmit().pointsRender(viewMode: ortho).write(o0)\n"
            "solid().pointsEmit().pointsRender(viewMode: perspective).write(o1)\n"
            "read(o0).blendMode(tex: read(o1)).write(o2)\n"
            "render(o2)\n"
        )

        self.assertEqual(
            ["node_2_deposit__VIEW_MODE_1", "node_6_deposit__VIEW_MODE_2"],
            deposit_programs(executed),
        )

    def test_session_resolves_automated_view_mode_before_conditions(self):
        executed = render_session_step(
            "search render, synth\n"
            "solid().pointsEmit().pointsRender(viewMode: osc(min: 0, max: 0)).write(o0)\n"
            "render(o0)\n"
        )

        self.assertEqual(["node_2_deposit__VIEW_MODE_0"], deposit_programs(executed))

    def test_session_zero_aperture_skips_every_billboard_deposit(self):
        executed = render_session_step(
            "search render, synth\n"
            "solid().pointsEmit().pointsBillboardRender("
            "viewMode: perspective, aperture: osc(min: 0, max: 0)).write(o0)\n"
            "render(o0)\n"
        )

        self.assertEqual([], [
            render_pass_id for render_pass_id, _, conditions in executed
            if conditions and any(c.get("uniform") == "aperture"
                                  for c in (conditions.get("skipIf") or []))
        ])


class StrictEqualityTests(unittest.TestCase):
    def skip_if(self, equals, value):
        return pipeline.should_skip(
            {"conditions": {"skipIf": [{"uniform": "flag", "equals": equals}]}},
            {"flag": value},
        )

    def test_false_does_not_equal_zero(self):
        self.assertFalse(self.skip_if(0, False))
        self.assertFalse(self.skip_if(0, True))

    def test_true_does_not_equal_one(self):
        self.assertFalse(self.skip_if(1, True))
        self.assertFalse(self.skip_if(1, False))

    def test_numbers_still_compare_by_value(self):
        self.assertTrue(self.skip_if(0, 0))
        self.assertTrue(self.skip_if(0, 0.0))
        self.assertTrue(self.skip_if(1, 1))

    def test_pass_uniform_wins_over_the_global_lookup(self):
        render_pass = {
            "uniforms": {"viewMode": 1},
            "conditions": {"runIf": [{"uniform": "viewMode", "equals": 2}]},
        }
        self.assertTrue(pipeline.should_skip(render_pass, {"viewMode": 2}))
        self.assertFalse(pipeline.should_skip(
            {"uniforms": {"viewMode": 2},
             "conditions": {"runIf": [{"uniform": "viewMode", "equals": 2}]}},
            {"viewMode": 1},
        ))

    def test_absent_pass_uniform_falls_back_to_the_lookup(self):
        render_pass = {"uniforms": {}, "conditions": {"runIf": [{"uniform": "viewMode", "equals": 2}]}}
        self.assertFalse(pipeline.should_skip(render_pass, {"viewMode": 2}))
        self.assertTrue(pipeline.should_skip(render_pass, {"viewMode": 1}))

    def test_missing_uniform_does_not_match_null(self):
        render_pass = {"conditions": {"skipIf": [{"uniform": "flag", "equals": None}]}}
        self.assertFalse(pipeline.should_skip(render_pass, {}))
        self.assertTrue(pipeline.should_skip(render_pass, {"flag": None}))

    def test_null_pass_uniform_falls_back_to_the_lookup(self):
        render_pass = {
            "uniforms": {"flag": None},
            "conditions": {"skipIf": [{"uniform": "flag", "equals": 3}]},
        }
        self.assertTrue(pipeline.should_skip(render_pass, {"flag": 3}))
        self.assertFalse(pipeline.should_skip(render_pass, {"flag": None}))


class MalformedConditionTests(unittest.TestCase):
    """Hand-built effect data reaches `should_skip` unvalidated.

    The reference reads `pass.conditions` and iterates `conds.skipIf || []`,
    so a wrongly-typed container or a non-object entry can only ever match
    nothing. The port must stay inert there instead of aborting the frame —
    and must keep honoring the well-formed siblings in the same list.
    """

    def test_non_dict_conditions_container_is_inert(self):
        for conds in ("yes", [1], 0, 7, object()):
            with self.subTest(conditions=conds):
                self.assertFalse(pipeline.should_skip({"conditions": conds}, {}))

    def test_null_and_missing_condition_fields_are_inert(self):
        for conds in ({"skipIf": None}, {"runIf": None},
                      {"skipIf": None, "runIf": None}, {}):
            with self.subTest(conditions=conds):
                self.assertFalse(pipeline.should_skip({"conditions": conds}, {}))

    def test_non_list_condition_field_is_not_iterated_as_a_string(self):
        # A bare dict/string is not an array; iterating a string would visit
        # its characters, and a dict would yield keys.
        for field in ("skipIf", "runIf"):
            for bad in ({"uniform": "flag", "equals": 1}, "flag", 3):
                with self.subTest(field=field, value=bad):
                    self.assertFalse(
                        pipeline.should_skip({"conditions": {field: bad}}, {"flag": 1}))

    def test_non_object_condition_entries_are_skipped(self):
        for bad in (None, "flag", 1, ["uniform", "flag"]):
            with self.subTest(entry=bad):
                self.assertFalse(pipeline.should_skip(
                    {"conditions": {"skipIf": [bad]}}, {"flag": 1}))
                self.assertFalse(pipeline.should_skip(
                    {"conditions": {"runIf": [bad]}}, {"flag": 1}))

    def test_malformed_entry_does_not_mask_a_matching_sibling(self):
        self.assertTrue(pipeline.should_skip(
            {"conditions": {"skipIf": [None, {"uniform": "flag", "equals": 1}]}},
            {"flag": 1}))
        # runIf must still skip when its well-formed entry disagrees.
        self.assertTrue(pipeline.should_skip(
            {"conditions": {"runIf": [None, {"uniform": "flag", "equals": 2}]}},
            {"flag": 1}))

    def test_condition_without_a_uniform_key_matches_nothing(self):
        self.assertFalse(pipeline.should_skip(
            {"conditions": {"skipIf": [{"equals": None}]}}, {}))
        self.assertFalse(pipeline.should_skip(
            {"conditions": {"skipIf": [{"equals": None}]}}, {"flag": None}))

    def test_non_string_uniform_name_matches_nothing(self):
        # Unhashable names must not raise on the table lookup.
        for name in (["flag"], {"flag": 1}, 1, None):
            with self.subTest(uniform=name):
                self.assertFalse(pipeline.should_skip(
                    {"conditions": {"skipIf": [{"uniform": name, "equals": 1}]}},
                    {"flag": 1}))

    def test_nan_never_equals_itself(self):
        nan = float("nan")
        self.assertFalse(pipeline.should_skip(
            {"conditions": {"skipIf": [{"uniform": "f", "equals": nan}]}}, {"f": nan}))

    def test_explicit_skip_flags_win_over_absent_conditions(self):
        for flag in ("skip", "_skip"):
            with self.subTest(flag=flag):
                self.assertTrue(pipeline.should_skip({flag: True}, {}))
                self.assertFalse(pipeline.should_skip({flag: False}, {}))


if __name__ == "__main__":
    unittest.main()
