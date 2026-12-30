#!/usr/bin/env python3
"""Engine-free regression for cross-frame surface persistence (sync of
upstream noisemaker ba20f72..1da06b8: 5a8e8f67, fa0e6b35, 8aa4cf64).

Reference `Pipeline.swapBuffers` now persists the frame's final read/write
bindings — instead of swapping — for three kinds of global surfaces: state
surfaces (already ported), graph FEEDBACK surfaces (a pass reads the surface
before any pass writes it, and a later pass writes it: the writer consumes the
previous frame's contents), and surfaces whose global texture spec sets
`persistent: true`. A surface first WRITTEN then read is frame-local scratch
(lenia's clear/deposit density target) and must keep the end-of-frame swap, or
the additive deposit accumulates unbounded.

The classification lives in the GPU-free `feedback_surface_plan`; the backend
consumes it in `frame_persist`. Red-before holds against base 70ff898: no
feedback or persistent classification existed and every non-state surface
swapped.
"""

import sys
import unittest
from pathlib import Path

sys.path.insert(0, str(Path(__file__).resolve().parents[1] / "blender"))

from noisemaker_blender.runtime import pipeline
from noisemaker_blender.runtime.pipeline import feedback_surface_plan  # noqa: E402


class _Graph:
    def __init__(self, passes, textures=None):
        self.passes = passes
        self.textures = textures or {}


def _pass(inputs=None, outputs=None, storage=None):
    p = {}
    if inputs is not None:
        p["inputs"] = inputs
    if outputs is not None:
        p["outputs"] = outputs
    if storage is not None:
        p["storageTextures"] = storage
    return p


class FeedbackSurfacePlanTests(unittest.TestCase):
    def test_read_before_write_and_written_is_feedback(self):
        # Classic feedback: pass 1 reads the previous frame's contents, pass 2
        # writes the next frame's. End-of-frame must persist, not swap.
        graph = _Graph([
            _pass(inputs={"src": "global_o1"}),
            _pass(outputs={"color": "global_o1"}),
        ])
        feedback, persistent = feedback_surface_plan(graph)
        self.assertEqual(feedback, {"o1"})
        self.assertEqual(persistent, set())

    def test_written_then_read_is_frame_local_scratch_not_feedback(self):
        # Lenia's clear+deposit: the density target's first touch is a write
        # (clear) and the deposit then reads it. It must keep the swap.
        graph = _Graph([
            _pass(outputs={"color": "global_o1"}),
            _pass(inputs={"density": "global_o1"},
                  outputs={"color": "global_o1"}),
        ])
        feedback, _ = feedback_surface_plan(graph)
        self.assertEqual(feedback, set())

    def test_read_only_surface_is_neither_feedback_nor_persistent(self):
        graph = _Graph([
            _pass(inputs={"src": "global_o1"}, outputs={"color": "global_o0"}),
        ])
        feedback, persistent = feedback_surface_plan(graph)
        self.assertEqual(feedback, set())
        self.assertEqual(persistent, set())

    def test_explicit_persistent_texture_spec_is_collected(self):
        graph = _Graph(
            [_pass(outputs={"color": "global_o1"})],
            textures={"global_o1": {"width": "screen", "persistent": True}})
        feedback, persistent = feedback_surface_plan(graph)
        self.assertEqual(feedback, set())
        self.assertEqual(persistent, {"o1"})

    def test_non_boolean_persistent_values_are_not_collected(self):
        graph = _Graph(
            [_pass(outputs={"color": "global_o1"})],
            textures={"global_o1": {"persistent": "true"}})
        _, persistent = feedback_surface_plan(graph)
        self.assertEqual(persistent, set())

    def test_storage_texture_write_counts_when_outputs_are_absent(self):
        # WebGL2's compute fallback writes through storageTextures only when
        # the pass has no explicit outputs (reference parity).
        graph = _Graph([
            _pass(inputs={"src": "global_o1"}),
            _pass(storage={"out": "global_o1"}),
        ])
        feedback, _ = feedback_surface_plan(graph)
        self.assertEqual(feedback, {"o1"})

    def test_outputs_win_over_storage_textures(self):
        graph = _Graph([
            _pass(inputs={"src": "global_o1"}),
            _pass(outputs={"color": "global_o2"},
                  storage={"out": "global_o1"}),
        ])
        feedback, _ = feedback_surface_plan(graph)
        self.assertEqual(feedback, set())

    def test_non_global_and_mesh_texture_ids_are_ignored(self):
        graph = _Graph([
            _pass(inputs={"src": "o1"},
                  outputs={"color": "global_mesh0_positions"}),
            _pass(inputs={"positions": "global_mesh0_positions_chain_0"},
                  outputs={"color": "global_o1"}),
        ])
        feedback, _ = feedback_surface_plan(graph)
        self.assertEqual(feedback, set())

    def test_empty_and_missing_pass_fields_are_tolerated(self):
        graph = _Graph([{}, _pass(outputs={"color": "global_o0"})])
        feedback, persistent = feedback_surface_plan(graph)
        self.assertEqual(feedback, set())
        self.assertEqual(persistent, set())
        self.assertEqual(feedback_surface_plan(_Graph([])), (set(), set()))

    def test_any_number_of_reads_before_the_first_write_marks_feedback(self):
        # The predicate is "read at least once before the first write", so a
        # surface sampled by several passes, or sampled and written by the same
        # blended pass, is still graph feedback.
        graph = _Graph([
            _pass(inputs={"a": "global_o1"}),
            _pass(inputs={"b": "global_o1"}),
            _pass(outputs={"color": "global_o1"}),
        ])
        self.assertEqual(feedback_surface_plan(graph), ({"o1"}, set()))

        blended = _Graph([_pass(inputs={"prev": "global_o1", "src": "global_o0"},
                               outputs={"color": "global_o1"})])
        self.assertEqual(feedback_surface_plan(blended), ({"o1"}, set()))

    def test_bare_global_prefix_and_mesh_identity_suffix_are_ignored(self):
        # `global_` alone names no surface; mesh-linked textures stay ignored
        # even when their id-derived suffix would otherwise look like a name.
        graph = _Graph([
            _pass(inputs={"a": "global_"}, outputs={"color": "global_"}),
            _pass(inputs={"pos": "global_mesh1_normals_id_hero"},
                  outputs={"color": "global_mesh0_uvs_chain_0"}),
        ])
        feedback, persistent = feedback_surface_plan(graph)
        self.assertEqual(feedback, set())
        self.assertEqual(persistent, set())

    def test_persistent_flag_requires_the_boolean_true(self):
        # Truthy-but-not-True flags (1, non-empty strings, None) do not mark a
        # surface persistent; only an explicit JSON `true` does.
        graph = _Graph([_pass(outputs={"color": "global_o1"})], textures={
            "global_o1": {"persistent": 1},
            "global_o2": {"persistent": None},
            "global_o3": {"persistent": True},
        })
        _, persistent = feedback_surface_plan(graph)
        self.assertEqual(persistent, {"o3"})


class SimulationTests(unittest.TestCase):
    def test_grid_wrap_pause_and_jump(self):
        clock = pipeline.SimulationClock()
        self.assertEqual(clock.advance(599 / 600)[0], [(599 / 600, 0)])
        self.assertEqual(clock.advance(599 / 600), ([], 0))
        steps, delta = clock.advance(1 / 600)
        self.assertEqual(steps, [(0, 1), (1 / 600, 2)])
        self.assertAlmostEqual(delta, 2 / 600)
        self.assertEqual(clock.advance(0.5), ([(0.5, 0)], 0))
        self.assertEqual(clock.advance(0.5 - 1e-10), ([], 0))

    def test_read_before_write_includes_upstream_dependencies_only(self):
        graph = _Graph([
            _pass(outputs={"out": "source"}),
            _pass(outputs={"out": "unrelated"}),
            _pass(inputs={"state": "global_state", "src": "source"}, outputs={"out": "cache"}),
            _pass(inputs={"src": "cache"}, outputs={"out": "global_state"}),
            _pass(inputs={"src": "global_state"}, outputs={"out": "global_o0"}),
        ])
        self.assertEqual(pipeline.simulation_passes(graph, 64, 64, {}), {0, 2, 3})
        graph.textures["source"] = {"mipmaps": True}
        with self.assertRaisesRegex(ValueError, "mipmapped"):
            pipeline.simulation_passes(graph, 64, 64, {})

    def test_viewport_and_partial_writes(self):
        writer = dict(_pass(outputs={"out": "atlas"}), viewport={"width": 16, "height": 256})
        graph = _Graph([writer], {"atlas": {"width": 16, "height": 256}})
        self.assertEqual(pipeline.simulation_passes(graph, 64, 64, {}), set())
        writer["viewport"]["width"] = 8
        self.assertEqual(pipeline.simulation_passes(graph, 64, 64, {}), {0})
        writer["clear"] = True
        self.assertEqual(pipeline.simulation_passes(graph, 64, 64, {}), set())
        writer["blend"] = "add"
        self.assertEqual(pipeline.simulation_passes(graph, 64, 64, {}), {0})

    def test_paused_render_runs_only_draw_and_catchup_replays_each_step(self):
        from unittest.mock import Mock
        graph = _Graph([
            _pass(inputs={"src": "global_state"}, outputs={"out": "global_state"}),
            _pass(inputs={"src": "global_state"}, outputs={"out": "global_o0"}),
        ])
        graph.render_surface = "o0"
        calls = []
        backend = Mock(size=64, width=64, height=64, max_texture_size=None)
        backend.execute.side_effect = lambda p, g, e: calls.append(
            (p["outputs"]["out"], e["frame"], e["time"], e["deltaTime"]))
        stepper = pipeline.FrameStepper(backend, graph, time=0, frames=3)
        stepper.step()
        stepper.step()
        stepper.timestep = 1 / 600
        stepper.step()
        self.assertEqual(calls, [
            ("global_state", 0, 0, 1 / 600), ("global_o0", 0, 0, 0),
            ("global_o0", 1, 0, 0), ("global_state", 1, 1 / 600, 1 / 600),
            ("global_state", 2, 2 / 600, 1 / 600), ("global_o0", 2, 2 / 600, 2 / 600),
        ])


class MalformedGraphToleranceTests(unittest.TestCase):
    """`feedback_surface_plan` consumes graph data unvalidated.

    A pass or binding that is not the compiled shape carries no surface ids,
    so it must contribute nothing instead of aborting the whole frame. These
    mirror the reference's optional-chained reads of `pass.inputs` /
    `pass.outputs` only when they are objects.
    """

    def test_non_dict_pass_entries_are_skipped(self):
        for bad in (None, [], "pass", 7):
            with self.subTest(entry=bad):
                self.assertEqual(
                    feedback_surface_plan(_Graph([bad])), (set(), set()))
        self.assertEqual(feedback_surface_plan(_Graph(None)), (set(), set()))

    def test_non_dict_bindings_carry_no_surfaces(self):
        for bad in ([], ["global_o1"], "global_o1", 5):
            with self.subTest(bindings=bad):
                self.assertEqual(
                    feedback_surface_plan(_Graph([{"inputs": bad}])),
                    (set(), set()))
                self.assertEqual(
                    feedback_surface_plan(_Graph([{"outputs": bad}])),
                    (set(), set()))
                self.assertEqual(
                    feedback_surface_plan(_Graph([{"storageTextures": bad}])),
                    (set(), set()))

    def test_malformed_pass_does_not_mask_a_later_real_feedback_pair(self):
        graph = _Graph([
            None,
            {"inputs": ["global_o1"]},
            _pass(inputs={"src": "global_o1"}),
            _pass(outputs={"color": "global_o1"}),
        ])
        self.assertEqual(feedback_surface_plan(graph), ({"o1"}, set()))

    def test_non_dict_texture_specs_are_not_persistent(self):
        graph = _Graph([_pass(outputs={"color": "global_o1"})], textures={
            "global_o1": [1, 2],
            "global_o2": "persistent",
            "global_o3": {"persistent": True},
        })
        self.assertEqual(feedback_surface_plan(graph)[1], {"o3"})

    def test_non_string_texture_ids_are_ignored(self):
        graph = _Graph([_pass(outputs={"color": 7})],
                       textures={None: {"persistent": True}})
        self.assertEqual(feedback_surface_plan(graph), (set(), set()))


class SimulationClockBoundaryTests(unittest.TestCase):
    def test_non_finite_time_is_a_no_op_without_disturbing_the_grid(self):
        clock = pipeline.SimulationClock()
        self.assertEqual(clock.advance(float("nan")), ([], 0.0))
        self.assertEqual(clock.advance(float("inf")), ([], 0.0))
        self.assertEqual(clock.advance(float("-inf")), ([], 0.0))
        # The clock never advanced, so the first real step is still step 0.
        self.assertEqual(clock.advance(0.0), ([(0.0, 0)], 0.0))

    def test_duration_is_clamped_to_at_least_one_step(self):
        for duration in (0, -1, -100):
            with self.subTest(duration=duration):
                self.assertEqual(pipeline.SimulationClock(duration).n, 1)

    def test_a_rewind_resyncs_without_emitting_backwards_steps(self):
        clock = pipeline.SimulationClock()
        clock.advance(0.5)
        steps, _ = clock.advance(0.4)
        self.assertEqual([step for _, step in steps], [0])
        self.assertTrue(all(t >= 0 for t, _ in steps))

    def test_a_far_jump_collapses_to_a_single_resync_step(self):
        clock = pipeline.SimulationClock()
        clock.advance(0.0)
        steps, delta = clock.advance(5.0)
        self.assertEqual(len(steps), 1)
        self.assertEqual(delta, 0.0)
        self.assertLess(steps[0][0], 1.0)


if __name__ == "__main__":
    unittest.main()
