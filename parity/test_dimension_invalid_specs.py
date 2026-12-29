"""Finite dimension fallbacks and scale clamps for authored texture specs."""

import sys
import unittest
from pathlib import Path

sys.path.insert(0, str(Path(__file__).resolve().parents[1] / "blender"))

from noisemaker_blender.runtime.pipeline import resolve_dimension


class DimensionInvalidSpecsTests(unittest.TestCase):
    def test_invalid_param_transforms_use_authored_numeric_default(self):
        cases = [
            ({"param": "x", "power": 0.5, "default": 64}, {"x": -4}),
            ({"param": "x", "power": 400, "default": 64}, {"x": 10.0}),
            ({"param": "x", "power": -1, "default": 64}, {"x": 0}),
            ({"param": "x", "multiply": 1e10, "default": 64}, {"x": 1e300}),
        ]
        for spec, uniforms in cases:
            with self.subTest(spec=spec):
                self.assertEqual(resolve_dimension(spec, 256, uniforms), 64)

    def test_invalid_param_transform_uses_transformed_param_default(self):
        self.assertEqual(resolve_dimension(
            {"param": "x", "power": 0.5, "paramDefault": 9}, 256, {"x": -4}), 3)

    def test_scaled_dimensions_apply_authored_min_and_max(self):
        clamp = {"min": 200, "max": 300}
        self.assertEqual(resolve_dimension({"scale": 0.5, "clamp": clamp}, 256), 200)
        self.assertEqual(resolve_dimension({"scale": 2.0, "clamp": clamp}, 256), 300)
        self.assertEqual(resolve_dimension({"scale": 1.0, "clamp": clamp}, 256), 256)

    def test_unhashable_authored_uniform_name_is_treated_as_absent(self):
        # A malformed spec can author a list/dict where a uniform *name*
        # belongs. That is an absent uniform, not a TypeError escaping the
        # dimension stage, so the authored default still decides the size.
        cases = [
            ({"param": ["x"], "default": 48}, 48),
            ({"param": {"name": "x"}, "paramDefault": 32}, 32),
            ({"param": ["x"]}, 64),  # built-in paramDefault
            ({"screenDivide": ["d"], "default": 8}, 32),
            ({"screenDivide": {"d": 2}, "default": 2}, 128),
        ]
        for spec, expected in cases:
            with self.subTest(spec=spec):
                self.assertEqual(resolve_dimension(spec, 256, {}), expected)

    def test_out_of_range_transforms_fall_back_then_floor(self):
        # A transform that leaves the double range (pow(-4, 0.5) -> NaN,
        # pow(inf, -1) -> 0, multiply 0 -> 0) is not a size: the authored
        # numeric default takes over, matching the legacy-wrapper rule. When
        # that default is itself degenerate the result floors to 1px.
        recovered = [
            ({"param": "x", "power": 0.5, "default": 64}, {"x": -4}, 64),
            ({"param": "x", "power": 2, "default": 64}, {"x": float("inf")}, 64),
            ({"param": "x", "power": -1, "default": 64}, {"x": float("inf")}, 64),
            ({"param": "x", "power": 1e300, "default": 64}, {"x": 2}, 64),
        ]
        for spec, uniforms, expected in recovered:
            with self.subTest(spec=spec, uniforms=uniforms):
                self.assertEqual(resolve_dimension(spec, 256, uniforms), expected)
        floored = [
            ({"param": "x", "multiply": 0, "default": 64}, {"x": 256}),
            ({"param": "x", "power": 2, "default": 0}, {"x": float("nan")}),
            ({"param": "x", "power": 0.5, "paramDefault": -4}, {"x": "junk"}),
        ]
        for spec, uniforms in floored:
            with self.subTest(spec=spec, uniforms=uniforms):
                self.assertEqual(resolve_dimension(spec, 256, uniforms), 1)

    def test_overflowing_screendivide_quotient_stays_at_the_floor(self):
        # screenSize/divisor can leave the double range (1e308 / 1e-300 ->
        # inf) or underflow toward a huge int; the half-up round must not
        # raise OverflowError, and a non-finite screen size still floors.
        self.assertEqual(
            resolve_dimension({"screenDivide": "d"}, 1e308, {"d": 1e-300}), 1)
        self.assertEqual(
            resolve_dimension({"screenDivide": "d"}, float("inf"), {"d": 2}), 1)
        self.assertEqual(
            resolve_dimension({"screenDivide": "d"}, float("nan"), {"d": 2}), 1)

    def test_percent_specs_that_underflow_or_are_unparsable(self):
        self.assertEqual(resolve_dimension("0%", 256), 1)
        self.assertEqual(resolve_dimension("-50%", 256), 1)
        self.assertEqual(resolve_dimension("100%", 256), 256)
        # Unparsable/non-finite percentages keep the screen-size fallback.
        for spec in ("x%", "inf%", "nan%", "1e400%"):
            with self.subTest(spec=spec):
                self.assertEqual(resolve_dimension(spec, 256), 256)


if __name__ == "__main__":
    unittest.main()
