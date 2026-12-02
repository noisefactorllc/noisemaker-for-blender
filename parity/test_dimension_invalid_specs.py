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


if __name__ == "__main__":
    unittest.main()
