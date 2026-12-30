#!/usr/bin/env python3
"""Regression tests for render-pipeline device-limit handling."""

import sys
import unittest
from pathlib import Path


BLENDER_ROOT = Path(__file__).resolve().parents[1] / "blender"
sys.path.insert(0, str(BLENDER_ROOT))

from noisemaker_blender.runtime import pipeline


class VolumeGraph:
    def __init__(self):
        self.passes = [{
            "uniforms": {
                "volumeSize": 128,
                "volumeSize_chain_0": 128,
                "volumeSize_node_0": 128,
                "unrelated": 128,
            },
            "outputs": {},
        }]
        self.render_surface = "o0"


class LimitBackend:
    size = 1
    frame_read = {"o0": object()}

    def __init__(self, max_texture_size):
        self._max_texture_size = max_texture_size
        self.setup_defaults = None

    def max_texture_size(self):
        return self._max_texture_size

    def setup(self, graph, defaults):
        self.setup_defaults = defaults.copy()

    def frame_begin(self):
        pass

    def frame_persist(self):
        pass

    def execute(self, render_pass, graph, engine):
        pass

    def read_surface(self, name):
        return "pixels"


class PipelineLimitTests(unittest.TestCase):
    def test_render_clamps_volume_uniform_family_before_setup_on_constrained_device(self):
        graph = VolumeGraph()
        backend = LimitBackend(8192)

        pipeline.render(backend, graph)

        uniforms = graph.passes[0]["uniforms"]
        self.assertEqual(uniforms["volumeSize"], 64)
        self.assertEqual(uniforms["volumeSize_chain_0"], 64)
        self.assertEqual(uniforms["volumeSize_node_0"], 64)
        self.assertEqual(uniforms["unrelated"], 128)
        self.assertEqual(backend.setup_defaults, uniforms)

    def test_render_preserves_volume_size_when_atlas_exactly_fits_device(self):
        graph = VolumeGraph()
        backend = LimitBackend(16384)

        pipeline.render(backend, graph)

        uniforms = graph.passes[0]["uniforms"]
        self.assertEqual(uniforms["volumeSize"], 128)
        self.assertEqual(uniforms["volumeSize_chain_0"], 128)
        self.assertEqual(uniforms["volumeSize_node_0"], 128)
        self.assertEqual(backend.setup_defaults, uniforms)


class MalformedGraphLockstepTests(unittest.TestCase):
    """The prediction and the runtime clamp must agree on every graph shape.

    ``_predict_volume_clamps`` already skips a malformed pass entry; the
    runtime sweep must not raise on the same graph, or a preflight that
    reported "no clamps" is followed by a render that aborts.
    """

    def _graph(self, passes):
        graph = VolumeGraph()
        graph.passes = passes
        return graph

    def test_malformed_pass_entries_are_skipped_by_both_paths(self):
        cases = {
            "string pass": ["oops"],
            "list pass": [["oops"]],
            "none pass": [None],
            "list uniforms": [{"uniforms": ["volumeSize"]}],
            "string uniforms": [{"uniforms": "volumeSize"}],
            "missing uniforms": [{}],
            "empty uniforms": [{"uniforms": {}}],
        }
        for label, passes in cases.items():
            with self.subTest(label):
                graph = self._graph([p for p in passes])
                self.assertEqual(pipeline._predict_volume_clamps(graph, 8192), [])
                pipeline._clamp_graph_volume_sizes(graph, 8192)
                self.assertEqual(graph.passes, passes)

    def test_one_good_pass_is_clamped_after_malformed_neighbours(self):
        good = {"name": "sim", "uniforms": {"volumeSize": 128, "unrelated": 128}}
        graph = self._graph([["oops"], None, "oops", good])
        predicted = pipeline._predict_volume_clamps(graph, 8192)
        pipeline._clamp_graph_volume_sizes(graph, 8192)
        self.assertEqual(good["uniforms"]["volumeSize"], 64)
        self.assertEqual(good["uniforms"]["unrelated"], 128)
        self.assertEqual(predicted, [{"pass": "sim", "uniform": "volumeSize",
                                      "requested": 128, "clamped": 64,
                                      "limit": 8192}])


    def test_non_string_uniform_keys_do_not_abort_the_sweep(self):
        """A non-str key has no `startswith`; both paths must skip it, not raise."""
        graph = self._graph([{"name": "sim", "uniforms": {7: 128, "volumeSize": 128}}])
        self.assertEqual(len(pipeline._predict_volume_clamps(graph, 8192)), 1)
        pipeline._clamp_graph_volume_sizes(graph, 8192)
        uniforms = graph.passes[0]["uniforms"]
        self.assertEqual(uniforms["volumeSize"], 64)
        self.assertEqual(uniforms[7], 128)

    def test_nan_atlas_size_is_reported_as_the_floor_clamp_it_receives(self):
        """NaN is a clamp, not a pass-through: the floor replaces it in both paths.

        ``_clamp_volume_size`` maps a non-finite edge to 16, so the preflight
        must say so and the runtime must land on the same 16. Comparing the NaN
        dict by plain equality is vacuous (NaN != NaN), so the fields are
        checked individually.
        """
        graph = self._graph([{"name": "sim", "uniforms": {"volumeSize": float("nan")}}])
        predicted = pipeline._predict_volume_clamps(graph, 8192)
        self.assertEqual(len(predicted), 1)
        self.assertEqual(predicted[0]["pass"], "sim")
        self.assertEqual(predicted[0]["uniform"], "volumeSize")
        self.assertNotEqual(predicted[0]["requested"], predicted[0]["requested"])
        self.assertEqual(predicted[0]["clamped"], 16)
        self.assertEqual(predicted[0]["limit"], 8192)
        pipeline._clamp_graph_volume_sizes(graph, 8192)
        self.assertEqual(graph.passes[0]["uniforms"]["volumeSize"], 16)

    def test_read_only_uniform_table_is_not_predicted_as_a_clamp(self):
        """A MappingProxyType scope cannot be written, so neither path claims it.

        The prediction is what a caller trusts before init; reporting a clamp
        for a read-only table promised a mutation that the runtime sweep could
        not perform (it raised TypeError before both paths agreed to skip it).
        """
        from types import MappingProxyType

        graph = VolumeGraph()
        graph.passes = [{"name": "sim",
                         "uniforms": MappingProxyType({"volumeSize": 128})}]
        self.assertEqual(pipeline._predict_volume_clamps(graph, 8192), [])
        pipeline._clamp_graph_volume_sizes(graph, 8192)
        self.assertEqual(graph.passes[0]["uniforms"]["volumeSize"], 128)

    def test_nan_atlas_with_unusable_limit_reports_no_phantom_clamp(self):
        """A NaN edge under a limit that clamps nothing must not be a clamp.

        `clamped != value` holds for a NaN compared with itself, so the
        prediction used to emit an entry whose ``requested`` and ``clamped``
        were the same NaN while the runtime sweep returned the value untouched.
        """
        for limit in (0, -5, True, "8192", float("nan"), float("inf"), None):
            with self.subTest(limit=limit):
                graph = self._graph([{"name": "sim",
                                      "uniforms": {"volumeSize": float("nan")}}])
                self.assertEqual(pipeline._predict_volume_clamps(graph, limit), [])
                pipeline._clamp_graph_volume_sizes(graph, limit)
                self.assertTrue(_is_nan(graph.passes[0]["uniforms"]["volumeSize"]))

    def test_nan_device_limit_predicts_no_clamp_and_applies_none(self):
        """A NaN limit is not a limit: both paths must leave the atlas alone."""
        graph = self._graph([{"name": "sim", "uniforms": {"volumeSize": 128}}])
        self.assertEqual(pipeline._predict_volume_clamps(graph, float("nan")), [])
        pipeline._clamp_graph_volume_sizes(graph, float("nan"))
        self.assertEqual(graph.passes[0]["uniforms"]["volumeSize"], 128)


def _is_nan(value):
    return isinstance(value, float) and value != value


class UnusableDeviceLimitTests(unittest.TestCase):
    """A limit that cannot hold one texel is not a limit in either path.

    `render` reaches the runtime sweep only through
    ``getattr(backend, "max_texture_size", None)`` and calls it unguarded, so
    the prediction is the only thing that must agree with the sweep for a
    non-positive / non-finite / non-numeric limit.
    """

    @staticmethod
    def _graph(passes):
        graph = VolumeGraph()
        graph.passes = passes
        return graph

    def test_unusable_limits_predict_and_apply_nothing(self):
        for limit in (-5, -1, 0, float("nan"), float("inf"), float("-inf"),
                      True, False, "8192", None, []):
            with self.subTest(limit=limit):
                graph = self._graph([{"name": "sim", "uniforms": {"volumeSize": 128}}])
                self.assertEqual(pipeline._predict_volume_clamps(graph, limit), [])
                pipeline._clamp_graph_volume_sizes(graph, limit)
                self.assertEqual(graph.passes[0]["uniforms"]["volumeSize"], 128)

    def test_smallest_usable_limit_predicts_the_floor_the_runtime_applies(self):
        graph = self._graph([{"name": "sim", "uniforms": {"volumeSize": 128}}])
        predicted = pipeline._predict_volume_clamps(graph, 1)
        pipeline._clamp_graph_volume_sizes(graph, 1)
        self.assertEqual(graph.passes[0]["uniforms"]["volumeSize"], 16)
        self.assertEqual(len(predicted), 1)
        self.assertEqual(predicted[0]["clamped"], 16)

    def test_documented_pass_throughs_report_no_clamp(self):
        """Every input `_clamp_volume_size` returns unchanged must be silent.

        The prediction reports a clamp only when the size actually changes, so a
        bool value (not a size), a non-mapping-typed edge, or a size that already
        fits must never appear in the preflight report.
        """
        # 128 does not fit an 8192 limit (128*128 = 16384) and 0.5 is below one
        # texel, so both are clamps the prediction must report; they are absent
        # from this pass-through list on purpose.
        for value in (True, False, "128", None, [128], 64, 16, 8, 1):
            with self.subTest(value=value):
                graph = self._graph([{"name": "sim", "uniforms": {"volumeSize": value}}])
                self.assertEqual(pipeline._predict_volume_clamps(graph, 8192), [])
                pipeline._clamp_graph_volume_sizes(graph, 8192)
                self.assertEqual(graph.passes[0]["uniforms"]["volumeSize"], value)
                self.assertIs(type(graph.passes[0]["uniforms"]["volumeSize"]), type(value))


class DeviceLimitBoundaryTests(unittest.TestCase):
    def test_limit_below_one_texel_passes_the_atlas_through(self):
        for limit in (-5, -1, 0):
            with self.subTest(limit=limit):
                self.assertEqual(pipeline._clamp_volume_size(128, limit), 128)

    def test_limit_of_one_texel_never_inflates_or_keeps_an_atlas(self):
        self.assertEqual(pipeline._clamp_volume_size(1, 1), 1)
        # 16 is the floor: a limit that cannot hold it still yields 16.
        self.assertEqual(pipeline._clamp_volume_size(128, 1), 16)

    def test_limit_between_powers_of_two_floors_not_rounds(self):
        self.assertEqual(pipeline._clamp_volume_size(128, 255), 16)
        self.assertEqual(pipeline._clamp_volume_size(128, 256), 16)
        self.assertEqual(pipeline._clamp_volume_size(8, 100), 8)

    def test_atlas_larger_than_the_limit_is_reported_as_the_clamp_it_takes(self):
        """128*128 = 16384 > 8192, so 128 is a clamp, not a pass-through.

        Pins the arithmetic that keeps the pass-through list honest: the edge
        must be compared squared against the limit, and the floor is 64 here.
        """
        self.assertEqual(pipeline._clamp_volume_size(128, 8192), 64)
        graph = VolumeGraph()
        # The default graph carries three volume-size labels; use one so the
        # prediction count is the property under test, not the fixture.
        graph.passes = [{"name": "sim", "uniforms": {"volumeSize": 128}}]
        predicted = pipeline._predict_volume_clamps(graph, 8192)
        self.assertEqual([(c["requested"], c["clamped"]) for c in predicted],
                         [(128, 64)])

    def test_sub_texel_atlas_size_floors_instead_of_passing_through(self):
        """0.5 is not an atlas edge: it floors to 16 in both paths."""
        self.assertEqual(pipeline._clamp_volume_size(0.5, 8192), 16)
        graph = VolumeGraph()
        graph.passes = [{"name": "sim", "uniforms": {"volumeSize": 0.5}}]
        self.assertEqual(pipeline._predict_volume_clamps(graph, 8192)[0]["clamped"], 16)
        pipeline._clamp_graph_volume_sizes(graph, 8192)
        self.assertEqual(graph.passes[0]["uniforms"]["volumeSize"], 16)

    def test_bool_and_string_limits_are_not_limits(self):
        self.assertEqual(pipeline._clamp_volume_size(128, True), 128)
        self.assertEqual(pipeline._clamp_volume_size(128, "8192"), 128)

    def test_huge_limit_leaves_a_modest_atlas_alone(self):
        self.assertEqual(pipeline._clamp_volume_size(128, 10 ** 40), 128)
        self.assertEqual(pipeline._clamp_volume_size(4096, 10 ** 40), 4096)


if __name__ == "__main__":
    unittest.main()
