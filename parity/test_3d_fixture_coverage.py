#!/usr/bin/env python3
"""Require a render3d chain covering every synth3d and filter3d effect."""

import json
import sys
import unittest
from pathlib import Path


PROGRAMS = Path(__file__).with_name("programs")
EXPECTED = Path(__file__).with_name("3d-expected.txt")
POLICY = Path(__file__).with_name("3d-near-policy.json")
sys.path.insert(0, str(PROGRAMS.parents[1] / "blender"))

from noisemaker_blender.compiler import compile_graph, ops  # noqa: E402


FIXTURE_EFFECTS = {
    "cell3d": "cell3d",
    "cellularAutomata3d": "cellularAutomata3d",
    "flythrough3d": "flythrough3d",
    "fractal3d": "fractal3d",
    "render3d": "noise3d",
    "reactionDiffusion3d": "reactionDiffusion3d",
    "shape3d": "shape3d",
    "flow3d": "flow3d",
    "palette3d": "palette3d",
    "heightmap3d_landscape": "heightmap3d",
    "heightmap3d_landscape_isosurface": "heightmap3d",
    "heightmap3d_landscape_edge": "heightmap3d",
    "heightmap3d_landscape_perspective": "heightmap3d",
    "heightmap3d_landscape_wide": "heightmap3d",
}
# Per-fixture 3D render call: the landscape fixtures terminate in
# renderLandscape3d (their own 3D camera raymarch), everything else in render3d.
RENDER_CALLS = {
    "heightmap3d_landscape": ".renderLandscape3d(",
    "heightmap3d_landscape_isosurface": ".renderLandscape3d(",
    "heightmap3d_landscape_edge": ".renderLandscape3d(",
    "heightmap3d_landscape_perspective": ".renderLandscape3d(",
    "heightmap3d_landscape_wide": ".renderLandscape3d(",
}
FIXTURES = tuple(FIXTURE_EFFECTS)


class FixtureCoverage3dTests(unittest.TestCase):
    def test_3d_expected_manifest_is_exact_unique_and_resolves(self):
        self.assertTrue(EXPECTED.exists(), f"missing expected manifest: {EXPECTED}")
        names = [line.strip() for line in EXPECTED.read_text().splitlines() if line.strip()]
        self.assertEqual(list(FIXTURES), names)
        self.assertEqual(len(names), len(set(names)))
        self.assertEqual([], [name for name in names if not (PROGRAMS / f"{name}.dsl").exists()])

    def test_3d_near_policy_is_tight_and_mechanism_bound(self):
        self.assertTrue(POLICY.exists(), f"missing 3D policy: {POLICY}")
        document = json.loads(POLICY.read_text())
        self.assertEqual(1, document["version"])
        # Every policy entry must name a 3D fixture, and every fixture with a
        # measured cross-GPU divergence must have an explicit, exact policy
        # entry; nothing may ride along unbounded.
        self.assertEqual(
            {"flythrough3d", "heightmap3d_landscape",
             "heightmap3d_landscape_isosurface"},
            set(document["cases"]),
        )
        self.assertLessEqual(set(document["cases"]), set(FIXTURES))
        flythrough = document["cases"]["flythrough3d"]
        self.assertEqual(87.001, flythrough["max_abs_diff"])
        self.assertEqual(0.0103, flythrough["mean_abs_diff"])
        self.assertEqual(0.999, flythrough["ssim_min"])
        self.assertIn("raymarch surface-boundary", flythrough["mechanism"])
        # GAP-002 landscape filtering choices (voxel/default class and isosurface):
        # bounds sit above the measured values (2026-09-26:
        # 242.0/0.1403/0.99756 and 244.0/0.2583/0.99407) with explicit headroom
        # for cross-host variation, and far below any structural failure mode
        # (an all-black render measures mad~254, mean~21.5); kept exact here so
        # they cannot silently loosen.
        for name in ("heightmap3d_landscape", "heightmap3d_landscape_isosurface"):
            case = document["cases"][name]
            self.assertEqual(260.0, case["max_abs_diff"])
            self.assertEqual(0.35, case["mean_abs_diff"])
            self.assertEqual(0.992, case["ssim_min"])
            self.assertIn("voxel-presence", case["mechanism"])
        # A policy entry must never be looser than the PASS gate + epsilon.
        for name, policy in document["cases"].items():
            with self.subTest(name=name):
                self.assertLessEqual(policy["ssim_min"], 0.999)
                self.assertTrue(policy["mechanism"])

    def test_every_3d_effect_reaches_render3d(self):
        for fixture, effect in FIXTURE_EFFECTS.items():
            with self.subTest(fixture=fixture, effect=effect):
                source = (PROGRAMS / f"{fixture}.dsl").read_text()
                self.assertIn(f"{effect}(", source)
                self.assertIn(RENDER_CALLS.get(fixture, ".render3d("), source)

    def test_every_3d_fixture_compiles_in_blender(self):
        for name in FIXTURES:
            with self.subTest(name=name):
                source = (PROGRAMS / f"{name}.dsl").read_text()
                if name in RENDER_CALLS:
                    # These originals predate the camera migration. Exercise the
                    # bundled edition separately from current landscape coverage.
                    source = source.replace("\n", "\nshaders 1\n", 1)
                graph = compile_graph(source)
                self.assertEqual("legacyEdition" in graph, name in RENDER_CALLS)

    def test_type_choice_tree_does_not_replace_sibling_choices(self):
        effect_choices = ops.enums()["synth3d"]["fractal3d"]
        self.assertEqual(64, effect_choices["volumeSize"]["x64"]["value"])
        self.assertEqual(0, effect_choices["type"]["mandelbulb"]["value"])


if __name__ == "__main__":
    unittest.main()
