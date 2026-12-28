"""Zero-dimension / non-finite buffer & atlas size guards (Blender 2.x port).

Every size that reaches a division (screen aspect, invFullResolution), a
``int(math.floor(...))`` (authored texture/viewport dimensions) or the volume
atlas power-of-two clamp must reject or safely floor 0 / negative / NaN /
infinity instead of raising ZeroDivisionError, OverflowError, ValueError or
producing NaN uniforms. Stdlib unittest only; no bpy, no Blender GUI.
"""

import math
import sys
import unittest
from pathlib import Path

ROOT = Path(__file__).resolve().parents[1]
sys.path.insert(0, str(ROOT / "blender"))

from noisemaker_blender.compiler.compiler import compile_graph  # noqa: E402
from noisemaker_blender.runtime import pipeline  # noqa: E402
from noisemaker_blender.runtime.session import _dimensions  # noqa: E402


class SessionDimensionTests(unittest.TestCase):
    def test_zero_negative_and_nonfinite_dimensions_are_rejected(self):
        bad = [0, -1, -256, float("nan"), float("inf"), float("-inf"),
               2.0, "256", None, True]
        for value in bad:
            with self.subTest(value=value):
                with self.assertRaises(ValueError):
                    _dimensions(None, value, 256)
                with self.assertRaises(ValueError):
                    _dimensions(value, None, None)

    def test_one_pixel_minimum_is_accepted(self):
        self.assertEqual(_dimensions(None, 1, 1), (1, 1))
        self.assertEqual(_dimensions(64, None, None), (64, 64))
        self.assertEqual(_dimensions(None, 320, 200), (320, 200))


class DefaultEngineGuardTests(unittest.TestCase):
    def test_degenerate_sizes_do_not_divide_by_zero(self):
        for width, height in [(0, 0), (0, 256), (256, 0), (-4, 256),
                              (float("nan"), 256), (256, float("inf")),
                              (float("-inf"), 0)]:
            with self.subTest(width=width, height=height):
                engine = pipeline.default_engine(0, 0.0, 0, width=width, height=height)
                res = engine["resolution"]
                self.assertTrue(all(math.isfinite(v) and v >= 1 for v in res), res)
                self.assertTrue(math.isfinite(engine["aspect"]))
                self.assertTrue(engine["aspect"] > 0)
                self.assertTrue(math.isfinite(engine["aspectInv"]))
                self.assertTrue(all(math.isfinite(v) and v > 0
                                    for v in engine["invFullResolution"]))
                self.assertTrue(all(math.isfinite(v)
                                    for v in engine["projectionMatrix"]))

    def test_nan_size_uniform_is_not_propagated(self):
        engine = pipeline.default_engine(float("nan"), 0.0, 0)
        self.assertEqual(engine["resolution"], [1.0, 1.0])
        self.assertEqual(engine["aspect"], 1.0)

    def test_valid_sizes_are_unchanged(self):
        engine = pipeline.default_engine(256, 0.0, 0, width=256, height=128)
        self.assertEqual(engine["resolution"], [256.0, 128.0])
        self.assertEqual(engine["aspect"], 2.0)


class ResolveDimensionGuardTests(unittest.TestCase):
    def test_numeric_zero_negative_and_nonfinite_use_the_floor(self):
        for spec in (0, -8, -0.5, float("nan"), float("inf"), float("-inf")):
            with self.subTest(spec=spec):
                self.assertEqual(pipeline.resolve_dimension(spec, 256), 1)

    def test_nonfinite_percent_specs_do_not_overflow(self):
        # An unparsable/non-finite percentage is an unknown form: it keeps the
        # historical screen-size fallback (256 here) instead of raising
        # OverflowError out of int(math.floor(nan)) or collapsing to 0px.
        for spec in ("inf%", "nan%", "-inf%", "x%"):
            with self.subTest(spec=spec):
                value = pipeline.resolve_dimension(spec, 256)
                self.assertIs(type(value), int)
                self.assertEqual(value, 256)

    def test_nonfinite_screen_size_is_floored(self):
        for screen in (0, -64, float("nan"), float("inf")):
            with self.subTest(screen=screen):
                self.assertEqual(pipeline.resolve_dimension("screen", screen), 1)
                self.assertEqual(pipeline.resolve_dimension({"scale": 1.0}, screen), 1)

    def test_nonfinite_param_and_clamp_values_are_bypassed(self):
        self.assertEqual(
            pipeline.resolve_dimension({"param": "x"}, 256, {"x": float("nan")}), 64)
        self.assertEqual(
            pipeline.resolve_dimension({"param": "x", "default": 0}, 256,
                                       {"x": float("inf")}), 1)
        self.assertEqual(
            pipeline.resolve_dimension({"scale": 0.5, "clamp": {"max": float("nan")}},
                                       256), 128)
        self.assertEqual(
            pipeline.resolve_dimension({"scale": 4.0, "clamp": {"min": float("nan")}},
                                       256), 1024)

    def test_authoring_forms_still_resolve(self):
        self.assertEqual(pipeline.resolve_dimension(64, 256), 64)
        self.assertEqual(pipeline.resolve_dimension("50%", 256), 128)
        # The divisor lives in the named uniform; it is not a bare number.
        self.assertEqual(
            pipeline.resolve_dimension({"screenDivide": "div", "default": 2}, 256, {"div": 2}),
            128)

    def test_degenerate_scale_and_divisor_raise_nothing(self):
        for scale in (float("nan"), float("inf"), float("-inf"), "0.5", None):
            with self.subTest(scale=scale):
                self.assertEqual(
                    pipeline.resolve_dimension({"scale": scale}, 256), 256)
        # A zero scale is numeric, so it resolves and is floored to 1px.
        self.assertEqual(pipeline.resolve_dimension({"scale": 0}, 256), 1)
        for div in (float("nan"), float("inf"), 0, "2", True):
            with self.subTest(div=div):
                # Unusable divisor -> 1 -> the untouched screen size.
                self.assertEqual(
                    pipeline.resolve_dimension(
                        {"screenDivide": "div", "default": div}, 256), 256)
        # A non-numeric uniform falls back to an authored numeric default.
        self.assertEqual(
            pipeline.resolve_dimension(
                {"screenDivide": "div", "default": 32}, 256, {"div": object()}), 8)
        # A finite uniform divisor still divides; a degenerate uniform falls
        # back to the authored default (2) rather than dividing by NaN/0.
        self.assertEqual(
            pipeline.resolve_dimension({"screenDivide": "div", "default": 2}, 256,
                                       {"div": 4}), 64)
        self.assertEqual(
            pipeline.resolve_dimension({"screenDivide": "div", "default": 2}, 256,
                                       {"div": 0}), 256)
        self.assertEqual(
            pipeline.resolve_dimension({"screenDivide": "div", "default": 2}, 256,
                                       {"div": float("nan")}), 128)

    def test_viewport_origin_may_still_be_zero(self):
        pass_ = {"viewport": {"x": {"param": "off"}, "y": 0, "w": 32, "h": 32},
                 "uniforms": {"off": 0}}
        self.assertEqual(pipeline.resolve_pass_viewport(pass_, 64, 64),
                         {"x": 0, "y": 0, "w": 32, "h": 32})


class AtlasClampGuardTests(unittest.TestCase):
    def test_degenerate_atlas_edges_fall_back_to_the_floor(self):
        for value in (0, -8, float("nan"), float("inf"), float("-inf")):
            with self.subTest(value=value):
                clamped = pipeline._clamp_volume_size(value, 8192)
                self.assertEqual(clamped, 16)
                self.assertIs(type(clamped), int)

    def test_nonfinite_texture_limit_leaves_the_value_alone(self):
        for limit in (float("nan"), float("inf"), None, 0):
            with self.subTest(limit=limit):
                self.assertEqual(pipeline._clamp_volume_size(128, limit), 128)

    def test_oversized_atlas_still_clamps_to_a_power_of_two(self):
        self.assertEqual(pipeline._clamp_volume_size(128, 8192), 64)
        self.assertEqual(pipeline._clamp_volume_size(4096, 8192), 64)
        self.assertEqual(pipeline._clamp_volume_size(64, 8192), 64)
        self.assertEqual(pipeline._clamp_volume_size("128", 8192), "128")

    def test_graph_clamp_and_preflight_prediction_agree_on_degenerate_sizes(self):
        passes = [{"name": "sim", "uniforms": {
            "volumeSize": 0,
            "volumeSize_chain_0": float("nan"),
            "volumeSize_node_0": float("inf"),
            "unrelated": 0,
        }}]

        class _Graph:
            pass

        graph = _Graph()
        graph.passes = passes
        predicted = pipeline._predict_volume_clamps(graph, 8192)
        self.assertEqual(sorted(c["uniform"] for c in predicted),
                         ["volumeSize", "volumeSize_chain_0", "volumeSize_node_0"])
        self.assertTrue(all(c["clamped"] == 16 for c in predicted))
        pipeline._clamp_graph_volume_sizes(graph, 8192)
        uniforms = graph.passes[0]["uniforms"]
        for name in ("volumeSize", "volumeSize_chain_0", "volumeSize_node_0"):
            self.assertEqual(uniforms[name], 16, name)
        self.assertEqual(uniforms["unrelated"], 0)


class CompiledGraphSizeTests(unittest.TestCase):
    SOURCE = "search synth\nnoise().write(o0)\nrender(o0)"

    def test_compiled_texture_specs_never_resolve_below_one_pixel(self):
        graph = compile_graph(self.SOURCE)
        self.assertTrue(graph["textures"])
        for tex_id, spec in graph["textures"].items():
            for axis in ("width", "height"):
                for screen in (256, 0, float("nan")):
                    value = pipeline.resolve_dimension(
                        spec.get(axis, "screen"), screen, {})
                    self.assertIs(type(value), int)
                    self.assertGreaterEqual(value, 1, (tex_id, axis, screen))


if __name__ == "__main__":
    unittest.main(verbosity=2)
